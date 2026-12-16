"""The hybrid analyst (v9.7.6): per-task routing across BOTH capabilities.

The owner's directive: the analyst must "strictly have both capabilities
based on the task — not only deterministic". So one agent now carries both:

- LOOKUP-shaped questions ("list my competitors", "how many products",
  "read report X", "dashboard totals") that the deterministic router answers
  with a succeeded, grounded result are served by the DETERMINISTIC
  capability — instant, zero tokens, immune to provider outages and token
  limits.
- Everything else (analysis, comparison, synthesis, why/how, open questions)
  goes to the LLM capability with its full toolset.
- When the LLM capability fails hard (provider rejected the request — the
  Groq 8000-TPM 413s, rate limit, outage, invalid answer), the turn does NOT
  die: the deterministic capability answers it from the same gateway-checked
  tools when it can. The handoff is recorded in the answer's limitations so
  the run record shows exactly which capability served and why.

The routing is honest and inspectable: the run's limitations line always says
which capability answered.
"""

from __future__ import annotations

import dataclasses
import logging
import re

from marketpulse.application.ports.analyst import (
    AgentTurnRequest,
    AgentTurnResult,
    AnalystAgent,
)
from marketpulse.domain.analyst import AbstentionReason

_LOGGER = logging.getLogger(__name__)

#: Questions containing ANY of these are reasoning/synthesis tasks: they go to
#: the LLM capability even when a deterministic route technically matches
#: (e.g. "compare my competitors' prices" mentions competitors, but listing
#: them is not the comparison the user asked for).
_ANALYSIS_INTENT = re.compile(
    r"\b(why|how\s+(come|does|do|did|can|should|much\s+(better|worse))|should|"
    r"compar[ei]|compariso|analy[sz]e|analy[sz]is|insight|recommend|"
    r"strategy|strategic|improve|improving|better|worse|best|worst|"
    r"forecast|predict|summar|synthes|explain|meaning|implications?|"
    r"correlat|relations?hip|impact|affect|opinion|advice|advise|"
    r"help\s+me\s+understand|thoughts?\b)\b",
    re.IGNORECASE,
)

#: Questions LOOKING like a data retrieval are eligible for the deterministic
#: fast path (combined with: a deterministic route actually answered them).
_LOOKUP_INTENT = re.compile(
    r"\b(list|show|display|what\s+(is|are|was|were)|which|who|when|where|"
    r"how\s+(many|much)|count|total|number\s+of|read|open|get|find|status|"
    r"price|prices|competitor|competitors|overview|report|reports|dashboard|"
    r"catalogue|catalog|products?|items?|orders?|sources?|alerts?|memor(y|ies)|"
    r"latest|current|saved|top)\b",
    re.IGNORECASE,
)

#: Upper bound for the deterministic fast path: long, multi-clause questions
#: usually carry context the keyword router cannot see.
_MAX_FAST_PATH_CHARS = 160

#: v10.2: greetings and identity small talk NEVER reach the LLM. The live
#: deployment exposed the failure mode: the old system prompt told the model to
#: answer "hello" with status succeeded and NO citations, while the grounding
#: validator rejects every citation-free succeeded answer — so a plain "hello"
#: failed twice as a grounding violation and surfaced as an error-looking wall
#: of text. A greeting carries no factual claims: answer it here, instantly,
#: with zero tokens, BEFORE either capability is consulted. The FULL-match
#: pattern is deliberate: "hello, compare my competitors" still routes to the
#: LLM because the task part is the real question.
_GREETING = re.compile(
    r"^(?:hi+|hello+|hey+|yo|greetings?|good\s*(?:morning|afternoon|evening)|"
    r"thanks?|thank\s*you|thx|ty|how\s+are\s+you|what'?s\s+up|sup|"
    r"who\s+are\s+you(?:r\s+name)?|what\s+can\s+you\s+do|what\s+is\s+your\s+name)"
    r"[\s!,.!?…]*"
    r"(?:\b(?:there|folks|everyone|guys|all)\b)?"
    r"[\s!,.!?…]*$",
    re.IGNORECASE,
)

_GREETING_REPLY = (
    "Hi! I am the MarketPulse AI analyst. I answer questions about YOUR workspace "
    "with cited evidence — catalogue and price history, competitors, customer "
    "voice themes, global trends, opportunities, sources, monitoring, and saved "
    "reports. Try: \u201cWhich competitors are registered?\u201d or \u201cSummarize my "
    "customer feedback themes\u201d."
)


def _is_small_talk(question: str) -> bool:
    """True when the question is ONLY a greeting / identity turn (no task)."""
    return _GREETING.match(question.strip()) is not None


def _is_lookup_shaped(question: str) -> bool:
    """True when the question reads as a retrieval, not a reasoning task."""
    if len(question) > _MAX_FAST_PATH_CHARS:
        return False
    if _ANALYSIS_INTENT.search(question):
        return False
    return _LOOKUP_INTENT.search(question) is not None


#: v10.3: the degraded answer when NEITHER capability could serve the turn.
#: Warm and human (the owner's directive: a refusal must never read like an
#: error), honest about the transient cause, and actionable: retry soon, or
#: ask a direct data question the deterministic capability serves instantly.
_DEGRADED_TEXT_TEMPLATE = (
    "I could not finish the full analysis just now — the AI reasoning engine "
    "is briefly unavailable (the provider is rate-limiting or restarting; this "
    "usually clears within a minute). Nothing in your workspace was affected.\n"
    "{context_line}"
    "You can:\n"
    "• Try the same question again in a moment — I will run the full reasoning "
    "engine as soon as the provider answers.\n"
    "• Ask a direct question I can answer instantly from your own data, e.g. "
    "\u201cWhich competitors are registered?\u201d, \u201cHow many products are in my "
    "catalogue?\u201d or \u201cWhat is in my latest report?\u201d."
)


def _degraded_result(standby: AgentTurnResult, error: Exception) -> AgentTurnResult:
    """Compose the honest provider-unavailable abstention (v10.3, never raises).

    The deterministic standby's own text — e.g. \u201cYour catalogue is empty for
    that filter — add or import products first\u201d — is carried over as context
    when present: it is deterministic output about the real workspace state,
    so it is safe to show and often answers half of the question already.
    """
    standby_note = standby.text.strip() if standby.text else ""
    context_line = (
        f"What I checked directly in your data first: {standby_note}\n" if standby_note else ""
    )
    return AgentTurnResult(
        text=_DEGRADED_TEXT_TEMPLATE.format(context_line=context_line),
        status="abstained",
        abstention=AbstentionReason.PROVIDER_UNAVAILABLE.value,
        citations=(),
        confidence=None,
        tool_calls=(),
        limitations=(
            "the LLM capability failed this turn "
            f"({type(error).__name__}) and the deterministic capability had no "
            "route for the question either; answered with the honest degraded "
            "abstention instead of an error"
        ),
    )


class HybridAnalyst:
    """Per-task router: deterministic for lookups, LLM for reasoning, and a
    deterministic safety net when the LLM provider fails."""

    agent_kind = "hybrid"

    # Typed against the internal AnalystAgent protocol (both capabilities
    # implement it) instead of ``object``: the turn path then returns real
    # AgentTurnResult values, not Any, and the attr-defined ignores go away.
    def __init__(self, deterministic: AnalystAgent, llm: AnalystAgent) -> None:
        self._deterministic = deterministic
        self._llm = llm

    async def answer(self, request: AgentTurnRequest) -> AgentTurnResult:
        # v10.2 greeting fast path (see _GREETING): an honest abstention with
        # no fabricated citations, zero tokens, and no provider dependency.
        if _is_small_talk(request.question):
            return AgentTurnResult(
                text=_GREETING_REPLY,
                status="abstained",
                abstention=AbstentionReason.SMALL_TALK.value,
                citations=(),
                confidence=None,
                tool_calls=(),
                limitations="answered by the deterministic capability (greeting fast path)",
            )
        # The deterministic router is cheap (keyword match + tool calls, zero
        # tokens). Run it once up front: it either serves the fast path or
        # stands by as the LLM's safety net.
        standby = await self._deterministic.answer(request)

        if standby.status == "succeeded" and _is_lookup_shaped(request.question):
            note = "answered by the deterministic capability (lookup fast path)"
            limitations = f"{standby.limitations} {note}".strip() if standby.limitations else note
            return dataclasses.replace(standby, limitations=limitations)

        # Reasoning task (or the router could not answer it): the LLM
        # capability owns the turn.
        try:
            return await self._llm.answer(request)
        except Exception as error:  # noqa: BLE001 - the deterministic net catches provider failure
            # v9.8: the fallback must be VISIBLE. A silent swallow made LLM
            # misconfiguration indistinguishable from "the model chose the
            # deterministic path" — the owner's log now shows exactly why.
            _LOGGER.warning(
                "analyst LLM capability failed for run %s (%s: %.180s) — "
                "the deterministic capability answers instead",
                request.run_id,
                type(error).__name__,
                str(error),
            )
            if standby.status == "succeeded":
                note = (
                    "the LLM provider could not complete this turn "
                    "(rejected, rate limited, or over its token budget); answered by the "
                    "deterministic capability from the same workspace tools"
                )
                limitations = (
                    f"{standby.limitations} {note}".strip() if standby.limitations else note
                )
                return dataclasses.replace(standby, limitations=limitations)
            # v10.3 (the owner's "no more guessing" directive): when NEITHER
            # capability can answer, the turn still never ends in an error
            # wall. The old behavior re-raised and surfaced as "The AI Analyst
            # is temporarily unavailable (the configured LLM provider did not
            # answer)" — indistinguishable from a broken product. Now the turn
            # returns an honest, user-friendly degraded abstention: what
            # happened in plain words, what still works, and exactly what to
            # do next (retry soon, or ask a direct question the deterministic
            # capability serves instantly).
            _LOGGER.warning(
                "analyst run %s degraded: neither capability answered (%s) — "
                "serving the honest provider-unavailable abstention",
                request.run_id,
                type(error).__name__,
            )
            return _degraded_result(standby, error)
