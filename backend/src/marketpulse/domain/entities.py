"""Domain entities for the tenant foundation (blueprint 7.4).

Pure frozen dataclasses with no framework imports. The persistence layer
(``infrastructure/db``) maps these to and from SQLAlchemy ORM rows; use cases and
tests operate only on these types, so the business logic is testable in
milliseconds without a database and without importing SQLAlchemy.

Notable choice: the ``User`` entity deliberately has NO ``password_hash`` field.
A domain object never carries a credential. Hashing is an infrastructure concern
(``core.security``) and the hash never crosses the persistence boundary into a
use case. Phase 2's login flow will read the hash through a dedicated credential
check, not through a domain ``User``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from marketpulse.domain.tenancy import MembershipStatus, Role, UserStatus


@dataclass(frozen=True, slots=True)
class Organization:
    """A tenant root. All tenant-scoped rows carry this id as ``organization_id``."""

    id: uuid.UUID
    slug: str
    display_name: str
    default_market: str | None
    timezone: str
    base_currency: str
    is_demo: bool
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class Workspace:
    """A workspace within an organization (blueprint 7.4: demo/read-only flags)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    is_read_only: bool
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class User:
    """An identity. Global, not tenant-scoped: one user may belong to many orgs."""

    id: uuid.UUID
    email: str
    status: UserStatus
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class Membership:
    """The user-to-organization link carrying a role and lifecycle state."""

    id: uuid.UUID
    organization_id: uuid.UUID
    user_id: uuid.UUID
    role: Role
    status: MembershipStatus
    created_at: datetime


@dataclass(frozen=True, slots=True)
class MemberSummary:
    """A membership row joined with the member's email (the org member list view).

    This is a READ VIEW, deliberately small: it exposes exactly what a member list
    needs (who, what role, since when) and nothing else. It exists so the RLS-secured
    ``memberships -> users`` join can be returned without ever materializing a global
    user list (Phase 1 invariant: ``users`` is never enumerated cross-tenant; only
    members of YOUR org are visible, and only through your own tenant's membership
    rows).
    """

    membership_id: uuid.UUID
    user_id: uuid.UUID
    email: str
    role: Role
    status: MembershipStatus
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AuthSession:
    """A server-side login session (blueprint 15.1).

    The browser holds an opaque random token in an HttpOnly cookie; only the token's
    SHA-256 digest is stored here, so a database leak cannot be replayed as a login.
    ``csrf_token_hash`` binds the CSRF token the SPA echoes in ``X-CSRF-Token`` to
    this exact session. ``organization_id`` is the user's ACTIVE organization (the
    workspace selector); it is nullable because a user may temporarily have no
    membership, and the FK cascades so deleting an organization ends its sessions.
    A session belongs to a user, not to a tenant: like ``users``, it is global and
    carries no row-level security.
    """

    id: uuid.UUID
    user_id: uuid.UUID
    token_hash: str
    csrf_token_hash: str
    organization_id: uuid.UUID | None
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime

    def is_expired(self, now: datetime) -> bool:
        return now >= self.expires_at


@dataclass(frozen=True, slots=True)
class AuditEvent:
    """An immutable record of a security-relevant action (blueprint 7.4, 16.3).

    ``metadata`` holds only safe, non-secret values (slugs, role names, counts).
    Credentials, full payloads, and PII never go here. ``request_id`` ties the
    event to the structured log line and trace for incident investigation.
    """

    id: uuid.UUID
    organization_id: uuid.UUID
    actor_user_id: uuid.UUID | None
    action: str
    entity_type: str
    entity_id: uuid.UUID
    occurred_at: datetime
    request_id: str
    metadata: dict[str, Any]


# --- Phase 3: category/product catalogue (blueprint 4.1, 7.4, ADR-006) ---


@dataclass(frozen=True, slots=True)
class CategoryDefinition:
    """A per-tenant category: stable slug + versioned attribute schema (ADR-006).

    The schema is plain JSON (a closed, validated subset) plus labels/units, so a
    new ordinary category is added through CONFIGURATION, never through code
    changes to the universal product model or the agent. ``schema_version`` must be
    bumped on every schema change; products remember the version they validated
    against. ``comparison_profile`` is stored but only interpreted by later phases
    (matching, Phase 8).
    """

    id: uuid.UUID
    organization_id: uuid.UUID
    slug: str
    display_name: str
    schema_version: int
    attributes_schema: dict[str, Any]
    comparison_profile: dict[str, Any]
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class Source:
    """A data source the tenant owns or monitors (minimal Phase 3 shape).

    Phase 3 needs only enough identity for listings/observations to carry
    provenance (FR-020, 7.3). Credentials, capabilities, schedules and health are
    later phases (4/5/6) and are deliberately absent here.
    """

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    source_type: str  # "manual" | "csv" | "web" | "api" (closed set, validated in service)
    is_customer_owned: bool
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class Product:
    """The category-neutral canonical product (FR-020).

    Core identity fields exist for almost any retail product; category-specific
    attributes live ONLY in the JSONB ``attributes`` object, validated against the
    category schema version recorded alongside. ``identity_key`` is the
    deterministic normalized identity (``domain.normalization``); ``current_*``
    columns are the REPLACEABLE projection of the latest accepted observation while
    ``product_observations`` keeps the append-only history (FR-025, ADR-005).
    """

    id: uuid.UUID
    organization_id: uuid.UUID
    category_id: uuid.UUID
    display_name: str
    brand: str
    manufacturer: str | None
    canonical_model: str | None
    sku: str | None
    gtin: str | None
    canonical_url: str | None
    attributes: dict[str, Any]
    attributes_schema_version: int
    identity_key: str
    lifecycle_status: str  # "active" | "retired"
    current_price: str | None  # Decimal-as-string: no binary floats for money (7.7)
    current_currency: str | None
    current_availability: str | None
    last_observed_at: datetime | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ProductVariant:
    """A sellable variation of a product (FR-023): size, color, configuration."""

    id: uuid.UUID
    organization_id: uuid.UUID
    product_id: uuid.UUID
    name: str
    sku: str | None
    attributes: dict[str, Any]
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ProductListing:
    """A source-specific representation of a product (blueprint 4: listing != product).

    One product may be listed by many sources; the listing keeps the URL/title and
    the observed lifecycle of THAT representation. ``external_id`` is the source's
    own identifier, unique per source, so re-imports stay idempotent (FR-046).
    """

    id: uuid.UUID
    organization_id: uuid.UUID
    product_id: uuid.UUID
    source_id: uuid.UUID
    external_id: str
    title: str
    listing_url: str | None
    listing_status: str  # "active" | "removed" | "unknown"
    first_seen_at: datetime
    last_seen_at: datetime
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ProductObservation:
    """One append-only normalized fact about a product (ADR-005, FR-042/044).

    Rows are NEVER updated or deleted by the application: a new reading is a new
    row, and the product's current projection points at the latest accepted one.
    Provenance is mandatory-ish: ``source_id`` and ``capture_method`` are always
    set; URL/hash are stored when the source provides them. ``price`` is a Decimal
    rendered as a string to stay exact.
    """

    id: uuid.UUID
    organization_id: uuid.UUID
    product_id: uuid.UUID
    listing_id: uuid.UUID | None
    source_id: uuid.UUID
    capture_method: str  # "manual" | "csv" | "web" | "api"
    observed_at: datetime
    collected_at: datetime
    price: str | None
    currency: str | None
    availability: str | None  # "in_stock" | "out_of_stock" | "preorder" | "unknown"
    attributes_snapshot: dict[str, Any]
    source_url: str | None
    content_hash: str | None
    quality_status: str  # "accepted" | "rejected" | "flagged"


# --- Phase 4: CSV import vertical slice (blueprint 8.4, 7.4 collection runs) ---


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    """Metadata for one stored raw artifact (blueprint 7.8).

    The BYTES live outside the database via the ``EvidenceStorage`` port (local
    filesystem in development, object storage in deployment); Postgres keeps only
    metadata: checksum, size, tenant ownership, capture time, storage key. Raw
    evidence rows are INSERT-only — provenance is never rewritten.
    """

    id: uuid.UUID
    organization_id: uuid.UUID
    source_id: uuid.UUID
    kind: str  # "csv_upload" (closed set, validated in the service)
    original_filename: str
    content_type: str | None
    size_bytes: int
    checksum_sha256: str
    storage_key: str
    created_by: uuid.UUID | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class CollectionRun:
    """One bounded import/collection attempt (blueprint 7.4 ``collection_runs``).

    Phase 4 uses it for CSV imports; Phase 6 reuses it for website collection,
    which is why the fields are connector-neutral (attempt, error classification).
    Counts are the batch-level report; per-row outcomes live in
    ``collection_run_items``. ``mapping_fingerprint`` is the idempotency key
    (file checksum + mapping + source + category): the same fingerprint must not
    create duplicate observations (8.4) unless an explicit re-import is requested.
    """

    id: uuid.UUID
    organization_id: uuid.UUID
    source_id: uuid.UUID
    run_type: str  # "csv_import" (later: "web_collection", ...)
    status: str  # "running" | "completed" | "failed"
    attempt: int
    records_seen: int
    records_accepted: int
    records_rejected: int
    error_classification: str | None  # None | "row_validation" | "import_error"
    evidence_id: uuid.UUID | None
    mapping_fingerprint: str | None
    started_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class CollectionRunItem:
    """Per-row outcome of a run (blueprint 7.4 ``collection_run_items``).

    Rejected rows are first-class records — row index, machine-readable error
    code and a human reason — so "rejected rows are inspectable" is a query on
    this table, not a log line. Accepted rows point at the product they produced
    or updated. Items are INSERT-only.
    """

    id: uuid.UUID
    organization_id: uuid.UUID
    run_id: uuid.UUID
    row_index: int
    status: str  # "accepted" | "rejected"
    error_code: str | None
    error_reason: str | None
    external_id: str | None
    product_id: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class WorkflowRun:
    """One durable unit of background work (blueprint 9.1 ``workflow_runs``).

    PostgreSQL is canonical (ADR-0003): the broker message carries only the run
    id and tenant id, and every delivery re-reads THIS row. ``attempts`` counts
    broker deliveries consumed; ``idempotency_key`` (unique per org when set)
    makes a repeated enqueue return the existing run instead of duplicating work.
    ``lease_until``/``lease_owner`` are the worker heartbeat: a run whose lease
    expired is reclaimable by the next delivery (worker crash recovery).
    """

    id: uuid.UUID
    organization_id: uuid.UUID
    run_kind: str  # RunKind value ("system.ping", ... Phase 6 adds collection kinds)
    status: str  # WorkflowRunStatus value
    attempts: int
    max_attempts: int
    payload: dict[str, Any]
    result: dict[str, Any] | None
    idempotency_key: str | None
    error_code: str | None  # blueprint 18.1 codes, e.g. WORKFLOW_RETRY_EXHAUSTED
    error_message: str | None
    lease_owner: str | None
    lease_until: datetime | None
    queued_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class WorkflowStep:
    """One named stage of a workflow run (blueprint 9.1 ``workflow_steps``).

    Steps give failure inspection its granularity: the run shows WHERE it died
    (fetch/extraction/normalization/... in later phases) without log diving. The
    worker re-loads the run status BEFORE each step, so a cancellation between
    steps takes effect immediately (blueprint 9.1).
    """

    id: uuid.UUID
    organization_id: uuid.UUID
    run_id: uuid.UUID
    step_index: int  # 0-based, unique per run (uq_workflow_step_index)
    step_name: str
    status: str  # WorkflowStepStatus value
    attempts: int
    started_at: datetime | None
    finished_at: datetime | None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class OutboxEvent:
    """One pending publication (ADR-0004 transactional outbox).

    Written in the SAME transaction as the business change (a queued workflow
    run), so the job can never be "created but not published" or vice versa. The
    dispatcher claims pending rows, publishes them to the broker and marks them
    ``dispatched``; a publish failure leaves the row pending with backoff —
    recovery is a query, not a crash.
    """

    id: uuid.UUID
    organization_id: uuid.UUID
    event_type: str  # "workflow.enqueue" — routes the message to its actor
    payload: dict[str, Any]
    status: str  # OutboxStatus value
    dispatch_attempts: int
    available_at: datetime | None  # next dispatch attempt (backoff after failure)
    dispatched_at: datetime | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime
