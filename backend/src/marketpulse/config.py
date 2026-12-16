"""Typed, validated runtime configuration.

Values come from environment variables prefixed with ``MP_`` and, for local work, from a
``.env`` file in the current directory. Real environment variables always win over ``.env``.

Design rules (blueprint 19.4):
- Validate at startup. A bad value must crash the process immediately.
- Fail closed. staging/production refuse to start with a missing or insecure setting
  instead of silently falling back to a development default.
- Secrets are ``SecretStr`` so they never appear in logs, reprs, or error messages.
- No business data here. Markets, currencies and categories are tenant data that live in
  the database (blueprint 4.1, principle 11), never in process configuration.

Phase 1 adds the migration/app-role settings (ADR-0022, ADR-0023) and the dev tenant
header switch (ADR-0024).
"""

import re
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic_settings.sources import ENV_FILE_SENTINEL, DotenvType

Environment = Literal["local", "test", "staging", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

_POSTGRES_PREFIXES = ("postgresql://", "postgres://", "postgresql+psycopg://")
_REDIS_PREFIXES = ("redis://", "rediss://")
_TLS_SSLMODES = ("sslmode=require", "sslmode=verify-ca", "sslmode=verify-full")

# A role name is interpolated into DDL/GRANTs, so it must be a safe unquoted
# Postgres identifier: start with a lowercase letter, then letters/digits/underscore.
# Underscores are allowed (they are valid in Postgres identifiers, e.g.
# `marketpulse_app`); hyphens are not, because they would require quoting.
_ROLE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


def _diagnose_env_file(path: Path) -> None:
    """Fail loudly when the .env file exists but is not UTF-8-decodable text.

    This prevents the WORST failure mode an operator can hit: a file saved as
    UTF-16 *without* a BOM still decodes "successfully" as UTF-8 (every character
    is simply followed by a NUL byte), so dotenv finds no recognizable keys and
    Settings silently runs on PURE DEFAULTS — migrations fail with "no URL",
    integration tests skip, redis looks unconfigured, and nothing points at the
    real cause. NUL bytes make the cause unmistakable, so raise immediately.
    """
    try:
        raw = path.read_bytes()
    except OSError:
        return  # unreadable/missing: let the normal config machinery report it
    if b"\x00" not in raw[:4096]:
        return
    flavor = "UTF-16 with BOM" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "UTF-16 without BOM"
    raise ValueError(
        f"The env file {path.resolve()} contains NUL bytes — it is saved as {flavor} "
        "(most likely via an editor's 'Unicode' / 'UTF-16' save-as option), which this "
        "application cannot read: every value in it would be silently ignored. "
        "Re-save the file as plain UTF-8 (Windows Notepad: Save as -> Encoding 'UTF-8'; "
        "VS Code: 'Save with Encoding' -> 'UTF-8'), keeping the same content, then "
        "verify with: uv run python scripts/check_setup.py"
    )


# The URL fields whose silent loss caused real incidents. If the .env file VISIBLY
# sets one of these (non-blank, uncommented) but Settings received NO value, one of
# two silent mechanisms ate it: a real environment variable — even an EMPTY one —
# shadowing the file, or a dotenv parse error (which is only a warning, never an
# exception). Either way the process would run on pure defaults; refuse instead.
_WATCHED_URL_FIELDS = (
    ("database_url", "MP_DATABASE_URL"),
    ("database_direct_url", "MP_DATABASE_DIRECT_URL"),
    ("database_provision_url", "MP_DATABASE_PROVISION_URL"),
    ("database_webhook_url", "MP_DATABASE_WEBHOOK_URL"),
    ("redis_url", "MP_REDIS_URL"),
)
_SET_LINE = re.compile(r"^[ \t]*(?:export[ \t]+)?(MP_[A-Z0-9_]+)[ \t]*=")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        # utf-8-sig tolerates a UTF-8 BOM written by some Windows editors; a BOM on
        # the first line would otherwise poison the first key's name.
        env_file_encoding="utf-8-sig",
        env_prefix="MP_",
        case_sensitive=False,
        extra="ignore",  # unrelated environment variables are not an error
        # Fields with a validation_alias (MP_EXPOSE_SESSION_TOKEN) still accept
        # their python name as a constructor kwarg - tests rely on that.
        populate_by_name=True,
        # A failed validation must never echo the offending value: it may be a password.
        hide_input_in_errors=True,
    )

    def __init__(
        self,
        _env_file: DotenvType | None = ENV_FILE_SENTINEL,
        **values: Any,
    ) -> None:
        """Check the .env file BEFORE and AFTER parsing so nothing is lost silently.

        BEFORE: a file with the wrong encoding (UTF-16 etc.) fails loudly instead of
        yielding zero keys. AFTER: a value the file visibly sets must have actually
        arrived — a file that only *partially* parses (dotenv reports parse errors
        as warnings and keeps going) or is shadowed by a stale empty environment
        variable would otherwise still run on pure defaults. ``_env_file=None``
        (tests, scripts that use real environment variables only) skips both checks.
        """
        configured = (
            self.model_config.get("env_file") if _env_file is ENV_FILE_SENTINEL else _env_file
        )
        env_files: Sequence[str | Path] | None
        if configured is None:
            env_files = None
        elif isinstance(configured, (str, Path)):
            env_files = [configured]
        else:
            env_files = list(configured)
        if env_files is not None:
            for candidate in env_files:
                path = Path(candidate).expanduser()
                if path.is_file():
                    _diagnose_env_file(path)
        super().__init__(_env_file=_env_file, **values)
        if env_files is not None:
            self._verify_env_file_values(env_files)

    def _verify_env_file_values(self, env_files: Sequence[str | Path]) -> None:
        """Fail loudly when the .env sets a watched URL that Settings did NOT get."""
        for candidate in env_files:
            path = Path(candidate).expanduser()
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError):
                continue  # unreadable files are diagnosed by _diagnose_env_file
            file_values: dict[str, str] = {}
            for line in text.splitlines():
                match = _SET_LINE.match(line)
                if match:
                    file_values[match.group(1)] = line.split("=", 1)[1].strip()
            for field_name, env_name in _WATCHED_URL_FIELDS:
                if not file_values.get(env_name):
                    continue  # not set in the file, or deliberately blank
                if getattr(self, field_name) is not None:
                    continue  # arrived — from the file or from a real variable
                raise ValueError(
                    f"The env file {path.resolve()} sets {env_name}, but Settings "
                    "received NO value for it — the setting was silently dropped. Two "
                    "mechanisms can do this: (1) a real environment variable "
                    f"{env_name} (even an EMPTY one, e.g. left over from an earlier "
                    "'setx' or a System Properties entry) overrides the .env file — "
                    "inspect with 'Get-ChildItem env:MP_*' and clear it, or (2) "
                    "python-dotenv could not parse the statement (it prints 'could "
                    "not parse statement starting at line N' warnings instead of "
                    "failing — look for them in the output above). Rebuild the .env "
                    "from .env.example if in doubt, then verify with: "
                    "uv run python scripts/check_setup.py"
                )

    environment: Environment = "local"
    log_level: LogLevel = "INFO"
    log_json: bool = False  # JSON lines for log aggregators; plain text for humans

    # PostgreSQL system of record (blueprint ADR-002). Optional only so that local
    # development can start before a database exists; readiness reports it honestly.
    # This is the POOLED connection the application uses, connected as marketpulse_app.
    database_url: SecretStr | None = None
    # The DIRECT (non-pooled) owner connection, used by Alembic and database-role
    # bootstrap only. Production API services must not receive this variable. Local/test
    # retain a compatibility fallback for signup and webhook lookup while migrating
    # existing developer setups to the dedicated runtime-role URLs below.
    database_direct_url: SecretStr | None = None
    # Narrow runtime roles. The provisioning role is used only for first-account
    # creation; the webhook role can read only the source fields needed to verify
    # signed deliveries before a tenant context is known. Never point either at
    # the database owner.
    database_provision_url: SecretStr | None = Field(
        default=None, validation_alias="MP_DATABASE_PROVISION_URL"
    )
    database_webhook_url: SecretStr | None = Field(
        default=None, validation_alias="MP_DATABASE_WEBHOOK_URL"
    )
    # Redis is only the job transport, never the system of record (ADR-003).
    redis_url: SecretStr | None = None
    # Phase 12 (AI analyst): provider/model/key come from configuration only.
    # v8: llm_base_url routes `openai_compatible` to an OpenAI-compatible
    # gateway. Groq is the shipped real-LLM default (Groq deprecated its Llama
    # models on 2026-08-16; the official replacement is openai/gpt-oss-120b):
    #   MP_LLM_PROVIDER=openai_compatible
    #   MP_LLM_MODEL=openai/gpt-oss-120b
    #   MP_LLM_BASE_URL=https://api.groq.com/openai/v1
    #   MP_LLM_API_KEY=gsk_...
    # v9.5: "auto" is the new default — "key present => LLM". "stub" stays an
    # explicit opt-out (deterministic even when a key is set), and
    # "openai_compatible"/"anthropic_compatible" pin a specific wire protocol.
    # A fresh setup with a pasted key is therefore LLM-powered on the first
    # ask with no manual .env editing — the owner's top v9.4 complaint was
    # "the analyst is still deterministic" precisely because the old default
    # shipped "stub" and setup never wrote the MP_LLM_* block.
    llm_provider: str = "auto"
    llm_model: str = "deterministic-stub"
    llm_api_key: str | None = None
    llm_base_url: str | None = None
    # v10.4: the LLM capability ships OFF. Live probes through 2026-12 showed
    # why: Groq's free-tier cuts (llama models decommissioned 2026-08-16,
    # tighter per-minute/per-day limits) made provider-side failures the norm —
    # reasoning turns died mid-answer and surfaced as "unavailable" walls. The
    # deterministic analyst answers instantly from stored evidence with zero
    # provider dependency, which is the professional default. Deployments with
    # a working, funded provider set MP_ANALYST_LLM_ENABLED=true to re-enable
    # the reasoning capability (the hybrid routing and model fallback chain
    # stay fully intact behind this flag).
    analyst_llm_enabled: bool = False

    # Phase 13 operational polish (§11.4 check 7, §14.2, §19.5 cost controls).
    # The daily agent-run quota is OFF by default (None = unlimited): the limit
    # is available to deployments that need it, never silently imposed. The
    # ask-route rate limiter reuses the sign-in limiter's fixed-window shape.
    analyst_daily_run_quota: int | None = Field(default=None, ge=1, le=100_000)
    analyst_rate_limit_attempts: int = Field(default=30, ge=1, le=1000)
    analyst_rate_limit_window_seconds: int = Field(default=60, ge=10, le=3600)

    @field_validator("analyst_daily_run_quota", mode="before")
    @classmethod
    def _blank_quota_means_unlimited(cls, value: Any) -> Any:
        """An EMPTY env value is "not set", never a parsing error.

        v8.1: setup templates copy `.env.example`, and a line left as
        ``MP_ANALYST_DAILY_RUN_QUOTA=`` crashed Settings at boot (pydantic fed
        the empty string into the int parser). "Empty" must mean unlimited —
        the same way leaving the line out does. Pinned by the template-boot test.
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value

    # The least-privilege application role created by scripts/db/bootstrap_app_role.py.
    # It owns no tables and has NOBYPASSRLS; RLS is the defense in depth (ADR-0022).
    db_app_role: str = "marketpulse_app"
    db_app_password: SecretStr | None = None

    # Neon scales to zero after idle time, so the first connection can be slow.
    probe_timeout_seconds: float = Field(default=10.0, gt=0, le=60)

    # DB connection pool sizing. Neon's pooled endpoint already runs PgBouncer in
    # transaction mode, so the application's own pool stays small. pre_ping defends
    # against stale connections after Neon scale-to-zero.
    # v9.7.2: pool raised 5+5 -> 12+8 (live 01:09 incident: a page load fires
    # ~15 parallel API calls; the old 10-connection ceiling made every request
    # beyond the first ten queue behind them, ending in "QueuePool limit of
    # size 5 overflow 5 reached" 500s and 68-79 s slow-request storms. 12+8
    # covers a full page load with headroom; still <=20 so the bounded
    # validation and Neon's transaction-mode pooling stay respected.
    db_pool_size: int = Field(default=12, ge=1, le=20)
    db_max_overflow: int = Field(default=8, ge=0, le=20)
    # v8.2: bounded DB connect handshake (seconds). With the connection circuit
    # absorbing repeated failures, a short bound keeps the UI responsive when
    # Neon is paused or the network is down; raise it only on very slow links.
    db_connect_timeout: int = Field(default=5, ge=1, le=60)
    # v9.2: Neon scale-to-zero cold starts were observed live as 27-59 s first
    # requests after every idle period. A background keep-alive SELECTs 1 every
    # N seconds so the compute stays awake during a demo/session; 0 disables
    # it entirely. One trivial query per minute keeps the Neon free-tier
    # compute near 0 CU — the trade-off is documented in PHASE15_GUIDE.
    db_keepalive_seconds: int = Field(default=60, ge=0, le=3600)

    # v8.2: external discovery (competitor web search, complaint search, trend
    # search). All shipped providers are FREE and keyless (Google News RSS,
    # GDELT, Reddit public JSON, Hacker News public API, DuckDuckGo via the
    # optional `ddgs` package). The comma-separated providers are queried and
    # merged in bounded parallel calls; swapping sources is a config edit:
    #   MP_DISCOVERY_WEB_PROVIDERS=duckduckgo,google_news
    #   MP_DISCOVERY_COMPLAINTS_PROVIDERS=google_news,reddit,duckduckgo,hackernews
    #   MP_DISCOVERY_TREND_PROVIDERS=gdelt,google_news
    # Results are cached in-process (discovery_cache_seconds) so tab switches
    # and demo clicks never hammer the free APIs.
    discovery_enabled: bool = True
    discovery_web_providers: str = "duckduckgo,google_news,wikipedia"
    # v9.7.2: complaints chain re-ordered — google_news first. The live 01:09
    # session served Customer Voice with Hacker News ALONE (observed: "only
    # using hacker"): Reddit 403s from many residential/VPN networks and ddgs
    # fails opaquely on some links, which collapsed the chain to its LAST
    # resort. HN is a global tech-audience forum — its chatter reads as
    # generic and unprofessional for a business complaints tool. Google News
    # RSS is keyless, stable from any network, and already powers the trends
    # chain; as the FIRST complaints source it guarantees professional
    # press-level coverage, with reddit/ddgs still contributing when they
    # answer and HN remaining the tech-audience last resort.
    discovery_complaints_providers: str = "google_news,reddit,duckduckgo,hackernews"
    discovery_trend_providers: str = "gdelt,google_news"
    # v9.2: ddgs 9.16.1 upstream-DISABLED the google/bing/yandex engines
    # (disabled=True in its engine registry; observed live as "bing, google -
    # backends do not exist or are disabled"), so the old google,bing,yahoo
    # default silently ran on yahoo alone. The default is now only engines
    # that ship ENABLED: yahoo (verified live), then brave, duckduckgo,
    # mojeek, startpage as fallbacks. wikipedia/grokipedia stay out on
    # purpose — encyclopedic results, not marketplace pages.
    discovery_ddgs_engines: str = "yahoo,brave,duckduckgo,mojeek,startpage"
    discovery_region: str = "wt-wt"
    # Scrape the top N web results' actual pages (title, prices, JSON-LD).
    # Discovery scraping uses PublicHttpFetcher; Playwright is disabled until
    # a network-isolated browser egress boundary is deployed.
    discovery_scrape_top: int = Field(default=3, ge=0, le=10)
    discovery_renderer: str = "http"
    discovery_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    # v9.7.6: HARD WALL BUDGET for one discovery run. The owner's 10:xx session
    # showed the frontend aborting at its 10 s deadline while the backend was
    # still waiting on the slowest provider (ddgs engines hanging × retries) —
    # the UI showed "API failure" even though Google News had already answered
    # in ~1-2 s. Now the run returns whatever arrived within this budget,
    # marked with an honest note about which providers were still pending.
    # 8 s keeps a real search well under the frontend's deadlines everywhere.
    discovery_wall_budget_seconds: float = Field(default=8.0, gt=0, le=60)
    discovery_cache_seconds: int = Field(default=600, ge=0, le=86400)
    # v9.5: candidate cap for POST /discovery/requests. The old hard-coded 5
    # made every engine fetch at most 5 rows and the owner saw at most 5
    # candidates — the "limited results" complaint. 12 with parallel engines
    # still completes in seconds; tunable per deployment.
    discovery_candidates_per_request: int = Field(default=12, ge=1, le=50)
    # v9.5: run discovery requests in the background (202 + poll). The old
    # synchronous route held the HTTP request open for the whole search +
    # scrape + verify window (10-80 s observed live), tripping client
    # timeouts and the 5 s slow-request logger.
    discovery_async_requests: bool = True

    # v9.5: page-level AI summaries (POST /insights/summary). The analyst LLM
    # stack summarizes each page's own data; without a key the deterministic
    # writer produces an honest template summary, clearly labeled.
    insights_summary_max_chars: int = Field(default=2000, ge=200, le=8000)
    insights_summary_rate_attempts: int = Field(default=30, ge=1, le=1000)
    insights_summary_rate_window_seconds: int = Field(default=60, ge=10, le=3600)

    # v8.2: evidence retention (§7.8). 0 = keep forever (historical default);
    # a positive value makes the nightly worker prune payload blobs older
    # than that many days. The audit journal itself is never pruned.
    evidence_retention_days: int = Field(default=0, ge=0, le=3650)

    # Phase 1 dev/test ONLY (ADR-0024): a header resolver trusts X-MP-Organization /
    # X-MP-User to set tenant context until Phase 2 ships auth-backed resolution.
    # Fail-closed: enabling this anywhere outside local/test refuses to start.
    enable_dev_tenant_header: bool = False

    # v7: the externally reachable base URL of this API (scheme + host [+ port]).
    # Used to build ABSOLUTE webhook delivery URLs for store admins — WooCommerce
    # and the NexaTech demo store both reject bare paths ('The URL must be
    # http(s)'). When unset the request's own base URL is used, which is correct
    # for direct access and the local Vite proxy; set it when the API sits behind
    # a reverse proxy that rewrites the Host header (staging/production).
    public_base_url: str | None = None

    # Dual-mode session transport (v6). When True, login/register ALSO return the
    # raw session token in the response body, and the resolver accepts
    # ``Authorization: Bearer <token>`` as an alternative to the HttpOnly cookie.
    # Rationale: the cookie remains the primary, CSRF-protected transport; the
    # Bearer fallback keeps the SPA usable in browsers whose cookie jar is broken
    # or wiped by policy/extensions (observed live: a malformed leftover cookie
    # made every authenticated call 401). Default OFF; local setups enable it via
    # MP_EXPOSE_SESSION_TOKEN=true. Staging/production refuse True (fail closed):
    # a body-borne token is readable by JS, weakening the HttpOnly model.
    expose_session_token_in_body: bool = Field(
        default=False,
        validation_alias="MP_EXPOSE_SESSION_TOKEN",
        description="v6 dual-mode: login/register also return the raw session token "
        "(local only; staging/production refuse it). Alias so the env name stays short.",
    )

    # Phase 2 authentication (ADR-0025). Sessions have an absolute lifetime (no
    # sliding renewal); login/register are rate limited per client IP with a fixed
    # window. The limiter is in-process: exact for the single-process Phase 2 shape,
    # per-replica behind multiple instances until Phase 5 moves counters to Redis.
    session_lifetime_hours: int = Field(default=168, ge=1, le=720)
    auth_rate_limit_attempts: int = Field(default=10, ge=1, le=100)
    auth_rate_limit_window_seconds: int = Field(default=300, ge=10, le=3600)

    # v10 (Render production): run `alembic upgrade head` once at boot against
    # the DIRECT (owner-role) URL before serving traffic. Off by default; the
    # Render blueprint turns it on. It never enables itself silently.
    auto_migrate: bool = False
    # v10 (Render FREE tier): no separate Background Worker product exists on
    # the free plan. When true, the SAME thread-mode worker (no broker; the
    # PostgreSQL-driven outbox, claims and leases make it safe for a single
    # instance) runs inside the API process. Requires MP_REDIS_URL to stay
    # unset (validated below) so the broker path can never half-start here.
    worker_inprocess: bool = False
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )

    # Phase 4 CSV import. Raw evidence BYTES live under this root (blueprint 7.8:
    # local filesystem in development; deployment swaps the adapter, not the port).
    # Postgres keeps only evidence_items metadata. The directory is created on
    # first upload; it must never point into a web-served location.
    evidence_dir: str = "data/evidence"
    # S3-compatible evidence storage (final directive §6.5 / blueprint 7.8).
    # When evidence_s3_bucket is set, evidence bytes go to the configured
    # S3-compatible endpoint (AWS S3, MinIO, Cloudflare R2, ...) using SigV4
    # over the same stdlib HTTP discipline as the web fetcher (ADR-027: no new
    # heavy SDK dependency; the port stays the contract). Leave the bucket
    # empty to keep the local filesystem adapter (development; never presented
    # as production multi-instance storage).
    evidence_s3_bucket: str | None = None
    evidence_s3_endpoint_url: str | None = None
    evidence_s3_region: str = Field(default="us-east-1", min_length=1, max_length=32)
    evidence_s3_access_key_id: str | None = None
    evidence_s3_secret_access_key: str | None = None
    evidence_s3_prefix: str = Field(default="evidence", min_length=1, max_length=64)
    evidence_s3_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    # v9.5: documented single-instance opt-out for the production S3 requirement
    # (render.yaml runs exactly one API + one worker on one disk). S3 remains
    # the recommended adapter for multi-instance deployments.
    evidence_local_ok_in_production: bool = Field(default=False)
    # Import limits (blueprint 8.4: file size, row count, file type enforced).
    import_max_upload_mb: int = Field(default=5, ge=1, le=100)
    import_max_rows: int = Field(default=5000, ge=1, le=100_000)

    # Phase 5 durable workflows (blueprint 9.1). Attempts are counted in
    # workflow_runs (PostgreSQL canonical, ADR-0003); the broker only carries one
    # message per attempt. job_time_limit_seconds is Dramatiq's per-message
    # time_limit (blueprint 9.1: maximum execution time). lease_seconds is the
    # worker heartbeat window: a run whose lease expires is recoverable by the
    # next delivery (worker crash mid-job). Backoff is exponential with jitter:
    # job_backoff_base_seconds * 2^(attempt-1) + jitter, capped at one hour.
    job_max_attempts: int = Field(default=4, ge=1, le=12)
    job_time_limit_seconds: int = Field(default=300, ge=1, le=3600)
    job_lease_seconds: float = Field(default=120, ge=10, le=3600)
    job_backoff_base_seconds: float = Field(default=2.0, gt=0, le=60)
    # Outbox dispatcher cadence and batch size (ADR-0004). The dispatcher also
    # sweeps runs stuck in `queued` whose message was lost (crash between the DB
    # commit and the broker send); duplicates are harmless, the claim guard
    # deduplicates.
    outbox_poll_milliseconds: int = Field(default=1000, ge=100, le=60_000)
    outbox_batch_size: int = Field(default=50, ge=1, le=500)

    # Phase 6 website collection budgets (blueprint 8.5; ADR-016). Every value
    # is bounded: a collection can never grow past these caps no matter what a
    # site does. The user agent identifies the bot and declares robots respect.
    web_max_pages: int = Field(default=25, ge=1, le=200)
    web_inspect_max_pages: int = Field(default=3, ge=1, le=10)
    web_max_page_bytes: int = Field(default=1_048_576, ge=1024, le=16_777_216)
    web_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    web_per_domain_interval_seconds: float = Field(default=2.0, ge=0, le=600)
    web_max_redirects: int = Field(default=3, ge=0, le=10)
    web_user_agent: str = Field(
        default="MarketPulseAI/0.6 (+collection-monitoring; respects robots.txt)",
        max_length=200,
    )

    # Phase 14 authorized-API connections (FR-014 + §15.6). The Fernet key
    # encrypts connector credentials at rest; credential operations refuse
    # honestly when it is unset (ADR-012: never store plaintext as a fallback).
    # Generate: python -c "from cryptography.fernet import Fernet;
    # print(Fernet.generate_key().decode())"
    credentials_key: SecretStr | None = None
    # §15.6 replay window: a webhook carrying an X-WC-Webhook-Timestamp header
    # outside this window is rejected as a replay. Real WooCommerce sends no
    # timestamp header; those deliveries are protected by the signature +
    # provider-event dedupe pair (documented honestly).
    webhook_replay_window_seconds: int = Field(default=300, ge=0, le=86_400)

    @property
    def max_upload_bytes(self) -> int:
        return self.import_max_upload_mb * 1024 * 1024

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalise_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("db_app_role", mode="after")
    @classmethod
    def _check_app_role_name(cls, value: str) -> str:
        # A role name is interpolated into DDL/GRANTs; it must be a safe identifier.
        if not _ROLE_NAME.match(value):
            raise ValueError(
                "db_app_role must be a lowercase identifier (a-z0-9_, start with a letter)"
            )
        return value

    @field_validator(
        "database_url",
        "database_direct_url",
        "database_provision_url",
        "database_webhook_url",
        "redis_url",
        "credentials_key",
        mode="before",
    )
    @classmethod
    def _blank_means_unset(cls, value: object) -> object:
        # `MP_DATABASE_URL=` in a .env file should mean "not configured", not "invalid".
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator(
        "database_url", "database_direct_url", "database_provision_url", "database_webhook_url"
    )
    @classmethod
    def _check_database_scheme(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value().startswith(_POSTGRES_PREFIXES):
            raise ValueError("database_url must be a PostgreSQL URL (postgresql://...)")
        return value

    @field_validator("redis_url")
    @classmethod
    def _check_redis_scheme(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value().startswith(_REDIS_PREFIXES):
            raise ValueError("redis_url must be a Redis URL (redis:// or rediss://)")
        return value

    @model_validator(mode="after")
    def _non_local_guardrails(self) -> Self:
        # v9.5: collect EVERY violation, report them together. The old
        # first-raise validator made a misconfigured production deploy a
        # whack-a-mole loop: fix one error, restart, meet the next one. The
        # operator sees the full repair list in one boot (pinned by
        # test_config's aggregate test).
        violations: list[str] = []
        # Environment-AGNOSTIC (applies in every environment, tests included):
        # the in-process worker and the broker are mutually exclusive designs.
        if self.worker_inprocess and self.redis_url:
            violations.append(
                "worker_inprocess=true requires MP_REDIS_URL to stay unset: "
                "the broker path needs its own worker process to be reliable; "
                "embedding it behind the API would create a half-started broker."
            )
        if self.environment in ("staging", "production"):
            if self.database_url is None:
                violations.append(f"database_url is required in {self.environment}")
            elif not any(mode in self.database_url.get_secret_value() for mode in _TLS_SSLMODES):
                violations.append("database_url must enforce TLS (sslmode=require or stricter)")
            if self.database_provision_url is None or self.database_webhook_url is None:
                violations.append(
                    "staging/production require separate MP_DATABASE_PROVISION_URL and "
                    "MP_DATABASE_WEBHOOK_URL credentials; the owner URL is migration-only"
                )
            else:
                for name, value in (
                    ("database_provision_url", self.database_provision_url),
                    ("database_webhook_url", self.database_webhook_url),
                ):
                    if not any(mode in value.get_secret_value() for mode in _TLS_SSLMODES):
                        violations.append(f"{name} must enforce TLS (sslmode=require or stricter)")

            def _configured_role(value: SecretStr | None) -> str | None:
                if value is None:
                    return None
                parsed = urlsplit(value.get_secret_value())
                username = parsed.username
                # Supabase Supavisor requires role.project-ref as the login
                # username. Compare the actual PostgreSQL role portion while
                # retaining strict role checks for all other providers.
                if (
                    username
                    and parsed.hostname
                    and parsed.hostname.endswith(".pooler.supabase.com")
                ):
                    return username.split(".", 1)[0]
                return username

            app_user = _configured_role(self.database_url)
            provision_user = _configured_role(self.database_provision_url)
            webhook_user = _configured_role(self.database_webhook_url)
            if (
                app_user != self.db_app_role
                or provision_user != "marketpulse_provisioner"
                or webhook_user != "marketpulse_webhook"
            ):
                violations.append(
                    "database URLs must use marketpulse_app, marketpulse_provisioner, "
                    "and marketpulse_webhook respectively"
                )
            if "*" in self.cors_origins:
                violations.append(f"wildcard CORS origins are not allowed in {self.environment}")
            # The dev header resolver trusts the client. It must never run where real
            # tenants exist (ADR-0024). Phase 2 replaces it with auth-backed resolution.
            if self.enable_dev_tenant_header:
                violations.append(
                    f"enable_dev_tenant_header is forbidden in {self.environment}; "
                    "tenant context must come from authentication (Phase 2)."
                )
            # A body-borne session token is readable by any script on the page; the
            # HttpOnly cookie exists precisely to avoid that. Only local (where the
            # browser jar may be unusable) may enable the Bearer fallback.
            if self.expose_session_token_in_body:
                violations.append(
                    f"expose_session_token_in_body is forbidden in {self.environment}; "
                    "sessions must travel only via the HttpOnly cookie outside local."
                )
        if self.environment == "production" and not self.worker_inprocess:
            # Render Free runs the PostgreSQL-backed thread worker inside the API.
            # Redis is required only for the separate broker/worker architecture.
            if self.redis_url is None:
                violations.append(
                    "redis_url is required in production when MP_WORKER_INPROCESS=false"
                )
            elif not self.redis_url.get_secret_value().startswith("rediss://"):
                violations.append("redis_url must use TLS (rediss://) in production")
            # Local-filesystem evidence storage is single-host by nature; a
            # multi-instance production deployment must configure the S3 adapter
            # (blueprint 7.8 / final directive §6.5). Fail closed rather than
            # silently writing evidence bytes to an ephemeral local disk —
            # UNLESS the deployment explicitly opts into single-instance local
            # storage (render.yaml runs one API instance + one worker; the
            # worker writes evidence, the API reads it from the same disk via
            # the mounted path, so a single-instance deployment is coherent).
            if not self.evidence_s3_bucket and not self.evidence_local_ok_in_production:
                violations.append(
                    "evidence_s3_bucket is required in production: local filesystem "
                    "evidence storage is not multi-instance safe. Set "
                    "MP_EVIDENCE_LOCAL_OK_IN_PRODUCTION=true ONLY for a documented "
                    "single-instance deployment (see docs/DEPLOY_RENDER.md)."
                )
        if self.evidence_s3_bucket:
            # A half-configured S3 adapter would 500 on first evidence write.
            if not self.evidence_s3_access_key_id or not self.evidence_s3_secret_access_key:
                violations.append(
                    "evidence_s3_access_key_id and evidence_s3_secret_access_key are "
                    "required when evidence_s3_bucket is set"
                )
            if self.evidence_s3_endpoint_url is not None:
                endpoint = self.evidence_s3_endpoint_url
                if not endpoint.startswith(("https://", "http://localhost:")):
                    violations.append(
                        "evidence_s3_endpoint_url must use https:// (http:// is only "
                        "tolerated for localhost test servers)"
                    )
        if violations:
            raise ValueError("; ".join(violations))
        return self

    @property
    def database_dsn(self) -> str | None:
        """libpq-style URL for psycopg (drops SQLAlchemy's `+psycopg` driver suffix)."""
        return self._strip_driver(self.database_url)

    @property
    def database_direct_dsn(self) -> str | None:
        """Direct (non-pooled) libpq URL for migrations and role bootstrap only."""
        return self._strip_driver(self.database_direct_url)

    @property
    def database_provision_dsn(self) -> str | None:
        return self._strip_driver(self.database_provision_url)

    @property
    def database_webhook_dsn(self) -> str | None:
        return self._strip_driver(self.database_webhook_url)

    @staticmethod
    def _strip_driver(value: SecretStr | None) -> str | None:
        if value is None:
            return None
        return value.get_secret_value().replace("postgresql+psycopg://", "postgresql://", 1)

    @property
    def redis_dsn(self) -> str | None:
        return None if self.redis_url is None else self.redis_url.get_secret_value()


@lru_cache
def get_settings() -> Settings:
    """Build settings once per process. Tests pass explicit Settings instead of using this."""
    return Settings()
