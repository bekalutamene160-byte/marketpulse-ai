# ADR 0027: Web collection uses the stdlib HTTP client and HTMLParser, with policy in the domain layer

- Status: accepted
- Date: 2026-11-23
- Blueprint reference: section 8.5 (bounded public-web collection), section 22 (ADR-016 supersedes nothing; this concretizes it)

## Context
Phase 6 needed to fetch and parse public catalogue pages. The obvious choices —
`httpx`/`requests` plus BeautifulSoup/Playwright — bring a large dependency surface,
and Playwright additionally requires a browser runtime on every worker host. None of
them enforce OUR safety policy: SSRF protection must happen between DNS resolution and
socket connect, robots awareness must happen before every request, and byte/time budgets
must cap the wire read. A framework client would leave these to be layered on top, with
the risk that some call path forgets one.

## Decision
The fetcher is a single synchronous client built on `http.client` and `socket` from the
stdlib. Every request passes, in order: URL policy (scheme/structure), DNS resolution
followed by a deny-list check on EVERY resolved address (loopback, private, link-local
including the cloud metadata endpoint, multicast, reserved, unspecified; IPv4-mapped
IPv6 unwrapped), robots.txt (RFC 9309 subset, longest-match, cached per fetcher), and
only then a connection dialed to the VALIDATED IP while keeping the real hostname for
TLS SNI and the Host header. Budgets (timeout, byte cap with streaming enforcement,
redirect cap) are data on `WebCollectPolicy`. Parsing is stdlib `html.parser` with
JSON-LD priority and honest fallbacks; the extractor version is recorded on every
record. A browser-based fallback (Playwright) remains a future adapter behind the same
ports if JavaScript-rendered sites demand it.

## Alternatives considered
- `httpx` + BeautifulSoup: ergonomics, but no control over the dial target without
  custom transport anyway; extra dependency weight for the same policy code.
- Playwright from day one: covers JS sites, but a browser on every worker is a large
  operational cost and it does not remove the need for the same SSRF/robots/budget
  policy before any navigation.

## Consequences
Full control over the safety sequence with zero new runtime dependencies; the policy is
testable in isolation (unit tests host a real local HTTP server and swap the resolver
and validator seams; the DEFAULT validator is the strict one). The cost is explicit
code for redirect handling, chunked reads and TLS — all bounded and now covered by 19
fetcher tests. Sites that require JavaScript will fail content-type/parse honestly and
surface as `not_verified` capabilities rather than pretending.

## Verification
First exercised in Phase 6: `tests/unit/test_web_fetcher.py` (19 tests on a real
`http.server`), `tests/unit/test_web_policy.py` (SSRF deny-list, robots, redirects,
budgets), and the live vertical in `tests/integration/test_web_sources_live.py`.
