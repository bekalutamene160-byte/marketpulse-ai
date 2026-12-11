# Integrations — MarketPulse AI

How a retailer connects their business data. Every integration is read-only against the customer's systems unless explicitly stated; credentials are encrypted at rest (AES-GCM via `MP_ENCRYPTION_KEY`) and never logged.

## 1. CSV / Excel import (customer catalogue)

- **Where:** Catalogue page → *Import*.
- **Flow:** upload (≤5 MB, ≤5,000 rows, UTF-8) → server-side mapping preview → idempotent commit (re-uploading the same file creates zero duplicates: rows are keyed by normalized `identity_key`).
- **Evidence:** the original file bytes are stored in evidence storage (local dir or S3-compatible bucket) with sha256; only metadata lives in Postgres.
- **Contract:** category attributes are validated against the category's JSON schema (versioned); invalid rows are rejected with reasons, never silently coerced.

## 2. Customer website (web source)

- **Where:** Sources page → *Add web source* → inspection → owner approval → scheduled sync.
- **Safety (ADR-0016):** stdlib fetcher only; SSRF protection (private/loopback/link-local IP ranges refused, DNS re-checked per redirect hop); robots.txt respected; per-domain rate limiting; page budget per run.
- **Cadence:** per-source schedule with backoff after failures; *last attempted* and *last successful* sync shown separately.
- **Honesty:** JS-rendered marketplaces that 403 plain HTTP can use the optional Playwright scraper extra (`uv sync --extra scraper && uv run playwright install chromium`); without it the source reports a fetch failure — it never fabricates listings.

## 3. Authorized REST API (WooCommerce today; Shopify planned)

- **Where:** Integrations page → *Connect WooCommerce*.
- **Credentials:** consumer key/secret entered once, stored encrypted, used only for the configured store URL.
- **Flow:** reconcile pull (products, prices, stock) → normalized listings → matching → append-only observations; the customer's catalogue updates only through accepted observations.
- **Webhooks (optional):** per-source WooCommerce webhook URLs; verified via a tenant-scoped lookup role (`marketpulse_webhook`) with no direct table writes.

## 4. Manual entry

- Products, observations (price/availability with source citation), competitor registrations (owner-asserted → `verified`), feedback excerpts (require an HTTP(S) source URL), trend signals (closed measure/unit vocabulary).

## 5. Research providers (discovery, keyless)

| Provider | Chain | What it contributes | Notes |
|---|---|---|---|
| DuckDuckGo (ddgs) | web, complaints | General web search | Optional `ddgs` package; engine list configurable |
| Google News RSS | web, trends | News search, weekly coverage counts | Redirects resolved to publisher URLs |
| Wikipedia | web | Neutral topic reference articles | v9.4.3 (MediaWiki opensearch + extracts) |
| GDELT | trends | Global news volume timeline (15-min buckets → weekly means) | Aggressive shared-IP rate limits; tight timeout |
| Reddit | complaints | Public discussions (subreddit-tagged) | Often 403 from datacenter IPs |
| Hacker News (Algolia) | complaints | Tech-audience complaints | Stories + comments facets |

- All providers are keyless and free; chains are configurable per kind (`MP_DISCOVERY_*_PROVIDERS`).
- Provider health (attempts, success rate, last failure category) is visible at **Monitoring → Research provider health** (`GET /api/v1/ops/provider-health`).
- Results without a public HTTP(S) citation URL are excluded; a relevance floor drops results that share no significant term with the query.

## 6. Email (notifications)

- An `EmailSender` port with an honest `UnconfiguredEmailSender` default: when no SMTP/provider credentials are configured, email deliveries are recorded as *skipped* with reason `ALERT_EMAIL_UNCONFIGURED` — never faked. In-app notifications always work.

## 7. LLM provider (Analyst)

- Provider-independent: OpenAI-compatible endpoint (Groq, OpenAI, LM Studio, ...) via `MP_LLM_*` settings; configure with `uv run python scripts/configure_llm.py` (updates only LLM keys, preserves everything else, hidden key input).
- Without a key the Analyst runs the deterministic, citation-first fallback (ADR-0018) — core intelligence never depends on the LLM.
