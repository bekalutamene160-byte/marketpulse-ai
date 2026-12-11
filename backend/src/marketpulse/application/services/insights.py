"""Page-level AI summaries (v9.5): one endpoint every page can call.

The owner's directive: "include the AI summary which is LLM based on each page
professionally". v9.7 sharpens that into the observed live requirement: the card
must add INSIGHT to the page, not restate it — e.g. when the competitor page
holds ten discovered businesses, the summary must say who they are, what they
appear to sell, how their prices generally sit, and what to do next. Design
constraints that shape this service:

- The PAGE supplies its own data payload (already-loaded rows, metrics,
  counts) — the summary is grounded in exactly what the user sees, never in
  hallucinated data. The LLM's job is narrative synthesis, not fact creation.
- Without a key (or when the provider fails), a deterministic template
  summary is produced from the same payload and labeled ``deterministic`` —
  the UI shows which mode produced the text, always. The deterministic writer
  is a real analyst in v9.7: it counts rows, names the entities, extracts
  price ranges and status distributions from the payload itself.
- Output is bounded (``insights_summary_max_chars``), cached in-process per
  (org, page, payload-hash) for a short window so tab switches do not re-bill
  the same summary, and rate-limited per organization like the analyst ask
  route.
- The LLM sees a STRICT JSON schema: {summary, highlights[], evidence_notes[]}.
  Anything unparseable or empty falls back to the deterministic writer — the
  summary card must never show an error where text is expected.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass
from typing import Any

from marketpulse.application.ports.analyst import LLMProvider, LLMRequest, LLMResponse
from marketpulse.core.tenancy import TenantContext

#: Cache window: identical payloads within this window return the cached
#: summary (a page flip is not a new question).
_CACHE_TTL_SECONDS = 300.0
_CACHE_MAX_ENTRIES = 256

#: Row keys that carry an entity's NAME (checked in order).
_NAME_KEYS = ("name", "title", "display_name", "product_name", "label", "theme", "topic", "slug")

#: Row keys whose values are worth DISTRIBUTING (status-like enums).
_STATUS_KEYS = (
    "lifecycle",
    "status",
    "state",
    "classification",
    "sentiment",
    "origin",
    "category",
    "stage",
    "tone",
)

#: Numeric keys treated as MONEY (ranges matter). Never ids/counts.
_MONEY_HINTS = ("price", "cost", "amount", "value", "unit_price", "sale")

#: Numeric keys treated as QUANTITIES/SCORES (min/max/avg still useful).
_METRIC_HINTS = ("score", "count", "stock", "quantity", "qty", "rating", "percentage", "mentions")

#: Keys that mean "what this entity sells / does" for the who-are-they insight.
_OFFERING_KEYS = (
    "market",
    "category",
    "category_slug",
    "offering",
    "product",
    "description",
    "snippet",
    "summary",
)

_SYSTEM_PROMPT = (
    "You are MarketPulse AI's business analyst writing the summary card for ONE "
    "page of a market-intelligence workspace. You receive the page's own "
    "already-verified data as JSON (row arrays arrive under 'items'). "
    "ANALYZE, do not restate: if the page lists entities (competitors, "
    "products, themes, sources), identify WHO they are, WHAT they sell or do, "
    "and HOW their prices/levels generally compare (low / mid / premium, plus "
    "the range when numbers exist). Name the notable ones and the pattern "
    "(e.g. '3 of the 10 sell at the premium end'). Close with the single most "
    "useful next action for the business owner. Use ONLY the data provided - "
    "never invent numbers, names, or dates; when a field is missing say so "
    "briefly instead of guessing. If the data is empty, say plainly that "
    "nothing is recorded yet and what to do first. 2-4 sentences, then 0-3 "
    "highlight fragments. Respond as a JSON object: "
    '{"summary": string, "highlights": string[] (0-3 short bullet fragments), '
    '"evidence_notes": string[] (0-2 caveats about data quality or coverage)}.'
)

_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "highlights": {"type": "array", "items": {"type": "string"}},
        "evidence_notes": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary"],
}

#: Page-specific analyst emphasis (the prompt's "what matters here" hint).
_PAGE_HINTS = {
    "competitors": (
        "Identify each business, what it sells (from market/category/evidence), "
        "its classification if present, any price evidence found, and which "
        "candidates deserve verification or approval first."
    ),
    "catalogue": (
        "Describe what the workspace tracks (categories, products), notable "
        "attribute coverage or gaps, and what to add first."
    ),
    "trends": (
        "Name the signals, their direction/strength and where the evidence "
        "comes from; call out the strongest one and how to act on it."
    ),
    "customer-voice": (
        "Summarize the complaint/praise themes, how much feedback backs each, "
        "and which theme to address first."
    ),
    "opportunities": (
        "Explain the top opportunities, what drives their score, and the "
        "first move on the best one."
    ),
    "price-intelligence": (
        "Compare the price positions (who is cheapest/most expensive, the "
        "spread) and what repricing action the numbers support."
    ),
    "sources": (
        "Summarize source health: connected stores/websites, what works, what "
        "is failing or stale, and what to reconnect."
    ),
    "monitoring": (
        "Assess system health: the component rows, anything degraded, and the first thing to fix."
    ),
    "reports": ("Summarize the report drafts and what to generate or finish next."),
    "notifications": (
        "Summarize what happened (by type/severity), what is unread and what needs a decision."
    ),
    "imports": ("Summarize the import state and the next import step."),
    "members": ("Summarize the team composition and any permission gaps."),
    "product-detail": (
        "Summarize this product: its listings, price movement and stock "
        "signals, plus the next check."
    ),
}


@dataclass(frozen=True, slots=True)
class PageSummary:
    """The renderable result: mode-labeled, bounded, highlight-broken."""

    summary: str
    highlights: tuple[str, ...]
    evidence_notes: tuple[str, ...]
    mode: str  # "llm" | "deterministic"
    model: str


class InsightsService:
    """Summarize a page's data payload with the LLM when available."""

    def __init__(
        self,
        *,
        provider: LLMProvider | None,
        model_name: str,
        max_chars: int = 2000,
        cache_ttl_seconds: float = _CACHE_TTL_SECONDS,
        clock: Any = time.monotonic,
    ) -> None:
        self._provider = provider
        self._model_name = model_name
        self._max_chars = max_chars
        self._cache_ttl = cache_ttl_seconds
        self._clock = clock
        self._cache: dict[str, tuple[float, PageSummary]] = {}
        self._lock = threading.Lock()

    def describe(self) -> dict[str, str]:
        """Mode honesty on the wire (the card's pill reads this)."""
        return {
            "mode": "llm" if self._provider is not None else "deterministic",
            "model": self._model_name if self._provider is not None else "deterministic-template",
        }

    def summarize(
        self,
        ctx: TenantContext,
        *,
        page: str,
        title: str,
        payload: dict[str, Any],
    ) -> PageSummary:
        """One summary for one page's payload (cached, bounded, honest)."""
        payload_json = json.dumps(payload, sort_keys=True, default=str)
        key = self._cache_key(ctx.organization_id, page, payload_json)
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        summary = self._summarize_uncached(ctx, page=page, title=title, payload=payload)
        self._cache_put(key, summary)
        return summary

    # --- LLM path -------------------------------------------------------------

    def _summarize_uncached(
        self, ctx: TenantContext, *, page: str, title: str, payload: dict[str, Any]
    ) -> PageSummary:
        if self._provider is not None:
            try:
                import asyncio

                hint = _PAGE_HINTS.get(page)
                system = _SYSTEM_PROMPT + (f" Page focus: {hint}" if hint else "")
                request = LLMRequest(
                    system_prompt=system,
                    messages=(
                        {
                            "role": "user",
                            "content": json.dumps(
                                {"page": page, "title": title, "data": payload},
                                default=str,
                            ),
                        },
                    ),
                    response_schema_name="page_summary",
                    response_schema=_RESPONSE_SCHEMA,
                    max_output_tokens=600,
                    timeout_seconds=20.0,
                )
                # The provider Protocol is async; summarize() runs on the
                # route's threadpool thread (no running event loop), so drive
                # it with a private loop bounded by the request timeout.
                response = asyncio.run(self._provider.generate_structured(request))
                parsed = self._parse_llm_response(response)
                if parsed is not None:
                    return parsed
            except Exception:  # noqa: BLE001,S110 — the summary card never errors
                pass  # fall through to the deterministic writer
        return self._deterministic_summary(page=page, title=title, payload=payload)

    def _parse_llm_response(self, response: LLMResponse) -> PageSummary | None:
        content = response.content or {}
        text = str(content.get("summary") or "").strip()
        if not text:
            return None
        highlights = tuple(
            str(item).strip()[:160]
            for item in (content.get("highlights") or [])[:3]
            if str(item).strip()
        )
        notes = tuple(
            str(item).strip()[:200]
            for item in (content.get("evidence_notes") or [])[:2]
            if str(item).strip()
        )
        return PageSummary(
            summary=text[: self._max_chars],
            highlights=highlights,
            evidence_notes=notes,
            mode="llm",
            model=response.model or self._model_name,
        )

    # --- deterministic fallback ------------------------------------------------

    def _deterministic_summary(
        self, *, page: str, title: str, payload: dict[str, Any]
    ) -> PageSummary:
        """Template analyst: real extraction from the page's own payload.

        v9.7: the old template could only read top-level counters, so a page
        full of rows summarized as "no summarized metrics are recorded" — the
        owner read that as a broken feature. The writer now counts rows, names
        the entities, extracts price ranges and status distributions, and
        phrases the result per page kind (competitors read as who/what/price,
        trends as signals, sources as health), while staying honest about
        anything the payload does not carry.
        """
        items = [row for row in payload.get("items", []) if isinstance(row, dict)]
        for value in payload.values():
            if isinstance(value, list) and value and all(isinstance(r, dict) for r in value):
                items = [r for r in value if isinstance(r, dict)]
                break  # a dedicated "rows" key beats "items" when both exist
        scalar_counts = {
            key: value
            for key, value in payload.items()
            if isinstance(value, (int, float, bool)) and not isinstance(value, bool)
        }

        sentences: list[str] = []
        highlights: list[str] = []

        if items:
            sentences.append(self._items_sentence(title, items))
            highlight_texts = self._items_highlights(items)
            highlights.extend(highlight_texts)
            # top-level counters next to rows add context (e.g. total vs shown)
            for key, value in list(scalar_counts.items())[:2]:
                if value == len(items):
                    continue  # a total that equals the row count is not news
                highlights.append(f"{key.replace('_', ' ')}: {value}")
        elif scalar_counts:
            named = sorted(scalar_counts.items(), key=lambda kv: str(kv[0]))[:3]
            described = ", ".join(f"{key.replace('_', ' ')} is {value}" for key, value in named)
            sentences.append(f"{title}: {described}.")
        else:
            sentences.append(f"{title}: no summarized metrics are recorded for this page yet.")

        if not payload or all(value in (None, 0, [], {}, "") for value in payload.values()):
            sentences.append(
                "There is nothing recorded here yet - connect a source or import "
                "your catalogue to give this page data to summarize."
            )
        elif not items and not scalar_counts:
            # non-empty payload with no rows/counters (e.g. a single object)
            keys = ", ".join(sorted(map(str, payload.keys()))[:6])
            sentences.append(f"This page carries: {keys}.")

        notes: list[str] = [
            "Deterministic mode: composed from the page's own data (no LLM key configured)."
        ]
        if items and len(items) >= 12:
            notes.append(f"Insights cover the first {min(len(items), 12)} of {len(items)} rows.")

        return PageSummary(
            summary=" ".join(sentences)[: self._max_chars],
            highlights=tuple(h.strip() for h in highlights[:3] if h.strip()),
            evidence_notes=tuple(notes[:2]),
            mode="deterministic",
            model="deterministic-template",
        )

    # --- row extraction ----------------------------------------------------------

    @staticmethod
    def _first_str(row: dict[str, Any], keys: tuple[str, ...]) -> str | None:
        for key in keys:
            value = row.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:120]
        return None

    @classmethod
    def _items_sentence(cls, title: str, items: list[dict[str, Any]]) -> str:
        """'10 competitors: Apple (direct), Samsung (direct), …' + ranges."""
        names = [cls._first_str(row, _NAME_KEYS) for row in items]
        named = [name for name in names if name]
        parts: list[str] = [f"{len(items)} record(s) on this page"]
        if named:
            shown = named[:5]
            suffix = f" and {len(named) - 5} more" if len(named) > 5 else ""
            listed = ", ".join(
                f"{name} ({status})" if (status := cls._first_str(row, _STATUS_KEYS)) else name
                for name, row in zip(shown, items, strict=False)
            )
            parts.append(f": {listed}{suffix}")
        sentence = f"{title} holds " + "".join(parts) + "."
        return sentence

    @classmethod
    def _items_highlights(cls, items: list[dict[str, Any]]) -> list[str]:
        """The insight bullets: who/what/price + status distribution."""
        highlights: list[str] = []

        # 1) what they sell / where they operate (who-are-they insight)
        raw_offerings = [cls._first_str(row, _OFFERING_KEYS) for row in items[:12]]
        offerings = [o for o in raw_offerings if isinstance(o, str)]
        if offerings:
            uniq: list[str] = []
            for offering in offerings:
                if offering not in uniq:
                    uniq.append(offering)
            more = "…" if len(uniq) > 4 else ""
            highlights.append("What they cover: " + "; ".join(uniq[:4]) + more)

        # 2) price/money evidence ranges
        money = cls._collect_numbers(items, _MONEY_HINTS)
        if money:
            lo, hi, avg = cls._stats(money)
            unit = cls._guess_unit(items)
            if lo != hi:
                highlight = (
                    f"Price evidence: {unit}{cls._fmt(lo)}–{unit}{cls._fmt(hi)} "
                    f"(avg {unit}{cls._fmt(avg)})"
                )
            else:
                highlight = f"Price evidence: {unit}{cls._fmt(lo)}"
            highlights.append(highlight)

        # 3) status / classification distribution
        for status_key in _STATUS_KEYS:
            raw_values = [cls._first_str(row, (status_key,)) for row in items]
            values = [v for v in raw_values if isinstance(v, str) and v]
            if not values:
                continue
            if len(set(values)) == 1:
                # a uniform status is still signal: "all 10 are candidates"
                highlights.append(
                    f"{status_key.replace('_', ' ').title()}: all {len(values)} {values[0]}"
                )
                break
            counts: dict[str, int] = {}
            for value in values:
                counts[value] = counts.get(value, 0) + 1
            ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
            dist = ", ".join(f"{count} {value}" for value, count in ranked)
            highlights.append(f"{status_key.replace('_', ' ').title()}: {dist}")
            break  # one distribution is enough signal

        # 4) metric ranges when no money was found
        if not money:
            metrics = cls._collect_numbers(items, _METRIC_HINTS)
            if metrics:
                lo, hi, _avg = cls._stats(metrics)
                key = cls._first_metric_key(items, _METRIC_HINTS)
                label = (key or "metric").replace("_", " ")
                highlights.append(f"{label.title()} range: {cls._fmt(lo)}–{cls._fmt(hi)}")
        return highlights

    @staticmethod
    def _collect_numbers(items: list[dict[str, Any]], hints: tuple[str, ...]) -> list[float]:
        """Numbers from any row key matching a hint (never ids/timestamps)."""

        def _parse(value: Any) -> float | None:
            if isinstance(value, bool) or value is None:
                return None
            if isinstance(value, (int, float)):
                return float(value)
            if isinstance(value, str):
                parsed = re.search(r"-?\d[\d,\s]*\.?\d*", value)
                if parsed:
                    try:
                        return float(parsed.group(0).replace(",", "").replace(" ", ""))
                    except ValueError:
                        return None
            return None

        found: list[float] = []
        for row in items[:24]:
            for key, value in row.items():
                lowered = str(key).lower()
                if not any(hint in lowered for hint in hints):
                    continue
                # only real id/timestamp keys are excluded - a bare substring
                # test would also kill "price_evIDence" (observed live)
                if lowered == "id" or lowered.endswith("_id") or lowered.endswith("_at"):
                    continue
                values = value[:5] if isinstance(value, (list, tuple)) else [value]
                for item in values:
                    number = _parse(item)
                    if number is not None and number >= 0:
                        found.append(number)
        return found

    @classmethod
    def _first_metric_key(cls, items: list[dict[str, Any]], hints: tuple[str, ...]) -> str | None:
        for row in items:
            for key in row:
                lowered = str(key).lower()
                if lowered == "id" or lowered.endswith("_id") or lowered.endswith("_at"):
                    continue
                if any(hint in lowered for hint in hints):
                    return str(key)
        return None

    @staticmethod
    def _stats(values: list[float]) -> tuple[float, float, float]:
        return min(values), max(values), sum(values) / len(values)

    @staticmethod
    def _fmt(value: float) -> str:
        return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"

    @staticmethod
    def _guess_unit(items: list[dict[str, Any]]) -> str:
        """Best-effort currency symbol from money-ish string values."""

        def _symbols(value: Any) -> list[str]:
            if not isinstance(value, str) or len(value) > 40:
                return []
            match = re.search(r"[£$€]|USD|GBP|EUR|ETB|KES|NGN", value)
            return [match.group(0)] if match else []

        for row in items[:12]:
            for key, value in row.items():
                lowered = str(key).lower()
                if not any(hint in lowered for hint in _MONEY_HINTS):
                    continue
                values = value if isinstance(value, (list, tuple)) else [value]
                for item in values:
                    for symbol in _symbols(item):
                        mapped = {"USD": "$", "GBP": "£", "EUR": "€"}.get(symbol, symbol)
                        # a one-char symbol hugs the number; a code needs a space
                        return mapped if len(mapped) == 1 else mapped + " "
        return ""

    # --- cache -------------------------------------------------------------------

    def _cache_key(self, org_id: Any, page: str, payload_json: str) -> str:
        digest = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()[:32]
        return f"{org_id}:{page}:{digest}"

    def _cache_get(self, key: str) -> PageSummary | None:
        now = self._clock()
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None and (now - hit[0]) < self._cache_ttl:
                return hit[1]
            if hit is not None:
                self._cache.pop(key, None)
        return None

    def _cache_put(self, key: str, summary: PageSummary) -> None:
        with self._lock:
            if len(self._cache) > _CACHE_MAX_ENTRIES:
                for stale in sorted(self._cache, key=lambda k: self._cache[k][0])[
                    : _CACHE_MAX_ENTRIES // 2
                ]:
                    self._cache.pop(stale, None)
            self._cache[key] = (self._clock(), summary)
