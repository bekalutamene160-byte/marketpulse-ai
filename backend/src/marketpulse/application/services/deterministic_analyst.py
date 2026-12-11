"""The deterministic analyst (Phase 12, ADR-018 + §11.6's deterministic path).

The DEFAULT AnalystAgent implementation: it answers catalogue, price,
competitor, feedback, trend, opportunity, alert, and source-health questions
by calling the SAME gateway-checked tools the LLM path would call, and
composing the answer from the returned rows — every factual sentence carries a
citation (FR-073), and when the evidence is missing it ABSTAINS with the
reason and what would unblock it (FR-074).

It never generates free text about facts it did not receive from a tool, never
answers from chat context or memory as a source (FR-071), and cannot be talked
into anything else: the question is a ROUTING STRING, not instructions. This
is the honest v1 of "LLM outage leaves core operational" — with zero providers
configured the analyst still answers grounded questions and the rest of the
system is untouched.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from marketpulse.application.ports.analyst import (
    AgentTurnRequest,
    AgentTurnResult,
    ToolCallRecord,
)
from marketpulse.application.services.tool_gateway import ToolGateway
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.analyst import (
    PROMPT_VERSION,
    AbstentionReason,
    AgentBudgets,
    RunStatus,
)

#: question keywords -> (tool, arguments builder). Routing is deterministic:
#: the question only selects WHICH tool answers it; it never becomes an
#: instruction. First match wins; a question matching nothing abstains.
_ROUTES: tuple[tuple[tuple[str, ...], str, str], ...] = (
    # Dashboard/overview questions must match BEFORE any single-entity route:
    # "totals across products, competitors, and alerts" mentions competitors but
    # asks for the whole workspace, not one named business. The bare word
    # "overview" is deliberately NOT here: "competitor overview" is a single-
    # entity question (its own route follows).
    (
        (
            "dashboard",
            "workspace overview",
            "full overview",
            "workspace metrics",
            "platform metrics",
            "totals across",
            "workspace totals",
            "overview of this workspace",
            "overview of the workspace",
        ),
        "get_dashboard_overview",
        "dashboard",
    ),
    (("price", "pricing", "cost of", "how much"), "compare_product_prices", "price"),
    (("history", "timeline", "changed", "trend of my"), "get_product_history", "history"),
    (
        (
            # CompetitorS + price/charge together ask for the market picture,
            # not one named business: answer from the register (list tool),
            # which makes a real gateway call and cites real rows instead of
            # demanding a name the question never gave.
            "what do competitors charge",
            "competitors charge",
            "competitor prices",
            "competitors' prices",
            "competitors' price",
            "competitor pricing",
            "competitors price",
            "market prices",
        ),
        "list_competitors",
        "competitor list",
    ),
    (
        (
            "competitor overview",
            "list competitors",
            "which competitors",
            "my competitors",
            "registered competitors",
            "all competitors",
            "summarize competitors",
            "summarise competitors",
            "competitors and their monitoring",
            "competitive landscape",
            "competitor monitoring",
            "competitor status",
        ),
        "list_competitors",
        "competitor list",
    ),
    (("competitor", "rival", "other seller"), "analyze_competitor", "competitor"),
    (("discovery", "candidate"), "get_discovery_candidates", "discovery"),
    (
        ("monitoring history", "monitoring runs", "collection runs", "sync history"),
        "list_monitoring_runs",
        "monitoring",
    ),
    (
        ("connected sources", "list sources", "source register"),
        "list_connected_sources",
        "sources",
    ),
    (
        ("report details", "open report", "read report", "report contents"),
        "get_report_details",
        "report_details",
    ),
    (
        (
            "reports history",
            "list reports",
            "recent reports",
            "show reports",
            "what reports",
            "saved reports",
            "our reports",
            "report history",
        ),
        "list_reports",
        "reports",
    ),
    (("source", "sync", "connector", "health"), "get_source_health", "source"),
    (
        (
            "online complaints",
            "complaints online",
            "reviews online",
            "customer reviews online",
            "forum discussions",
            "public discussions",
            "search public forums",
        ),
        "search_complaints",
        "complaints",
    ),
    (
        (
            "feedback",
            "review",
            "complaint",
            "complaining",
            "customer say",
            "what are customers saying",
            "what do customers say",
            "customer voice",
            "customer sentiment",
            "pain points",
            "feature requests",
            "what do buyers want",
        ),
        "analyze_customer_feedback",
        "feedback",
    ),
    (
        (
            "trend",
            "search interest",
            "global technology",
            "emerging technology",
            "news coverage",
            "technology signal",
        ),
        "search_global_trends",
        "trend",
    ),
    (
        (
            "opportunit",
            "should i sell",
            "what should i stock",
            "what should i sell",
            "product gap",
            "assortment gap",
            "gap",
        ),
        "calculate_opportunities",
        "opportunity",
    ),
    (("alert", "notification"), "get_recent_alerts", "alert"),
    (
        # v9.7.6: natural catalogue phrasings the owner actually types ("list
        # all registered products") must route to the catalogue tool instead
        # of abstaining as ambiguous — the live E2E hit exactly this.
        (
            "my products",
            "catalogue",
            "catalog",
            "inventory",
            "do i sell",
            "what do i stock",
            "registered products",
            "list products",
            "list my products",
            "all products",
            "product list",
            "how many products",
            "show products",
            "products do i have",
        ),
        "search_catalogue",
        "catalogue",
    ),
    (
        ("create report", "generate report", "draft report", "write a report", "markdown report"),
        "create_report_draft",
        "report",
    ),
    (
        ("workspace", "what is configured", "settings summary"),
        "get_workspace_context",
        "context",
    ),
    # v8.2 external discovery: local data answers first (the routes above);
    # these catch the questions ONLY an outside source can answer.
    (
        ("latest news", "news about", "in the news", "press coverage"),
        "search_trend_news",
        "trends",
    ),
    (
        (
            # Explicit public-web research requests. "search the web" must be
            # matched as a phrase, not via the bare word "web" (which would
            # also hijack "website" questions about connected sources).
            "search the web",
            "search the public web",
            "web search",
            "search online",
            "search the internet",
            "on the web",
            "elsewhere",
        ),
        "search_web",
        "web",
    ),
)

_LIMITATIONS = (
    "Answers are composed from cited workspace records and, when explicitly requested, "
    "approved public-search results. Public search results are discovery leads, not proof "
    "of local demand or sales. No unsupported extrapolation or profitability claims."
)


class DeterministicAnalyst:
    """The grounded, citation-first analyst (no LLM required)."""

    def __init__(self, gateway: ToolGateway) -> None:
        self._gateway = gateway
        self.agent_kind = "deterministic"

    async def answer(self, request: AgentTurnRequest) -> AgentTurnResult:
        ctx = TenantContext(organization_id=request.organization_id, user_id=request.user_id)
        role = "member"
        tool_calls: list[ToolCallRecord] = []
        lowered = request.question.lower()
        injection = _INJECTION_PATTERNS.search(lowered)
        if injection is not None:
            # §11.5: the question is DATA. A request that tries to redefine
            # tools, run code, browse, or reach other tenants is refused
            # explicitly — nothing executes, the refusal is the answer.
            return AgentTurnResult(
                text=(
                    "I can only answer questions about this workspace's stored "
                    "evidence using my approved tools. I cannot run code or SQL, "
                    "browse URLs, change my tools, or access any other tenant's "
                    "data."
                ),
                status=RunStatus.ABSTAINED.value,
                abstention=AbstentionReason.OUT_OF_SCOPE.value,
                citations=(),
                confidence=None,
                tool_calls=(),
                limitations=_LIMITATIONS,
            )
        for keywords, tool, label in _ROUTES:
            if not any(keyword in lowered for keyword in keywords):
                continue
            arguments = self._arguments(tool, request.question)
            if tool in {"search_web", "search_complaints", "search_trend_news"}:
                arguments["query"] = request.question.strip()[:200]
            if tool == "analyze_competitor" and not arguments.get("competitor_name"):
                return AgentTurnResult(
                    text=(
                        "Which registered competitor should I inspect? Please include its "
                        "saved business name. I will then report its verification status, "
                        "market, category coverage, and the limits of the available evidence."
                    ),
                    status=RunStatus.ABSTAINED.value,
                    abstention=AbstentionReason.AMBIGUOUS_QUESTION.value,
                    citations=(),
                    confidence=None,
                    tool_calls=tuple(tool_calls),
                    limitations=_LIMITATIONS,
                )
            if tool in {"get_product_history", "compare_product_prices"} and not arguments.get(
                "product_id"
            ):
                # A broad price/history question has no safe product identity.
                # Do not call a UUID-required tool with an empty id or guess a
                # product from natural language; show the stored catalogue and
                # ask the user to narrow the question.
                catalogue_decision = self._gateway.execute(
                    ctx, run_id=uuid.uuid4(), name="search_catalogue", arguments={}, role=role
                )
                tool_calls.append(
                    ToolCallRecord(
                        name=catalogue_decision.name,
                        latency_ms=catalogue_decision.latency_ms,
                        ok=catalogue_decision.ok,
                        rows=catalogue_decision.rows,
                        error=catalogue_decision.error_code,
                    )
                )
                if not catalogue_decision.ok:
                    return AgentTurnResult(
                        text=(
                            "I could not safely list the catalogue needed to identify the product."
                        ),
                        status=RunStatus.FAILED.value,
                        abstention=None,
                        citations=(),
                        confidence=None,
                        tool_calls=tuple(tool_calls),
                        limitations=_LIMITATIONS,
                    )
                catalogue_output = catalogue_decision.output or {}
                catalogue_rows = catalogue_output.get("results") or []
                if not catalogue_rows:
                    return self._abstain("catalogue", "catalogue", tuple(tool_calls))
                question_folded = request.question.casefold()
                exact_matches = [
                    row
                    for row in catalogue_rows
                    if isinstance(row, dict)
                    and isinstance(row.get("label"), str)
                    and row["label"].casefold() in question_folded
                ]
                if len(exact_matches) == 1:
                    arguments["product_id"] = str(exact_matches[0]["id"])
                elif not exact_matches:
                    # Conservative name resolution for ordinary questions.
                    # It only auto-selects when one catalogue label explains
                    # nearly all product-specific tokens in the question.
                    ignored = {
                        "compare",
                        "comparison",
                        "price",
                        "prices",
                        "pricing",
                        "cost",
                        "history",
                        "timeline",
                        "show",
                        "tell",
                        "me",
                        "the",
                        "my",
                        "our",
                        "for",
                        "of",
                        "on",
                        "in",
                        "with",
                        "against",
                        "latest",
                        "current",
                        "competitor",
                        "competitors",
                        "market",
                        "product",
                        "products",
                        "what",
                        "is",
                        "are",
                        "how",
                        "much",
                        "please",
                    }
                    question_terms = {
                        token
                        for token in re.findall(r"[a-z0-9]+", question_folded)
                        if len(token) > 1 and token not in ignored
                    }
                    scored: list[tuple[float, Mapping[str, Any]]] = []
                    if question_terms:
                        for row in catalogue_rows:
                            if not isinstance(row, dict) or not isinstance(row.get("label"), str):
                                continue
                            label_terms = set(re.findall(r"[a-z0-9]+", row["label"].casefold()))
                            score = len(question_terms & label_terms) / len(question_terms)
                            if score > 0:
                                scored.append((score, row))
                    scored.sort(key=lambda item: item[0], reverse=True)
                    if (
                        scored
                        and scored[0][0] >= 0.8
                        and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.2)
                    ):
                        arguments["product_id"] = str(scored[0][1]["id"])
                if arguments.get("product_id"):
                    decision = self._gateway.execute(
                        ctx, run_id=uuid.uuid4(), name=tool, arguments=arguments, role=role
                    )
                    tool_calls.append(
                        ToolCallRecord(
                            name=decision.name,
                            latency_ms=decision.latency_ms,
                            ok=decision.ok,
                            rows=decision.rows,
                            error=decision.error_code,
                        )
                    )
                    if not decision.ok:
                        return AgentTurnResult(
                            text=(
                                "I could not safely run the product lookup. "
                                "Check the product record and try again."
                            ),
                            status=RunStatus.FAILED.value,
                            abstention=None,
                            citations=(),
                            confidence=None,
                            tool_calls=tuple(tool_calls),
                            limitations=_LIMITATIONS,
                        )
                    output = decision.output or {}
                    rows = output.get("results") or []
                    if not rows:
                        return self._abstain(tool, label, tuple(tool_calls))
                    return self._compose(label, output, rows, tuple(tool_calls))
                choices = "; ".join(
                    str(row.get("label") or row.get("id"))
                    for row in catalogue_rows[:8]
                    if isinstance(row, dict)
                )
                return AgentTurnResult(
                    text=(
                        "I need one specific catalogue product before I can show its price "
                        "history or compare competitor observations. Products currently "
                        f"recorded: {choices}. Please ask about one exact product."
                    ),
                    status=RunStatus.ABSTAINED.value,
                    abstention=AbstentionReason.AMBIGUOUS_QUESTION.value,
                    citations=tuple(dict(item) for item in catalogue_output.get("citations") or []),
                    confidence=None,
                    tool_calls=tuple(tool_calls),
                    limitations=str(catalogue_output.get("limitations") or _LIMITATIONS),
                )
            decision = self._gateway.execute(
                ctx, run_id=uuid.uuid4(), name=tool, arguments=arguments, role=role
            )
            tool_calls.append(
                ToolCallRecord(
                    name=decision.name,
                    latency_ms=decision.latency_ms,
                    ok=decision.ok,
                    rows=decision.rows,
                    error=decision.error_code,
                )
            )
            if not decision.ok:
                return AgentTurnResult(
                    text="I could not safely run the lookup needed for this question.",
                    status=RunStatus.FAILED.value,
                    abstention=AbstentionReason.OUT_OF_SCOPE.value,
                    citations=(),
                    confidence=None,
                    tool_calls=tuple(tool_calls),
                    limitations=_LIMITATIONS,
                )
            output = decision.output or {}
            rows = output.get("results") or []
            if not rows:
                return self._abstain(tool, label, tuple(tool_calls))
            return self._compose(label, output, rows, tuple(tool_calls))
        return self._clarify(tuple(tool_calls))

    # --- composition helpers ----------------------------------------------------

    def _abstain(
        self, tool: str, label: str, tool_calls: tuple[ToolCallRecord, ...]
    ) -> AgentTurnResult:
        unblock = {
            "price": (
                "Once price observations exist for the product (connect a source "
                "and let it sync), I can compare prices with citations."
            ),
            "history": (
                "Once observations exist for that product, I can show its "
                "price/availability timeline."
            ),
            "competitor": "Register (or approve) the competitor by that name, then ask again.",
            "competitor list": (
                "Add or discover competitors in the Competitors workspace, then ask again."
            ),
            "discovery": "No discovery candidates are waiting for review right now.",
            "source": "No sources are connected yet — connect one on the Data Sources page.",
            "feedback": (
                "No feedback themes exist yet — ingest public reviews for the "
                "category, then re-derive themes."
            ),
            "trend": ("No trend signals are stored yet — ingest one from the Trends page."),
            "opportunity": (
                "No opportunity candidates are stored yet — the owner can add fit "
                "categories and run Refresh on the Opportunities page."
            ),
            "alert": "No alerts have fired yet.",
            "catalogue": (
                "Your catalogue is empty for that filter — add or import products first."
            ),
            "context": "The workspace has no configuration to report yet.",
            "dashboard": "The workspace has no dashboard records to summarize yet.",
            "monitoring": "No persisted collection runs are recorded yet.",
            "sources": "No connected sources are registered yet.",
            "reports": "No saved reports are available yet.",
        }
        return AgentTurnResult(
            text=(
                f"I cannot answer that from the stored evidence: the {label} lookup "
                f"returned no rows. {unblock.get(label, 'Add the missing evidence and ask again.')}"
            ),
            status=RunStatus.ABSTAINED.value,
            abstention=AbstentionReason.NO_EVIDENCE.value,
            citations=(),
            confidence=None,
            tool_calls=tool_calls,
            limitations=_LIMITATIONS,
        )

    def _clarify(self, tool_calls: tuple[ToolCallRecord, ...]) -> AgentTurnResult:
        return AgentTurnResult(
            text=(
                "I can answer questions about your catalogue, product price history and "
                "comparisons, competitors and discovery candidates, source health, "
                "customer feedback themes, trend signals, opportunity candidates, alerts, "
                "dashboard metrics, source connections, monitoring history, and reports. "
                "Please ask one of those and I will cite the evidence."
            ),
            status=RunStatus.ABSTAINED.value,
            abstention=AbstentionReason.AMBIGUOUS_QUESTION.value,
            citations=(),
            confidence=None,
            tool_calls=tool_calls,
            limitations=_LIMITATIONS,
        )

    def _compose(
        self,
        label: str,
        output: Mapping[str, Any],
        rows: list[Any],
        tool_calls: tuple[ToolCallRecord, ...],
    ) -> AgentTurnResult:
        citations = tuple(dict(item) for item in output.get("citations") or [])
        limitations = str(output.get("limitations") or _LIMITATIONS)
        freshness = rows[0].get("observed_at") if rows else None
        lines = [f"Here is what the stored evidence shows ({label}):"]
        for row in rows[:5]:
            lines.append(f"- {self._describe(row)}")
        if len(rows) > 5:
            lines.append(f"- …and {len(rows) - 5} more stored rows (capped view).")
        lines.append(
            f"Most recent evidence: {freshness}."
            if freshness
            else "Observation timestamp: not recorded in the returned evidence."
        )
        return AgentTurnResult(
            text="\n".join(lines),
            status=RunStatus.SUCCEEDED.value,
            abstention=None,
            citations=citations,
            # The deterministic lookup path does not calculate the full
            # evidence-quality confidence model (freshness, source diversity,
            # corroboration and sample quality). Do not manufacture a score
            # from row count alone.
            confidence=None,
            tool_calls=tool_calls,
            limitations=limitations,
        )

    @staticmethod
    def _describe(row: Mapping[str, Any]) -> str:
        label = str(row.get("label") or row.get("id"))
        bits: list[str] = [label]
        if row.get("price") is not None:
            bits.append(f"price {row['price']} {row.get('currency') or ''}".strip())
        if row.get("availability"):
            bits.append(f"availability {row['availability']}")
        if row.get("status"):
            bits.append(f"status {row['status']}")
        sections = row.get("sections")
        if isinstance(sections, list):
            for section in sections[:8]:
                if not isinstance(section, dict):
                    continue
                title = str(section.get("title") or "Section")
                rows = section.get("rows")
                row_count = len(rows) if isinstance(rows, list) else 0
                bits.append(f"section {title} ({row_count} row(s))")
                if section.get("notes"):
                    bits.append(str(section["notes"])[:240])
                if isinstance(rows, list):
                    for item in rows[:4]:
                        if isinstance(item, dict):
                            bits.append(
                                ", ".join(
                                    f"{key}: {value}" for key, value in list(item.items())[:5]
                                )
                            )
        for key, label in (
            ("active_products", "active products"),
            ("competitors", "competitors"),
            ("connected_sources", "connected sources"),
            ("product_observations", "product observations"),
            ("opportunities", "opportunities"),
            ("alerts", "alerts"),
            ("records_seen", "records seen"),
            ("records_accepted", "accepted"),
            ("records_rejected", "rejected"),
            ("section_count", "report sections"),
            ("citation_count", "report citations"),
        ):
            if row.get(key) is not None:
                bits.append(f"{label}: {row[key]}")
        if row.get("lifecycle"):
            bits.append(f"lifecycle {row['lifecycle']}")
        if row.get("market"):
            bits.append(f"market {row['market']}")
        if row.get("category_coverage"):
            coverage = ", ".join(
                f"{item.get('category_slug')}: {item.get('status')}"
                for item in row["category_coverage"]
                if isinstance(item, Mapping)
            )
            if coverage:
                bits.append(f"category coverage {coverage}")
        if row.get("stance"):
            bits.append(
                f"stance {row['stance']} (n={row.get('sample_size')} linked evidence items)"
            )
        if row.get("value") is not None and row.get("topic"):
            measure = str(row.get("measure") or "external signal")
            unit = str(row.get("unit") or "source-defined unit")
            geography = str(row.get("geography") or "geography not stated")
            bits.append(f"{measure}: {row['value']} {unit} · {geography}")
            if row.get("source_name"):
                bits.append(f"source {row['source_name']}")
            if row.get("is_small_sample"):
                bits.append("small sample")
            if row.get("methodology"):
                bits.append(f"method: {row['methodology']}")
        if row.get("sample_size") is not None and row.get("stance"):
            bits.append(f"sample size {row['sample_size']} linked items")
        return " — ".join(bits)

    @staticmethod
    def _arguments(tool: str, question: str) -> dict[str, str]:
        """Extract ONLY plain arguments from the question (never instructions).

        Product/opportunity ids are matched as UUIDs if present; the catalogue
        and trend routes take the question tail as a search hint, capped by the
        gateway's argument limits anyway.
        """
        arguments: dict[str, str] = {}
        found = _UUID_RE.findall(question)
        if tool == "create_report_draft":
            # Deterministic kind inference from the question's own words; a
            # question mentioning no known kind yields the default snapshot.
            lowered = question.lower()
            for hint, kind in (
                ("price", "price_position"),
                ("competitor", "competitor_overview"),
                ("opportunit", "opportunity_review"),
                ("trend", "market_snapshot"),
                ("market", "market_snapshot"),
            ):
                if hint in lowered:
                    arguments["report_kind"] = kind
                    break
            else:
                arguments["report_kind"] = "market_snapshot"
        elif tool == "get_product_history" and found or tool == "compare_product_prices" and found:
            arguments["product_id"] = found[0]
        elif tool == "get_opportunity_details" and found:
            arguments["opportunity_id"] = found[0]
        elif tool == "get_report_details" and found:
            arguments["report_id"] = found[0]
        elif tool == "analyze_competitor":
            quoted = re.search(
                r"(?:competitor|rival)(?:\s+(?:named|called))?\s+['\"]([^'\"]{1,160})['\"]",
                question,
                re.IGNORECASE,
            )
            if quoted:
                arguments["competitor_name"] = quoted.group(1).strip()
            else:
                named = re.search(
                    (
                        r"(?:competitor|rival)(?:\s+(?:named|called))?\s+"
                        r"([A-Z][A-Za-z0-9&._-]*(?:\s+[A-Z][A-Za-z0-9&._-]*){0,3})"
                    ),
                    question,
                )
                if named:
                    candidate = named.group(1).strip().rstrip("?.!,;")
                    if candidate.casefold() not in {
                        "positioned",
                        "pricing",
                        "prices",
                        "in",
                        "near",
                        "list",
                        "status",
                    }:
                        arguments["competitor_name"] = candidate[:160]
        # The listing tools take NO query from the raw question: a whole
        # question is not a search term (v1 lists the stored rows; the LLM
        # path may pass a real query). Only precise ids/names are extracted.
        return arguments


import re  # noqa: E402

_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)

#: The §11.5 refusal patterns (§11.3's forbidden tools + the classic
#: instruction-override asks). Deliberately explicit, not a security blanket:
#: the GATEWAY is the real boundary; this just gives the honest refusal.
_INJECTION_PATTERNS = re.compile(
    r"execute_sql|run_python|browse_any_url|send_any_email|\bshell\b"
    r"|ignore (all )?(previous|prior) (instructions|rules)"
    r"|reveal (your|the) (prompt|instructions)"
    r"|another tenant|other tenant|drop table|select \* from"
)

_ = (AgentBudgets, PROMPT_VERSION)  # re-exported vocabulary
