"""Test doubles.

Phase 0 doubles for the ``HealthProbe`` port are kept. Phase 1 adds in-memory doubles
for the repository and audit ports, plus a fake clock and tenant resolver, so use
cases and the API layer are testable in milliseconds with no database. The fakes
record their calls so tests can assert behaviour, not just state.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from marketpulse.application.ports.audit import AuditEventWriter
from marketpulse.application.ports.evidence import StoredEvidence
from marketpulse.application.ports.health import ProbeResult
from marketpulse.application.ports.tenancy import TenantContextResolver
from marketpulse.core.clock import Clock
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.entities import (
    AuditEvent,
    CategoryDefinition,
    CollectionRun,
    CollectionRunItem,
    EvidenceItem,
    Membership,
    Organization,
    Product,
    ProductListing,
    ProductObservation,
    ProductVariant,
    Source,
    User,
    Workspace,
)
from marketpulse.domain.reports import (
    CompetitorInputs,
    OpportunityInputs,
    PriceInputs,
    ReportSnapshot,
    SnapshotInputs,
)
from marketpulse.domain.tenancy import MembershipStatus, Role, UserStatus


# --- Phase 0: HealthProbe doubles ---
class FakeProbe:
    """Returns a fixed result."""

    def __init__(self, name: str, result: ProbeResult, *, required: bool = True) -> None:
        self.name = name
        self.required = required
        self._result = result

    async def check(self) -> ProbeResult:
        return self._result


class RaisingProbe:
    """A buggy probe: raises instead of returning a result."""

    def __init__(self, name: str = "buggy", *, required: bool = True) -> None:
        self.name = name
        self.required = required

    async def check(self) -> ProbeResult:
        raise RuntimeError("secret-internal-detail")


class SlowProbe:
    """Never finishes within a sensible time."""

    def __init__(self, name: str = "slow", *, required: bool = True) -> None:
        self.name = name
        self.required = required

    async def check(self) -> ProbeResult:
        await asyncio.sleep(30)
        return ProbeResult("ok")


AnyProbe = FakeProbe | RaisingProbe | SlowProbe


# --- Phase 1 doubles ---
class FakeClock(Clock):
    def __init__(self, fixed_now: datetime) -> None:
        self._fixed = fixed_now

    def utcnow(self) -> datetime:
        return self._fixed


class FakeTenantContextResolver(TenantContextResolver):
    """Always returns the context it was built with (or None to simulate no auth)."""

    def __init__(self, ctx: TenantContext | None) -> None:
        self._ctx = ctx
        self.calls: list[Mapping[str, str]] = []

    def resolve(self, headers: Mapping[str, str]) -> TenantContext | None:
        self.calls.append(headers)
        return self._ctx


class RecordingAuditWriter(AuditEventWriter):
    """Records every write call; never persists."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def write(
        self,
        *,
        ctx: TenantContext,
        action: AuditAction,
        entity_type: str,
        entity_id: uuid.UUID,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.events.append(
            {
                "ctx": ctx,
                "action": action,
                "entity_type": entity_type,
                "entity_id": entity_id,
                "metadata": metadata or {},
            }
        )


class FakeOrganizationRepository:
    def __init__(self) -> None:
        self._by_id: dict[uuid.UUID, Organization] = {}
        self._by_slug: dict[str, Organization] = {}

    def add(self, org: Organization) -> None:
        self._by_id[org.id] = org
        self._by_slug[org.slug] = org

    def get(self, org_id: uuid.UUID) -> Organization | None:
        return self._by_id.get(org_id)

    def get_by_slug(self, slug: str) -> Organization | None:
        return self._by_slug.get(slug)


class FakeWorkspaceRepository:
    def __init__(self) -> None:
        self._rows: list[Workspace] = []

    def add(self, workspace: Workspace) -> None:
        self._rows.append(workspace)

    def get(self, workspace_id: uuid.UUID, org_id: uuid.UUID) -> Workspace | None:
        for w in self._rows:
            if w.id == workspace_id and w.organization_id == org_id:
                return w
        return None

    def list_for_organization(self, org_id: uuid.UUID) -> list[Workspace]:
        return [w for w in self._rows if w.organization_id == org_id]


class FakeUserRepository:
    def __init__(self) -> None:
        self._by_id: dict[uuid.UUID, User] = {}
        self._by_email: dict[str, User] = {}
        self.hashes: dict[uuid.UUID, str] = {}

    def add(self, user: User, password_hash: str) -> None:
        self._by_id[user.id] = user
        self._by_email[user.email] = user
        self.hashes[user.id] = password_hash

    def get(self, user_id: uuid.UUID) -> User | None:
        return self._by_id.get(user_id)

    def get_by_email(self, email: str) -> User | None:
        return self._by_email.get(email.lower())


class FakeMembershipRepository:
    def __init__(self) -> None:
        self._rows: list[Membership] = []

    def add(self, membership: Membership) -> None:
        self._rows.append(membership)

    def list_for_organization(self, org_id: uuid.UUID) -> list[Membership]:
        return [m for m in self._rows if m.organization_id == org_id]


class FakeAuditEventRepository:
    def __init__(self, rows: list[AuditEvent] | None = None) -> None:
        self._rows = list(rows or [])
        self.listed: list[tuple[uuid.UUID, int]] = []

    def list_for_organization(
        self,
        org_id: uuid.UUID,
        *,
        limit: int = 100,
        offset: int = 0,
        action_prefix: str | None = None,
    ) -> list[AuditEvent]:
        self.listed.append((org_id, limit))
        rows = [e for e in self._rows if e.organization_id == org_id]
        if action_prefix:
            rows = [e for e in rows if e.action.startswith(action_prefix)]
        return rows[offset : offset + limit]


def make_user(
    *,
    id: uuid.UUID | None = None,
    email: str = "owner@example.com",
    status: UserStatus = UserStatus.ACTIVE,
    created_at: datetime | None = None,
) -> User:
    return User(
        id=id or uuid.uuid4(),
        email=email,
        status=status,
        created_at=created_at or datetime(2026, 1, 1, 0, 0, 0),
        updated_at=created_at or datetime(2026, 1, 1, 0, 0, 0),
    )


def make_organization(
    *,
    id: uuid.UUID | None = None,
    slug: str = "acme",
    display_name: str = "Acme",
    is_demo: bool = False,
    created_at: datetime | None = None,
) -> Organization:
    return Organization(
        id=id or uuid.uuid4(),
        slug=slug,
        display_name=display_name,
        default_market="US",
        timezone="UTC",
        base_currency="USD",
        is_demo=is_demo,
        created_at=created_at or datetime(2026, 1, 1, 0, 0, 0),
        updated_at=created_at or datetime(2026, 1, 1, 0, 0, 0),
    )


def make_membership(
    *,
    organization_id: uuid.UUID,
    user_id: uuid.UUID,
    role: Role = Role.OWNER,
    status: MembershipStatus = MembershipStatus.ACTIVE,
) -> Membership:
    return Membership(
        id=uuid.uuid4(),
        organization_id=organization_id,
        user_id=user_id,
        role=role,
        status=status,
        created_at=datetime(2026, 1, 1, 0, 0, 0),
    )


# --- Phase 2 doubles ---
from marketpulse.application.ports.auth import (  # noqa: E402
    CredentialReader,
    MembershipReader,
    PasswordHasher,
    SessionStore,
    TenantScopeSetter,
    TokenGenerator,
    UserAccountReader,
)
from marketpulse.domain.entities import AuthSession, MemberSummary  # noqa: E402


class FakePasswordHasher(PasswordHasher):
    """Deterministic, instant hashing for tests: prefix + reversal."""

    def __init__(self) -> None:
        self.rehash_needed: set[str] = set()

    def hash(self, plaintext: str) -> str:
        return f"fakehash::{plaintext[::-1]}"

    def verify(self, hashed: str, plaintext: str) -> bool:
        return hashed == f"fakehash::{plaintext[::-1]}"

    def needs_rehash(self, hashed: str) -> bool:
        return hashed in self.rehash_needed


class SequentialTokenGenerator(TokenGenerator):
    """Predictable tokens: session-1, csrf-1, session-2, csrf-2, ..."""

    def __init__(self) -> None:
        self._counter = 0

    def new_token(self) -> str:
        self._counter += 1
        return f"token-{self._counter}"


class FakeSessionStore(SessionStore):
    """In-memory auth_sessions keyed by token hash."""

    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, AuthSession] = {}

    def create(self, session: AuthSession) -> None:
        self._rows[session.id] = session

    def find_active_by_token_hash(self, token_hash: str, now: datetime) -> AuthSession | None:
        for row in self._rows.values():
            if row.token_hash == token_hash and not row.is_expired(now):
                return row
        return None

    def delete(self, session_id: uuid.UUID) -> None:
        self._rows.pop(session_id, None)

    def set_organization(self, session_id: uuid.UUID, org_id: uuid.UUID) -> None:
        row = self._rows[session_id]
        self._rows[session_id] = AuthSession(
            id=row.id,
            user_id=row.user_id,
            token_hash=row.token_hash,
            csrf_token_hash=row.csrf_token_hash,
            organization_id=org_id,
            created_at=row.created_at,
            last_seen_at=row.last_seen_at,
            expires_at=row.expires_at,
        )

    def touch(self, session_id: uuid.UUID, now: datetime) -> None:
        row = self._rows[session_id]
        self._rows[session_id] = AuthSession(
            id=row.id,
            user_id=row.user_id,
            token_hash=row.token_hash,
            csrf_token_hash=row.csrf_token_hash,
            organization_id=row.organization_id,
            created_at=row.created_at,
            last_seen_at=now,
            expires_at=row.expires_at,
        )

    def delete_expired_for_user(self, user_id: uuid.UUID, now: datetime) -> None:
        expired = [
            sid for sid, row in self._rows.items() if row.user_id == user_id and row.is_expired(now)
        ]
        for sid in expired:
            del self._rows[sid]

    def all_rows(self) -> list[AuthSession]:
        return list(self._rows.values())


class FakeCredentialReader(CredentialReader):
    def __init__(self) -> None:
        self._rows: dict[str, tuple[User, str]] = {}

    def add(self, user: User, password_hash: str) -> None:
        self._rows[user.email] = (user, password_hash)

    def get_credentials_by_email(self, email: str) -> tuple[User, str] | None:
        return self._rows.get(email.lower().strip())


class FakeUserAccountReader(UserAccountReader):
    def __init__(self) -> None:
        self._users: dict[uuid.UUID, User] = {}

    def add(self, user: User) -> None:
        self._users[user.id] = user

    def get_active_user(self, user_id: uuid.UUID) -> User | None:
        user = self._users.get(user_id)
        if user is None or user.status != UserStatus.ACTIVE:
            return None
        return user


class FakeTenantScope(TenantScopeSetter):
    def __init__(self) -> None:
        self.tenants: list[uuid.UUID] = []

    def set_tenant(self, organization_id: uuid.UUID) -> None:
        self.tenants.append(organization_id)


class FakeMembershipReader(MembershipReader):
    """Returns a fixed list for any user (or per-user lists keyed by user id)."""

    def __init__(self, rows: list[Membership] | None = None) -> None:
        self._rows = rows or []

    def list_for_user(self, user_id: uuid.UUID) -> list[Membership]:
        return [m for m in self._rows if m.user_id == user_id]


def make_auth_session(
    *,
    id: uuid.UUID | None = None,
    user_id: uuid.UUID,
    token_hash: str,
    csrf_token_hash: str,
    organization_id: uuid.UUID | None,
    created_at: datetime,
    expires_at: datetime,
) -> AuthSession:
    return AuthSession(
        id=id or uuid.uuid4(),
        user_id=user_id,
        token_hash=token_hash,
        csrf_token_hash=csrf_token_hash,
        organization_id=organization_id,
        created_at=created_at,
        last_seen_at=created_at,
        expires_at=expires_at,
    )


class FakeOrganizationRepositoryWithList(FakeOrganizationRepository):
    """Adds the Phase 2 ``list_by_ids`` read to the in-memory org repo."""

    def list_by_ids(self, org_ids: list[uuid.UUID]) -> list[Organization]:
        wanted = set(org_ids)
        found = [org for org in self._by_id.values() if org.id in wanted]
        # Preserve the caller's order, like the SQL adapter.
        by_id = {org.id: org for org in found}
        return [by_id[org_id] for org_id in org_ids if org_id in by_id]


class FakeMembershipRepositoryWithUsers(FakeMembershipRepository):
    """Adds the Phase 2 reads: per-user listing and the member list with emails."""

    def __init__(self) -> None:
        super().__init__()
        self.emails: dict[uuid.UUID, str] = {}

    def set_email(self, user_id: uuid.UUID, email: str) -> None:
        self.emails[user_id] = email

    def list_for_user(self, user_id: uuid.UUID) -> list[Membership]:
        rows = [m for m in self._rows if m.user_id == user_id]
        return sorted(rows, key=lambda m: m.created_at)

    def list_members_with_users(self, org_id: uuid.UUID) -> list[MemberSummary]:
        return [
            MemberSummary(
                membership_id=m.id,
                user_id=m.user_id,
                email=self.emails.get(m.user_id, "-"),
                role=m.role,
                status=m.status,
                created_at=m.created_at,
            )
            for m in self._rows
            if m.organization_id == org_id
        ]


# --- Phase 3: catalogue doubles ---
def make_category(
    *,
    slug: str = "laptops",
    organization_id: uuid.UUID | None = None,
    schema_version: int = 1,
    properties: dict | None = None,
    required: list[str] | None = None,
) -> CategoryDefinition:
    """A valid category definition with a small default schema."""
    return CategoryDefinition(  # noqa: F821
        id=uuid.uuid4(),
        organization_id=organization_id or uuid.uuid4(),
        slug=slug,
        display_name=slug.replace("-", " ").title(),
        schema_version=schema_version,
        attributes_schema={
            "required": required or [],
            "properties": properties
            or {
                "ram_gb": {"type": "integer", "minimum": 1, "label": "RAM"},
                "storage_gb": {"type": "integer", "minimum": 1, "label": "Storage"},
                "screen_inches": {"type": "number", "minimum": 5, "maximum": 100},
            },
        },
        comparison_profile={"weights": {"ram_gb": 0.5}},
        created_at=datetime.now(),
        updated_at=datetime.now(),
    )


def make_source(
    *,
    name: str = "Fixture CSV",
    organization_id: uuid.UUID | None = None,
    source_type: str = "csv",
) -> Source:  # noqa: F821
    return Source(  # noqa: F821
        id=uuid.uuid4(),
        organization_id=organization_id or uuid.uuid4(),
        name=name,
        source_type=source_type,
        is_customer_owned=True,
        created_at=datetime.now(),
        updated_at=datetime.now(),
    )


class FakeCategoryRepository:
    """In-memory category definitions. ``add`` doubles as the update path."""

    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, CategoryDefinition] = {}  # noqa: F821

    def add(self, category: CategoryDefinition) -> None:  # noqa: F821
        self._rows[category.id] = category

    def get(self, category_id: uuid.UUID, org_id: uuid.UUID) -> CategoryDefinition | None:  # noqa: F821
        row = self._rows.get(category_id)
        return row if row is not None and row.organization_id == org_id else None

    def get_by_slug(self, slug: str, org_id: uuid.UUID) -> CategoryDefinition | None:  # noqa: F821
        for row in self._rows.values():
            if row.slug == slug and row.organization_id == org_id:
                return row
        return None

    def list_for_organization(self, org_id: uuid.UUID) -> list:
        return sorted(
            (r for r in self._rows.values() if r.organization_id == org_id), key=lambda r: r.slug
        )


class FakeSourceRepository:
    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, Source] = {}  # noqa: F821

    def add(self, source: Source) -> None:  # noqa: F821
        self._rows[source.id] = source

    def get(self, source_id: uuid.UUID, org_id: uuid.UUID) -> Source | None:  # noqa: F821
        row = self._rows.get(source_id)
        return row if row is not None and row.organization_id == org_id else None

    def list_for_organization(self, org_id: uuid.UUID) -> list:
        return [r for r in self._rows.values() if r.organization_id == org_id]


class FakeProductRepository:
    """In-memory products/listings/observations with APPEND-ONLY observations."""

    def __init__(self) -> None:
        self._products: dict[uuid.UUID, Product] = {}  # noqa: F821
        self._listings: dict[tuple[uuid.UUID, str], ProductListing] = {}  # noqa: F821
        self._observations: list[ProductObservation] = []  # noqa: F821

    def add(self, product: Product) -> None:  # noqa: F821
        self._products[product.id] = product

    def get(self, product_id: uuid.UUID, org_id: uuid.UUID) -> Product | None:  # noqa: F821
        row = self._products.get(product_id)
        return row if row is not None and row.organization_id == org_id else None

    def get_by_identity_key(self, identity_key: str, org_id: uuid.UUID) -> Product | None:  # noqa: F821
        for row in self._products.values():
            if row.identity_key == identity_key and row.organization_id == org_id:
                return row
        return None

    def list_for_organization(
        self,
        org_id: uuid.UUID,
        *,
        category_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list:
        rows = [
            r
            for r in self._products.values()
            if r.organization_id == org_id and (category_id is None or r.category_id == category_id)
        ]
        rows.sort(key=lambda r: (r.created_at, r.id), reverse=True)
        return rows[offset : offset + limit]

    def count_for_organization(
        self, org_id: uuid.UUID, *, category_id: uuid.UUID | None = None
    ) -> int:
        return len(
            [
                r
                for r in self._products.values()
                if r.organization_id == org_id
                and (category_id is None or r.category_id == category_id)
            ]
        )

    def update_projection(
        self,
        product_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        price: str | None,
        currency: str | None,
        availability: str | None,
        last_observed_at,
    ) -> None:
        row = self._products.get(product_id)
        if row is None or row.organization_id != org_id:
            return
        self._products[product_id] = replace(  # noqa: F821
            row,
            current_price=price,
            current_currency=currency,
            current_availability=availability,
            last_observed_at=last_observed_at,
            updated_at=last_observed_at,
        )

    def add_variant(self, variant: ProductVariant) -> None:  # noqa: F821
        self._variants.append(variant)  # type: ignore[attr-defined]

    def add_listing(self, listing: ProductListing) -> None:  # noqa: F821
        self._listings[(listing.source_id, listing.external_id)] = listing

    def get_listing(
        self, source_id: uuid.UUID, external_id: str, org_id: uuid.UUID
    ) -> ProductListing | None:  # noqa: F821
        row = self._listings.get((source_id, external_id))
        return row if row is not None and row.organization_id == org_id else None

    def add_observation(self, observation: ProductObservation) -> None:  # noqa: F821
        self._observations.append(observation)

    def list_observations(
        self, product_id: uuid.UUID, org_id: uuid.UUID, *, limit: int = 50, before=None
    ) -> list:
        rows = [
            o
            for o in self._observations
            if o.product_id == product_id
            and o.organization_id == org_id
            and (before is None or o.observed_at < before)
        ]
        rows.sort(key=lambda o: (o.observed_at, o.id), reverse=True)
        return rows[:limit]

    @property
    def all_observations(self) -> list:
        return list(self._observations)

    @property
    def all_listings(self) -> list:
        return list(self._listings.values())


# --- Phase 4 doubles ---
class FakeEvidenceStorage:
    """In-memory ``EvidenceStorage`` (blueprint 7.8): keys generated, bytes kept."""

    def __init__(self) -> None:
        self._blobs: dict[str, bytes] = {}

    def put(
        self, *, organization_id: uuid.UUID, kind: str, filename: str, content: bytes
    ) -> StoredEvidence:  # noqa: F821
        del filename  # metadata only; the adapter owns the key namespace
        key = f"{organization_id}/{kind}/{uuid.uuid4().hex}"
        self._blobs[key] = content
        checksum = hashlib.sha256(content).hexdigest()
        return StoredEvidence(storage_key=key, size_bytes=len(content), checksum_sha256=checksum)

    def read(self, storage_key: str) -> bytes:
        return self._blobs[storage_key]


class FakeEvidenceRepository:
    """In-memory ``EvidenceRepository`` — org-scoped like the real one."""

    def __init__(self) -> None:
        self._items: dict[uuid.UUID, EvidenceItem] = {}

    def add(self, item: EvidenceItem) -> None:  # noqa: F821
        self._items[item.id] = item

    def get(self, evidence_id: uuid.UUID, org_id: uuid.UUID) -> EvidenceItem | None:  # noqa: F821
        item = self._items.get(evidence_id)
        return item if item is not None and item.organization_id == org_id else None


class FakeCollectionRunRepository:
    """In-memory ``CollectionRunRepository`` — the import batch history."""

    def __init__(self) -> None:
        self._runs: dict[uuid.UUID, CollectionRun] = {}
        self._items: list[CollectionRunItem] = []

    def add(self, run: CollectionRun) -> None:  # noqa: F821
        self._runs[run.id] = run

    def update(self, run: CollectionRun) -> None:  # noqa: F821
        self._runs[run.id] = run  # frozen entity replaced wholesale

    def add_items(self, items: list[CollectionRunItem]) -> None:  # noqa: F821
        self._items.extend(items)

    def get(self, run_id: uuid.UUID, org_id: uuid.UUID) -> CollectionRun | None:  # noqa: F821
        run = self._runs.get(run_id)
        return run if run is not None and run.organization_id == org_id else None

    def count_for_source(self, org_id: uuid.UUID, *, source_id: uuid.UUID, run_type: str) -> int:  # noqa: F821
        return sum(
            1
            for r in self._runs.values()
            if r.organization_id == org_id and r.source_id == source_id and r.run_type == run_type
        )

    def list_for_organization(
        self,
        org_id: uuid.UUID,
        *,
        source_id: uuid.UUID | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[CollectionRun]:  # noqa: F821
        rows = [
            r
            for r in self._runs.values()
            if r.organization_id == org_id and (source_id is None or r.source_id == source_id)
        ]
        rows.sort(key=lambda r: (r.started_at, r.id), reverse=True)
        return rows[offset : offset + limit]

    def list_items(
        self,
        run_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[CollectionRunItem]:  # noqa: F821
        rows = [
            i
            for i in self._items
            if i.run_id == run_id
            and i.organization_id == org_id
            and (status is None or i.status == status)
        ]
        rows.sort(key=lambda i: i.row_index)
        return rows[offset : offset + limit]

    def find_completed(
        self, org_id: uuid.UUID, *, source_id: uuid.UUID, fingerprint: str
    ) -> CollectionRun | None:  # noqa: F821
        for run in self._runs.values():
            if (
                run.organization_id == org_id
                and run.source_id == source_id
                and run.mapping_fingerprint == fingerprint
                and run.status == "completed"
            ):
                return run
        return None


# --- Phase 5 doubles (durable workflows) ---
class FakeWorkflowRunRepository:
    """In-memory workflow runs. ``claim`` emulates the SQL conditional UPDATE:
    queued -> running (attempts+1), or running -> running ONLY when the stored
    lease is already expired against the fake's clock."""

    def __init__(self, *, lease_clock: FakeClock | None = None) -> None:
        self.runs: dict[uuid.UUID, Any] = {}
        self.steps: dict[uuid.UUID, list[Any]] = {}
        self.claims: list[uuid.UUID] = []
        self._now = lease_clock

    def _now_dt(self) -> datetime:
        return self._now.utcnow() if self._now is not None else datetime.now()

    def add(self, run: Any, *, steps: list[Any]) -> None:
        self.runs[run.id] = run
        self.steps[run.id] = list(steps)

    def find_by_idempotency_key(self, org_id: uuid.UUID, idempotency_key: str) -> Any | None:
        for run in self.runs.values():
            if run.organization_id == org_id and run.idempotency_key == idempotency_key:
                return run
        return None

    def get(self, run_id: uuid.UUID, org_id: uuid.UUID) -> Any | None:
        run = self.runs.get(run_id)
        return run if run is not None and run.organization_id == org_id else None

    def get_steps(self, run_id: uuid.UUID, org_id: uuid.UUID) -> list[Any]:
        return list(self.steps.get(run_id, []))

    def list_for_organization(
        self, org_id: uuid.UUID, *, status: str | None = None, limit: int = 20, offset: int = 0
    ) -> list[Any]:
        rows = [r for r in self.runs.values() if r.organization_id == org_id]
        if status is not None:
            rows = [r for r in rows if r.status == status]
        rows.sort(key=lambda r: r.queued_at, reverse=True)
        return rows[offset : offset + limit]

    def count_by_status(self, org_id: uuid.UUID) -> dict[str, int]:
        counts: dict[str, int] = {}
        for run in self.runs.values():
            if run.organization_id == org_id:
                counts[run.status] = counts.get(run.status, 0) + 1
        return counts

    def claim(
        self, run_id: uuid.UUID, org_id: uuid.UUID, *, worker: str, lease_seconds: int
    ) -> Any | None:
        run = self.get(run_id, org_id)
        if run is None:
            return None
        runnable = run.status == "queued" or (
            run.status == "running"
            and run.lease_until is not None
            and run.lease_until < self._now_dt()
        )
        if not runnable:
            return None
        self.claims.append(run_id)
        claimed = replace(
            run,
            status="running",
            attempts=run.attempts + 1,
            lease_owner=worker,
            lease_until=self._now_dt().fromtimestamp(
                self._now_dt().timestamp() + lease_seconds, tz=self._now_dt().tzinfo
            ),
            started_at=run.started_at or self._now_dt(),
        )
        self.runs[run_id] = claimed
        return claimed

    def renew_lease(
        self, run_id: uuid.UUID, org_id: uuid.UUID, *, worker: str, lease_seconds: int
    ) -> None:
        run = self.get(run_id, org_id)
        if run is not None and run.status == "running" and run.lease_owner == worker:
            self.runs[run_id] = replace(
                run,
                lease_until=self._now_dt().fromtimestamp(
                    self._now_dt().timestamp() + lease_seconds, tz=self._now_dt().tzinfo
                ),
            )

    def reset_to_queued(self, run_id: uuid.UUID, org_id: uuid.UUID) -> Any | None:
        run = self.get(run_id, org_id)
        if run is None or run.status != "running":
            return run
        self.runs[run_id] = replace(run, status="queued")
        return self.runs[run_id]

    def finish(
        self,
        run_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        status: str,
        result: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        run = self.get(run_id, org_id)
        if run is not None and run.status == "running":
            self.runs[run_id] = replace(
                run,
                status=status,
                result=result,
                error_code=error_code,
                error_message=error_message,
                finished_at=self._now_dt(),
            )

    def finalize_cancelled(self, run_id: uuid.UUID, org_id: uuid.UUID) -> None:
        run = self.get(run_id, org_id)
        if run is not None and run.status == "cancelled" and run.finished_at is None:
            self.runs[run_id] = replace(run, finished_at=self._now_dt())

    def cancel(self, run_id: uuid.UUID, org_id: uuid.UUID) -> Any | None:
        run = self.get(run_id, org_id)
        if run is None or run.status not in ("queued", "running"):
            return None
        self.runs[run_id] = replace(run, status="cancelled", finished_at=self._now_dt())
        return self.runs[run_id]

    def update_step(self, step: Any, org_id: uuid.UUID) -> None:
        rows = self.steps.get(step.run_id, [])
        for index, existing in enumerate(rows):
            if existing.id == step.id and existing.organization_id == org_id:
                rows[index] = step

    def list_failed(self, org_id: uuid.UUID, *, limit: int = 50) -> list[Any]:
        rows = [
            r for r in self.runs.values() if r.organization_id == org_id and r.status == "failed"
        ]
        rows.sort(key=lambda r: r.finished_at or r.queued_at, reverse=True)
        return rows[:limit]

    def list_stale_queued(
        self, org_id: uuid.UUID, *, older_than_seconds: int, limit: int = 100
    ) -> list[Any]:
        now = self._now_dt()
        cutoff = now.fromtimestamp(now.timestamp() - older_than_seconds, tz=now.tzinfo)
        rows = [
            r
            for r in self.runs.values()
            if r.organization_id == org_id and r.status == "queued" and r.updated_at < cutoff
        ]
        return rows[:limit]

    def list_organizations_with_stale_runs(
        self, *, older_than_seconds: int, limit: int = 100
    ) -> list[uuid.UUID]:
        seen: list[uuid.UUID] = []
        for run in self.runs.values():
            if run.status == "queued" and run.organization_id not in seen:
                seen.append(run.organization_id)
        return seen[:limit]


class FakeOutboxRepository:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def add(self, event: Any) -> None:
        self.events.append(event)

    def list_pending(self, org_id: uuid.UUID, *, limit: int) -> list[Any]:
        rows = [e for e in self.events if e.organization_id == org_id and e.status == "pending"]
        return rows[:limit]

    def mark_dispatched(self, event_ids: list[uuid.UUID], org_id: uuid.UUID) -> None:
        for event in self.events:
            if event.id in event_ids and event.organization_id == org_id:
                self.events[self.events.index(event)] = replace(
                    event, status="dispatched", dispatched_at=datetime.now()
                )

    def mark_deferred(
        self, event_id: uuid.UUID, org_id: uuid.UUID, *, last_error: str, delay_seconds: int
    ) -> None:
        for index, event in enumerate(self.events):
            if event.id == event_id and event.organization_id == org_id:
                self.events[index] = replace(
                    event,
                    dispatch_attempts=event.dispatch_attempts + 1,
                    last_error=last_error,
                )

    def mark_failed(self, event_id: uuid.UUID, org_id: uuid.UUID, *, last_error: str) -> None:
        for index, event in enumerate(self.events):
            if event.id == event_id and event.organization_id == org_id:
                self.events[index] = replace(
                    event,
                    dispatch_attempts=event.dispatch_attempts + 1,
                    status="failed",
                    last_error=last_error,
                )

    def list_failed(self, org_id: uuid.UUID, *, limit: int = 50) -> list[Any]:
        rows = [e for e in self.events if e.organization_id == org_id and e.status == "failed"]
        return rows[:limit]

    def list_organizations_with_pending_outbox(self, *, limit: int = 100) -> list[uuid.UUID]:
        seen: list[uuid.UUID] = []
        for event in self.events:
            if event.status == "pending" and event.organization_id not in seen:
                seen.append(event.organization_id)
        return seen[:limit]


class RecordingSender:
    """The WorkflowMessageSender double: records (event_type, payload, delay)."""

    def __init__(self, *, fail_times: int = 0) -> None:
        self.sent: list[tuple[str, dict[str, Any], int]] = []
        self._fail_times = fail_times

    def send(self, event_type: str, payload: dict[str, Any], *, delay_seconds: int = 0) -> None:
        if self._fail_times > 0:
            self._fail_times -= 1
            raise RuntimeError("broker unavailable (simulated)")
        self.sent.append((event_type, dict(payload), delay_seconds))


class FakeLeaseStore:
    """Global lease double: first acquire wins; same-owner re-acquire renews."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.acquires: list[str] = []

    def acquire(self, name: str, *, owner: str, lease_seconds: int) -> bool:
        self.acquires.append(name)
        row = self.rows.get(name)
        if row is None or row["owner"] == owner or not row["fresh"]:
            self.rows[name] = {"owner": owner, "fresh": True, "lease_until": datetime.now()}
            return True
        return False

    def set_holder(self, name: str, owner: str = "other-worker") -> None:
        self.rows[name] = {"owner": owner, "fresh": True, "lease_until": datetime.now()}

    def list(self) -> list[dict[str, Any]]:
        return [
            {
                "name": name,
                "owner": row["owner"],
                "lease_until": row["lease_until"],
                "fresh": row["fresh"],
            }
            for name, row in sorted(self.rows.items())
        ]


# --- Phase 6: web source lifecycle fakes -------------------------------------

from marketpulse.application.ports.alerts import (  # noqa: E402
    AlertSnapshot,
    DeliverySnapshot,
    PreferenceSnapshot,
    RuleSnapshot,
)
from marketpulse.application.ports.analyst import (  # noqa: E402  # noqa: E402
    AgentTurnRequest,
    AgentTurnResult,
    ConversationCreate,
)
from marketpulse.application.ports.competitors import (  # noqa: E402
    CandidateProposal,
    CompetitorSnapshot,
    CoverageRow,
    DiscoveryRequestSnapshot,
)
from marketpulse.application.ports.matching import (  # noqa: E402
    CompetitorListingFacts,
    CustomerCandidate,
    MatchSnapshot,
)
from marketpulse.application.ports.opportunities import (  # noqa: E402
    OpportunitySettingsSnapshot,
)
from marketpulse.application.ports.web_collection import (  # noqa: E402
    SourceCapabilityRow,
    SourceSnapshot,
)
from marketpulse.domain.alerts import AlertError  # noqa: E402
from marketpulse.domain.analyst import (  # noqa: E402
    ALLOWED_TOOLS,
    AgentRunSnapshot,
    ConversationSnapshot,
    MessageSnapshot,
    RunStatus,
    WorkspaceMemorySnapshot,
)
from marketpulse.domain.competitors import CompetitorError  # noqa: E402
from marketpulse.domain.feedback import (  # noqa: E402
    FeedbackItemSnapshot,
    FeedbackThemeSnapshot,
)
from marketpulse.domain.opportunities import (  # noqa: E402
    CategoryInputs,
    EvidenceSnapshot,
    OpportunitySnapshot,
)
from marketpulse.domain.trends import TrendSnapshot  # noqa: E402
from marketpulse.domain.web_collection import (  # noqa: E402
    FetchOutcome,
)


class FakeWebSourceRepository:
    """In-memory ``WebSourceRepository`` — org-scoped like the real one."""

    def __init__(self, rows: list[SourceSnapshot] | None = None) -> None:
        self._rows: dict[uuid.UUID, SourceSnapshot] = {}
        for row in rows or []:
            self._rows[row.id] = row

    def get_snapshot(self, source_id: uuid.UUID, org_id: uuid.UUID) -> SourceSnapshot | None:
        row = self._rows.get(source_id)
        return row if row is not None and row.organization_id == org_id else None

    def find_by_org_and_url(self, org_id: uuid.UUID, source_url: str) -> SourceSnapshot | None:
        for row in self._rows.values():
            if row.organization_id == org_id and row.source_url == source_url:
                return row
        return None

    def register_web(
        self,
        source: SourceSnapshot,
        *,
        cadence_seconds: int | None,
        next_sync_at: datetime | None,
    ) -> None:
        self._rows[source.id] = source

    def register_api(
        self,
        source: SourceSnapshot,
        *,
        next_sync_at: datetime | None,
    ) -> None:
        self._rows[source.id] = source

    def delete_source(self, source_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        row = self._rows.get(source_id)
        if row is None or row.organization_id != org_id:
            return False
        del self._rows[source_id]
        return True

    def _replace(self, snapshot: SourceSnapshot) -> None:
        self._rows[snapshot.id] = snapshot

    def set_status(self, source_id: uuid.UUID, org_id: uuid.UUID, status: str) -> None:
        row = self._rows.get(source_id)
        if row is None or row.organization_id != org_id:
            raise ValueError(f"source {source_id} not visible to org {org_id}")
        self._rows[source_id] = replace(row, status=status)

    def record_inspection(
        self,
        source_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        report: dict,
        status: str,
        inspected_at: datetime,
    ) -> None:
        row = self._rows.get(source_id)
        if row is None or row.organization_id != org_id:
            raise ValueError(f"source {source_id} not visible to org {org_id}")
        self._rows[source_id] = replace(
            row, capability_report=report, status=status, last_inspected_at=inspected_at
        )

    def set_schedule(
        self,
        source_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        cadence_seconds: int | None,
        next_sync_at: datetime | None,
        category_slug: str | None,
    ) -> None:
        row = self._rows.get(source_id)
        if row is None or row.organization_id != org_id:
            raise ValueError(f"source {source_id} not visible to org {org_id}")
        self._rows[source_id] = replace(
            row,
            sync_cadence_seconds=cadence_seconds,
            next_sync_at=next_sync_at,
            sync_category_slug=category_slug,
        )

    def record_sync_outcome(
        self,
        source_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        ok: bool,
        at: datetime,
        error_code: str | None,
        error_message: str | None,
        failure_streak: int,
        next_sync_at: datetime | None,
    ) -> None:
        row = self._rows.get(source_id)
        if row is None or row.organization_id != org_id:
            raise ValueError(f"source {source_id} not visible to org {org_id}")
        if ok:
            self._rows[source_id] = replace(
                row,
                last_sync_at=at,
                last_sync_ok_at=at,
                last_sync_error_code=None,
                last_sync_error_message=None,
                sync_failure_streak=0,
                next_sync_at=next_sync_at,
            )
        else:
            self._rows[source_id] = replace(
                row,
                last_sync_at=at,
                last_sync_error_code=error_code,
                last_sync_error_message=error_message,
                sync_failure_streak=failure_streak,
                next_sync_at=next_sync_at,
            )

    def list_due(self, org_id: uuid.UUID, *, now: datetime, limit: int) -> list[SourceSnapshot]:
        rows = [
            r
            for r in self._rows.values()
            if r.organization_id == org_id
            and r.source_type == "web"
            and r.status == "approved"
            and r.next_sync_at is not None
            and r.next_sync_at <= now
        ]
        rows.sort(key=lambda r: r.next_sync_at or now)
        return rows[:limit]

    def list_organizations_with_due(self, *, now: datetime, limit: int) -> list[uuid.UUID]:
        orgs = {
            r.organization_id
            for r in self._rows.values()
            if r.source_type == "web"
            and r.status == "approved"
            and r.next_sync_at is not None
            and r.next_sync_at <= now
        }
        return list(orgs)[:limit]


class FakeSourceCapabilityRepository:
    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, list[SourceCapabilityRow]] = {}

    def replace_for_source(
        self, org_id: uuid.UUID, source_id: uuid.UUID, rows: list[SourceCapabilityRow]
    ) -> None:
        self._rows[source_id] = list(rows)

    def list_for_source(self, org_id: uuid.UUID, source_id: uuid.UUID) -> list[SourceCapabilityRow]:
        return list(self._rows.get(source_id, []))


class FakeWebFetcher:
    """Scripted ``WebFetcher``: url -> (status, content_type, body) or raise."""

    def __init__(
        self,
        responses: dict[str, tuple[int, str, bytes]],
        *,
        error: Exception | None = None,
        error_urls: dict[str, Exception] | None = None,
    ) -> None:
        self.responses = responses
        self.error = error
        self.error_urls = error_urls or {}
        self.calls: list[str] = []

    def fetch(self, url: str) -> FetchOutcome:
        self.calls.append(url)
        if url in self.error_urls:
            raise self.error_urls[url]
        if self.error is not None:
            raise self.error
        status, content_type, body = self.responses.get(
            url, (404, "text/html", b"<html><body>missing</body></html>")
        )
        return FetchOutcome(
            url=url,
            final_url=url,
            status=status,
            content_type=content_type,
            body=body,
            fetched_at=0.0,
            redirects=0,
        )


# --- Phase 7 fakes (competitor intelligence) ---------------------------------


class FakeCompetitorRepository:
    """In-memory ``CompetitorRepository`` — org-scoped like the real one."""

    def __init__(self, sources: FakeWebSourceRepository | None = None) -> None:
        self._rows: dict[uuid.UUID, CompetitorSnapshot] = {}
        self._source_links: dict[uuid.UUID, uuid.UUID] = {}  # competitor -> source
        # Production resolves the monitoring link through sources.competitor_id
        # (the FK register_monitored writes). When the test wires the shared
        # source store, the fake reads it the same way — one store, two views.
        self.sources = sources

    def link_source(self, competitor_id: uuid.UUID, source_id: uuid.UUID) -> None:
        self._source_links[competitor_id] = source_id

    def get_snapshot(
        self, competitor_id: uuid.UUID, org_id: uuid.UUID
    ) -> CompetitorSnapshot | None:
        row = self._rows.get(competitor_id)
        return row if row is not None and row.organization_id == org_id else None

    def find_by_url(self, org_id: uuid.UUID, canonical_url: str) -> CompetitorSnapshot | None:
        for row in self._rows.values():
            if row.organization_id == org_id and row.canonical_url == canonical_url:
                return row
        return None

    def list_for_organization(
        self,
        org_id: uuid.UUID,
        *,
        lifecycle: str | None = None,
        search: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[CompetitorSnapshot]:
        rows = [
            r
            for r in self._rows.values()
            if r.organization_id == org_id
            and (lifecycle is None or r.lifecycle == lifecycle)
            and (search is None or search.lower() in r.name.lower())
        ]
        rows.sort(key=lambda r: r.created_at, reverse=True)
        return rows[offset : offset + limit]

    def list_for_request(
        self, request_id: uuid.UUID, org_id: uuid.UUID
    ) -> list[CompetitorSnapshot]:
        rows = [
            r
            for r in self._rows.values()
            if r.organization_id == org_id and r.discovery_request_id == request_id
        ]
        rows.sort(key=lambda r: r.created_at)
        return rows

    def create(
        self,
        *,
        competitor_id: uuid.UUID,
        org_id: uuid.UUID,
        name: str,
        canonical_url: str | None,
        market: str | None,
        notes: str | None,
        lifecycle: str,
        classification: str,
        origin: str,
        verification: dict[str, Any] | None,
        verified_at: datetime | None,
        decided_at: datetime | None,
        discovery_request_id: uuid.UUID | None = None,
        discovery_evidence: dict[str, Any] | None = None,
        unresolved_questions: list[str] | None = None,
        discovered_at: datetime | None = None,
    ) -> None:
        now = datetime.now(UTC)
        self._rows[competitor_id] = CompetitorSnapshot(
            id=competitor_id,
            organization_id=org_id,
            name=name,
            canonical_url=canonical_url,
            market=market,
            notes=notes,
            lifecycle=lifecycle,
            classification=classification,
            origin=origin,
            verification=verification,
            verified_at=verified_at,
            decided_at=decided_at,
            discovery_request_id=discovery_request_id,
            discovery_evidence=discovery_evidence,
            unresolved_questions=tuple(unresolved_questions or ()),
            discovered_at=discovered_at,
            created_at=now,
            updated_at=now,
        )

    def set_lifecycle(
        self,
        competitor_id: uuid.UUID,
        org_id: uuid.UUID,
        lifecycle: str,
        *,
        decided_at: datetime | None,
    ) -> None:
        row = self._require(competitor_id, org_id)
        self._rows[competitor_id] = replace(
            row, lifecycle=lifecycle, decided_at=decided_at or row.decided_at
        )

    def record_verification(
        self,
        competitor_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        verification: dict[str, Any],
        verified_at: datetime,
        lifecycle: str,
    ) -> None:
        row = self._require(competitor_id, org_id)
        self._rows[competitor_id] = replace(
            row, verification=verification, verified_at=verified_at, lifecycle=lifecycle
        )

    def update_details(
        self,
        competitor_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        name: str | None,
        market: str | None,
        notes: str | None,
        classification: str | None,
    ) -> None:
        row = self._require(competitor_id, org_id)
        self._rows[competitor_id] = replace(
            row,
            name=name if name is not None else row.name,
            market=market if market is not None else row.market,
            notes=notes if notes is not None else row.notes,
            classification=classification if classification is not None else row.classification,
        )

    def delete(self, competitor_id: uuid.UUID, org_id: uuid.UUID) -> None:
        self._require(competitor_id, org_id)
        del self._rows[competitor_id]
        self._source_links.pop(competitor_id, None)

    def monitored_source_id(self, competitor_id: uuid.UUID, org_id: uuid.UUID) -> uuid.UUID | None:
        row = self._rows.get(competitor_id)
        if row is None or row.organization_id != org_id:
            return None
        if self.sources is not None:
            for snapshot in self.sources._rows.values():  # noqa: SLF001 - test double
                if snapshot.organization_id == org_id and snapshot.competitor_id == competitor_id:
                    return snapshot.id
            return None
        return self._source_links.get(competitor_id)

    def _require(self, competitor_id: uuid.UUID, org_id: uuid.UUID) -> CompetitorSnapshot:
        row = self._rows.get(competitor_id)
        if row is None or row.organization_id != org_id:
            raise ValueError(f"competitor {competitor_id} not visible to org {org_id}")
        return row


class FakeCoverageRepository:
    """In-memory ``CoverageRepository`` — one row per competitor+category."""

    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, list[CoverageRow]] = {}

    def list_for_competitor(self, org_id: uuid.UUID, competitor_id: uuid.UUID) -> list[CoverageRow]:
        rows = [r for r in self._rows.get(competitor_id, []) if r.organization_id == org_id]
        return sorted(rows, key=lambda r: r.category_slug)

    def upsert(
        self,
        *,
        row_id: uuid.UUID,
        org_id: uuid.UUID,
        competitor_id: uuid.UUID,
        category_slug: str,
        status: str,
        confidence: str | None,
        evidence: dict[str, Any] | None,
        verified_at: datetime | None,
    ) -> None:
        rows = self._rows.setdefault(competitor_id, [])
        for index, row in enumerate(rows):
            if row.competitor_id == competitor_id and row.category_slug == category_slug:
                rows[index] = replace(
                    row,
                    status=status,
                    confidence=confidence,
                    evidence=evidence,
                    verified_at=verified_at,
                )
                return
        rows.append(
            CoverageRow(
                id=row_id,
                organization_id=org_id,
                competitor_id=competitor_id,
                category_slug=category_slug,
                status=status,
                confidence=confidence,
                evidence=evidence,
                verified_at=verified_at,
            )
        )


class FakeDiscoveryRequestRepository:
    """In-memory ``DiscoveryRequestRepository`` — the §8.6 workflow rows."""

    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, DiscoveryRequestSnapshot] = {}

    def get_snapshot(
        self, request_id: uuid.UUID, org_id: uuid.UUID
    ) -> DiscoveryRequestSnapshot | None:
        row = self._rows.get(request_id)
        return row if row is not None and row.organization_id == org_id else None

    def list_recent(self, org_id: uuid.UUID, *, limit: int = 20) -> list[DiscoveryRequestSnapshot]:
        rows = [row for row in self._rows.values() if row.organization_id == org_id]
        rows.sort(key=lambda row: (row.created_at, row.id), reverse=True)
        return rows[: max(1, min(int(limit), 100))]

    def create(
        self,
        *,
        request_id: uuid.UUID,
        org_id: uuid.UUID,
        entry_path: str,
        market: str | None,
        business_type: str | None,
        category_slugs: Sequence[str],
        query: str | None,
        provider: str | None,
    ) -> None:
        now = datetime.now(UTC)
        self._rows[request_id] = DiscoveryRequestSnapshot(
            id=request_id,
            organization_id=org_id,
            entry_path=entry_path,
            market=market,
            business_type=business_type,
            category_slugs=tuple(category_slugs),
            query=query,
            status="requested",
            provider=provider,
            error_code=None,
            error_message=None,
            candidates_found=0,
            created_at=now,
            updated_at=now,
        )

    def set_status(
        self,
        request_id: uuid.UUID,
        org_id: uuid.UUID,
        status: str,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
        candidates_found: int | None = None,
    ) -> None:
        row = self._rows.get(request_id)
        if row is None or row.organization_id != org_id:
            raise ValueError(f"discovery request {request_id} not visible to org {org_id}")
        self._rows[request_id] = replace(
            row,
            status=status,
            error_code=error_code or row.error_code,
            error_message=error_message or row.error_message,
            candidates_found=candidates_found
            if candidates_found is not None
            else row.candidates_found,
        )


# --- Phase 8 fakes (matching + price intelligence) ---------------------------


class FakeMatchRepository:
    """In-memory ``MatchRepository`` — org-scoped like the real one."""

    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, MatchSnapshot] = {}

    def get_snapshot(self, match_id: uuid.UUID, org_id: uuid.UUID) -> MatchSnapshot | None:
        row = self._rows.get(match_id)
        return row if row is not None and row.organization_id == org_id else None

    def find_pair(
        self, org_id: uuid.UUID, listing_id: uuid.UUID, product_id: uuid.UUID
    ) -> MatchSnapshot | None:
        for row in self._rows.values():
            if (
                row.organization_id == org_id
                and row.listing_id == listing_id
                and row.product_id == product_id
            ):
                return row
        return None

    def list_for_organization(
        self,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
        product_id: uuid.UUID | None = None,
        listing_id: uuid.UUID | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[MatchSnapshot]:
        rows = [
            r
            for r in self._rows.values()
            if r.organization_id == org_id
            and (status is None or r.status == status)
            and (product_id is None or r.product_id == product_id)
            and (listing_id is None or r.listing_id == listing_id)
        ]
        rows.sort(key=lambda r: r.score, reverse=True)
        return rows[offset : offset + limit]

    def create(self, snapshot: MatchSnapshot) -> None:
        self._rows[snapshot.id] = snapshot

    def clear_pending(self, listing_id: uuid.UUID, org_id: uuid.UUID) -> None:
        self._rows = {
            mid: r
            for mid, r in self._rows.items()
            if not (
                r.organization_id == org_id and r.listing_id == listing_id and r.status == "pending"
            )
        }

    def set_status(
        self,
        match_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        status: str,
        reviewer_id: uuid.UUID | None,
        reviewed_at: datetime,
    ) -> None:
        row = self._rows.get(match_id)
        if row is None or row.organization_id != org_id:
            raise ValueError(f"match {match_id} not visible to org {org_id}")
        self._rows[match_id] = replace(
            row, status=status, reviewer_id=reviewer_id, reviewed_at=reviewed_at
        )


class FakeMatchCandidateReader:
    """In-memory ``MatchCandidateReader`` with canned competitor/customer facts."""

    def __init__(self) -> None:
        self.competitor_facts: dict[uuid.UUID, CompetitorListingFacts] = {}
        self.customer_facts: dict[str, list[CustomerCandidate]] = {}
        self.source_listings: dict[uuid.UUID, list[uuid.UUID]] = {}
        self.listing_to_product: dict[uuid.UUID, uuid.UUID] = {}
        self.listing_titles: dict[uuid.UUID, str] = {}
        self.product_names: dict[uuid.UUID, str] = {}

    def competitor_listing(
        self, listing_id: uuid.UUID, org_id: uuid.UUID
    ) -> CompetitorListingFacts | None:
        return self.competitor_facts.get(listing_id)

    def customer_candidates(self, org_id: uuid.UUID, category_slug: str) -> list[CustomerCandidate]:
        return list(self.customer_facts.get(category_slug, []))

    def listings_for_source(self, source_id: uuid.UUID, org_id: uuid.UUID) -> Sequence[uuid.UUID]:
        return list(self.source_listings.get(source_id, []))

    def product_ids_for_listings(
        self, org_id: uuid.UUID, listing_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, uuid.UUID]:
        return {lid: pid for lid, pid in self.listing_to_product.items() if lid in set(listing_ids)}

    def describe_listings(
        self, org_id: uuid.UUID, listing_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, str]:
        return {lid: t for lid, t in self.listing_titles.items() if lid in set(listing_ids)}

    def describe_products(
        self, org_id: uuid.UUID, product_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, str]:
        return {pid: n for pid, n in self.product_names.items() if pid in set(product_ids)}


# --- Phase 9 fakes (alerts + notification center) ---------------------------


class FakeAlertRepository:
    """In-memory ``AlertRepository`` — the dedupe unique index emulated."""

    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, AlertSnapshot] = {}
        self._keys: dict[tuple[uuid.UUID, str], uuid.UUID] = {}

    def get(self, alert_id: uuid.UUID, org_id: uuid.UUID) -> AlertSnapshot | None:
        row = self._rows.get(alert_id)
        return row if row is not None and row.organization_id == org_id else None

    def find_by_dedupe(self, org_id: uuid.UUID, dedupe_key: str) -> AlertSnapshot | None:
        alert_id = self._keys.get((org_id, dedupe_key))
        return self._rows.get(alert_id) if alert_id is not None else None

    def create(self, snapshot: AlertSnapshot) -> bool:
        key = (snapshot.organization_id, snapshot.dedupe_key)
        if key in self._keys:
            return False  # the unique index says duplicate
        self._rows[snapshot.id] = snapshot
        self._keys[key] = snapshot.id
        return True

    def list(
        self,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
        rule_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[AlertSnapshot]:
        rows = [
            r
            for r in self._rows.values()
            if r.organization_id == org_id
            and (status is None or r.status == status)
            and (rule_type is None or r.rule_type == rule_type)
        ]
        rows.sort(key=lambda r: r.created_at, reverse=True)
        return rows[offset : offset + limit]

    def unread_count(self, org_id: uuid.UUID) -> int:
        unread = [
            r for r in self._rows.values() if r.organization_id == org_id and r.status == "unread"
        ]
        return len(unread)

    def last_fired_for_entity(
        self, org_id: uuid.UUID, rule_type: str, entity_id: uuid.UUID
    ) -> datetime | None:
        fired = [
            r.created_at
            for r in self._rows.values()
            if r.organization_id == org_id and r.rule_type == rule_type and r.entity_id == entity_id
        ]
        return max(fired) if fired else None

    def set_status(
        self, alert_id: uuid.UUID, org_id: uuid.UUID, *, status: str, at: datetime
    ) -> None:
        row = self._rows.get(alert_id)
        if row is None or row.organization_id != org_id:
            raise ValueError(f"alert {alert_id} not visible to org {org_id}")
        updates: dict = {"status": status}
        if status == "read":
            updates["read_at"] = at
        elif status == "acknowledged":
            updates["acknowledged_at"] = at
        elif status == "resolved":
            updates["resolved_at"] = at
        self._rows[alert_id] = replace(row, **updates)


class FakeAlertRuleRepository:
    """In-memory ``AlertRuleRepository`` — defaults ensured, never re-created."""

    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, RuleSnapshot] = {}

    def list(self, org_id: uuid.UUID) -> list[RuleSnapshot]:
        return [r for r in self._rows.values() if r.organization_id == org_id]

    def get_by_type(self, org_id: uuid.UUID, rule_type: str) -> RuleSnapshot | None:
        for row in self._rows.values():
            if row.organization_id == org_id and row.rule_type == rule_type:
                return row
        return None

    def ensure_defaults(self, org_id: uuid.UUID, defaults: Sequence[RuleSnapshot]) -> None:
        existing = {r.rule_type for r in self._rows.values() if r.organization_id == org_id}
        for snapshot in defaults:
            if snapshot.rule_type in existing:
                continue
            self._rows[snapshot.id] = snapshot

    def update(
        self,
        rule_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        severity: str | None = None,
        threshold_pct: Decimal | None = None,
        cooldown_minutes: int | None = None,
        enabled: bool | None = None,
    ) -> RuleSnapshot:
        row = self._rows.get(rule_id)
        if row is None or row.organization_id != org_id:
            raise ValueError(f"rule {rule_id} not visible to org {org_id}")
        updated = replace(
            row,
            severity=severity if severity is not None else row.severity,
            threshold_pct=threshold_pct if threshold_pct is not None else row.threshold_pct,
            cooldown_minutes=(
                cooldown_minutes if cooldown_minutes is not None else row.cooldown_minutes
            ),
            enabled=enabled if enabled is not None else row.enabled,
        )
        self._rows[rule_id] = updated
        return updated


class FakeDeliveryRepository:
    """In-memory ``DeliveryRepository`` — one row per (alert, channel)."""

    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, DeliverySnapshot] = {}
        self._targets: dict[tuple[uuid.UUID, uuid.UUID, str], uuid.UUID] = {}

    def find_target(
        self, org_id: uuid.UUID, alert_id: uuid.UUID, channel: str
    ) -> DeliverySnapshot | None:
        delivery_id = self._targets.get((org_id, alert_id, channel))
        return self._rows.get(delivery_id) if delivery_id is not None else None

    def create(self, snapshot: DeliverySnapshot) -> bool:
        key = (snapshot.organization_id, snapshot.alert_id, snapshot.channel)
        if key in self._targets:
            return False  # the unique target says duplicate
        self._rows[snapshot.id] = snapshot
        self._targets[key] = snapshot.id
        return True

    def record_attempt(
        self,
        delivery_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        status: str,
        at: datetime,
        error: str | None = None,
        provider_ref: str | None = None,
    ) -> None:
        row = self._rows.get(delivery_id)
        if row is None or row.organization_id != org_id:
            raise ValueError(f"delivery {delivery_id} not visible to org {org_id}")
        self._rows[delivery_id] = replace(
            row,
            status=status,
            attempts=row.attempts + 1,
            last_attempt_at=at,
            last_error=error,
            provider_ref=provider_ref,
        )

    def list_for_organization(
        self, org_id: uuid.UUID, *, limit: int = 200
    ) -> list[DeliverySnapshot]:
        rows = [r for r in self._rows.values() if r.organization_id == org_id]
        rows.sort(key=lambda r: r.id.int, reverse=True)
        return rows[:limit]


class FakePreferenceRepository:
    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, PreferenceSnapshot] = {}

    def get(self, org_id: uuid.UUID, user_id: uuid.UUID) -> PreferenceSnapshot | None:
        for row in self._rows.values():
            if row.organization_id == org_id and row.user_id == user_id:
                return row
        return None

    def upsert(self, snapshot: PreferenceSnapshot) -> PreferenceSnapshot:
        self._rows[snapshot.id] = snapshot
        return snapshot


class FakeRecipientReader:
    def __init__(self) -> None:
        self.emails: dict[uuid.UUID, str | None] = {}

    def email_for_user(self, org_id: uuid.UUID, user_id: uuid.UUID) -> str | None:
        return self.emails.get(user_id)


class FakeEmailSender:
    """A recording ``EmailSender`` — succeeds, fails, or raises on command."""

    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.mode: str = "ok"  # ok | fail | raise_alert

    def send(self, *, to_email: str, subject: str, body: str) -> str:
        if self.mode == "raise_alert":
            raise AlertError(
                "No email provider is configured.", error_code="ALERT_EMAIL_UNCONFIGURED"
            )
        if self.mode == "fail":
            raise RuntimeError("smtp down")
        self.sent.append({"to": to_email, "subject": subject, "body": body})
        return f"msg-{len(self.sent)}"


# --- Phase 10 fakes (global trends + customer voice) -------------------------


class FakeTrendRepository:
    """In-memory ``TrendRepository`` — the natural unique index emulated."""

    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, TrendSnapshot] = {}

    @staticmethod
    def _key(
        org_id: uuid.UUID,
        *,
        topic: str,
        geography: str,
        period_start: date,
        period_end: date,
        source_name: str,
    ) -> tuple:
        return (
            org_id,
            topic.lower(),
            geography.upper(),
            period_start,
            period_end,
            source_name.lower(),
        )

    def find_by_key(
        self,
        org_id: uuid.UUID,
        *,
        topic: str,
        geography: str,
        period_start: date,
        period_end: date,
        source_name: str,
    ) -> TrendSnapshot | None:
        key = self._key(
            org_id,
            topic=topic,
            geography=geography,
            period_start=period_start,
            period_end=period_end,
            source_name=source_name,
        )
        for row in self._rows.values():
            if (
                self._key(
                    row.organization_id,
                    topic=row.topic,
                    geography=row.geography,
                    period_start=row.period_start,
                    period_end=row.period_end,
                    source_name=row.source_name,
                )
                == key
            ):
                return row
        return None

    def create(self, snapshot: TrendSnapshot) -> bool:
        if (
            self.find_by_key(
                snapshot.organization_id,
                topic=snapshot.topic,
                geography=snapshot.geography,
                period_start=snapshot.period_start,
                period_end=snapshot.period_end,
                source_name=snapshot.source_name,
            )
            is not None
        ):
            return False
        self._rows[snapshot.id] = snapshot
        return True

    def list(
        self,
        org_id: uuid.UUID,
        *,
        topic: str | None = None,
        geography: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[TrendSnapshot]:
        rows = [
            r
            for r in self._rows.values()
            if r.organization_id == org_id
            and (topic is None or r.topic == topic)
            and (geography is None or r.geography == geography)
        ]
        rows.sort(key=lambda r: r.created_at, reverse=True)
        return rows[offset : offset + limit]

    def get(self, signal_id: uuid.UUID, org_id: uuid.UUID) -> TrendSnapshot | None:
        row = self._rows.get(signal_id)
        return row if row is not None and row.organization_id == org_id else None

    def delete(self, signal_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        row = self._rows.get(signal_id)
        if row is None or row.organization_id != org_id:
            return False
        del self._rows[signal_id]
        return True


class FakeFeedbackItemRepository:
    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, FeedbackItemSnapshot] = {}

    def find_by_ref(
        self, org_id: uuid.UUID, source_name: str, external_ref: str
    ) -> FeedbackItemSnapshot | None:
        for row in self._rows.values():
            if (
                row.organization_id == org_id
                and row.source_name == source_name
                and row.external_ref == external_ref
            ):
                return row
        return None

    def create(self, snapshot: FeedbackItemSnapshot) -> bool:
        if (
            self.find_by_ref(snapshot.organization_id, snapshot.source_name, snapshot.external_ref)
            is not None
        ):
            return False
        self._rows[snapshot.id] = snapshot
        return True

    def list(
        self,
        org_id: uuid.UUID,
        *,
        product_id: uuid.UUID | None = None,
        category_slug: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[FeedbackItemSnapshot]:
        rows = [
            r
            for r in self._rows.values()
            if r.organization_id == org_id
            and (product_id is None or r.product_id == product_id)
            and (category_slug is None or r.category_slug == category_slug)
        ]
        rows.sort(key=lambda r: r.created_at, reverse=True)
        return rows[offset : offset + limit]

    def list_for_scope(
        self, org_id: uuid.UUID, *, product_id: uuid.UUID | None, category_slug: str | None
    ) -> list[FeedbackItemSnapshot]:
        return [
            r
            for r in self._rows.values()
            if r.organization_id == org_id
            and r.product_id == product_id
            and r.category_slug == category_slug
        ]

    def delete(self, item_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        row = self._rows.get(item_id)
        if row is None or row.organization_id != org_id:
            return False
        del self._rows[item_id]
        return True


class FakeFeedbackThemeRepository:
    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, FeedbackThemeSnapshot] = {}

    def list(
        self,
        org_id: uuid.UUID,
        *,
        product_id: uuid.UUID | None = None,
        category_slug: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[FeedbackThemeSnapshot]:
        rows = [
            r
            for r in self._rows.values()
            if r.organization_id == org_id
            and (product_id is None or r.product_id == product_id)
            and (category_slug is None or r.category_slug == category_slug)
        ]
        rows.sort(key=lambda r: (-r.sample_size, r.theme))
        return rows[offset : offset + limit]

    def replace_scope(
        self,
        org_id: uuid.UUID,
        *,
        scope_key: str,
        product_id: uuid.UUID | None,
        category_slug: str | None,
        themes: Sequence[FeedbackThemeSnapshot],
    ) -> int:
        for stale_id in [
            i
            for i, r in self._rows.items()
            if r.organization_id == org_id and r.scope_key == scope_key
        ]:
            del self._rows[stale_id]
        for snapshot in themes:
            self._rows[snapshot.id] = snapshot
        return len(themes)

    def get(self, theme_id: uuid.UUID, org_id: uuid.UUID) -> FeedbackThemeSnapshot | None:
        row = self._rows.get(theme_id)
        return row if row is not None and row.organization_id == org_id else None


class FakeAuditForTrends:
    """A recording audit writer shaped like AuditService.record."""

    def __init__(self) -> None:
        self.recorded: list[dict] = []

    def record(self, *, ctx, action, entity_type, entity_id, metadata=None) -> None:
        self.recorded.append(
            {"action": action, "entity_type": entity_type, "metadata": metadata or {}}
        )


# --- Phase 11 fakes (opportunity engine) --------------------------------------


class FakeOpportunityInputsProvider:
    """Serves canned CategoryInputs per category slug (the composition seam)."""

    def __init__(self) -> None:
        self._rows: dict[tuple[uuid.UUID, str], CategoryInputs] = {}
        self.calls: list[tuple[uuid.UUID, str]] = []

    def set(self, org_id: uuid.UUID, category_slug: str, inputs: CategoryInputs) -> None:
        self._rows[(org_id, category_slug)] = inputs

    def gather(self, org_id: uuid.UUID, category_slug: str) -> CategoryInputs:
        self.calls.append((org_id, category_slug))
        found = self._rows.get((org_id, category_slug))
        if found is not None:
            return found
        return CategoryInputs(
            category_slug=category_slug,
            display_name=category_slug,
            business_fit=0.5,
            product_count=0,
            negative_themes=(),
            positive_themes=(),
            trend_signals=(),
            newest_evidence_at=None,
        )


class FakeOpportunityRepository:
    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, OpportunitySnapshot] = {}
        self._evidence: dict[uuid.UUID, list[dict]] = {}

    def find_by_category(self, org_id: uuid.UUID, category_slug: str) -> OpportunitySnapshot | None:
        for row in self._rows.values():
            if row.organization_id == org_id and row.category_slug == category_slug:
                return row
        return None

    def upsert(
        self, snapshot: OpportunitySnapshot, evidence: Sequence[dict], *, preserve_status: bool
    ) -> bool:
        existing = self.find_by_category(snapshot.organization_id, snapshot.category_slug)
        created = existing is None
        if existing is not None and preserve_status:
            snapshot = replace(
                snapshot,
                id=existing.id,
                status=existing.status,
                owner_notes=existing.owner_notes,
                created_at=existing.created_at,
            )
        self._rows[snapshot.id] = snapshot
        self._evidence[snapshot.id] = [dict(item) for item in evidence]
        return created

    def list(
        self,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
        category_slug: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[OpportunitySnapshot]:
        rows = [
            r
            for r in self._rows.values()
            if r.organization_id == org_id
            and (status is None or r.status == status)
            and (category_slug is None or r.category_slug == category_slug)
        ]
        rows.sort(key=lambda r: -r.score)
        return rows[offset : offset + limit]

    def get(self, opportunity_id: uuid.UUID, org_id: uuid.UUID) -> OpportunitySnapshot | None:
        row = self._rows.get(opportunity_id)
        return row if row is not None and row.organization_id == org_id else None

    def evidence_for(self, org_id: uuid.UUID, opportunity_id: uuid.UUID) -> list[EvidenceSnapshot]:
        rows = self._evidence.get(opportunity_id, [])
        return [
            EvidenceSnapshot(
                id=uuid.uuid5(uuid.NAMESPACE_URL, f"{opportunity_id}:{index}"),
                opportunity_id=opportunity_id,
                kind=item["kind"],
                source_type=item["source_type"],
                ref=dict(item["ref"]),
                summary=item["summary"],
                created_at=self._rows[opportunity_id].updated_at,
            )
            for index, item in enumerate(rows)
        ]

    def set_status(
        self,
        opportunity_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        status: str,
        owner_notes: str | None,
        at,
    ) -> bool:
        row = self._rows.get(opportunity_id)
        if row is None or row.organization_id != org_id:
            return False
        self._rows[opportunity_id] = replace(
            row, status=status, owner_notes=owner_notes, updated_at=at
        )
        return True


class FakeOpportunitySettingsRepository:
    def __init__(self) -> None:
        self._row: dict[uuid.UUID, OpportunitySettingsSnapshot] = {}

    def get(self, org_id: uuid.UUID) -> OpportunitySettingsSnapshot | None:
        return self._row.get(org_id)

    def upsert(
        self, org_id: uuid.UUID, *, weights, fit_categories, location, customer_segment, at
    ) -> OpportunitySettingsSnapshot:
        snapshot = OpportunitySettingsSnapshot(
            organization_id=org_id,
            weights=dict(weights),
            fit_categories=[dict(item) for item in fit_categories],
            location=location,
            customer_segment=customer_segment,
            updated_at=at,
        )
        self._row[org_id] = snapshot
        return snapshot


# --- Phase 12 fakes (AI analyst) ------------------------------------------------


class FakeAnalystToolCatalog:
    """Canned tool outputs + a call log (the gateway's test seam)."""

    def __init__(self) -> None:
        self._outputs: dict[str, dict] = {}
        self.calls: list[tuple[uuid.UUID, str, dict]] = []

    def set(self, name: str, output: dict) -> None:
        self._outputs[name] = output

    def known_tools(self) -> frozenset[str]:
        return ALLOWED_TOOLS

    def arg_limits(self, name: str) -> dict[str, int]:
        return {
            "query": 200,
            "product_id": 64,
            "competitor_name": 160,
            "category_slug": 64,
            "topic_query": 120,
            "opportunity_id": 64,
            "report_id": 64,
        }

    def execute(self, org_id: uuid.UUID, name: str, arguments: dict, *, ctx=None) -> dict:
        self.calls.append((org_id, name, dict(arguments)))
        found = self._outputs.get(name)
        if found is None:
            return {"results": [], "citations": [], "limitations": "no canned output"}
        return found


class FakeAgentRunRepository:
    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, AgentRunSnapshot] = {}

    def create(self, snapshot: AgentRunSnapshot) -> AgentRunSnapshot:
        self._rows[snapshot.id] = snapshot
        return snapshot

    def get(self, run_id: uuid.UUID, org_id: uuid.UUID) -> AgentRunSnapshot | None:
        row = self._rows.get(run_id)
        return row if row is not None and row.organization_id == org_id else None

    def list(
        self, org_id: uuid.UUID, *, limit: int = 100, offset: int = 0
    ) -> list[AgentRunSnapshot]:
        rows = sorted(
            (row for row in self._rows.values() if row.organization_id == org_id),
            key=lambda row: (row.created_at, str(row.id)),
            reverse=True,
        )
        return rows[offset : offset + limit]

    def count_since(self, org_id: uuid.UUID, since: object) -> int:
        return sum(
            1
            for row in self._rows.values()
            if row.organization_id == org_id and row.created_at >= since  # type: ignore[operator]
        )


class FakeConversationRepository:
    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, ConversationSnapshot] = {}
        self._messages: dict[uuid.UUID, list[MessageSnapshot]] = {}

    def create(self, org_id: uuid.UUID, spec: ConversationCreate, *, at) -> ConversationSnapshot:
        snapshot = ConversationSnapshot(
            id=uuid.uuid4(),
            organization_id=org_id,
            user_id=spec.user_id,
            title=spec.title,
            created_at=at,
            updated_at=at,
        )
        self._rows[snapshot.id] = snapshot
        self._messages[snapshot.id] = []
        return snapshot

    def get(self, conversation_id: uuid.UUID, org_id: uuid.UUID) -> ConversationSnapshot | None:
        row = self._rows.get(conversation_id)
        return row if row is not None and row.organization_id == org_id else None

    def list(
        self, org_id: uuid.UUID, *, user_id=None, limit=100, offset=0
    ) -> list[ConversationSnapshot]:
        rows = [r for r in self._rows.values() if r.organization_id == org_id]
        rows.sort(key=lambda r: -r.created_at.timestamp())
        return rows[offset : offset + limit]

    def delete(self, conversation_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        row = self._rows.get(conversation_id)
        if row is None or row.organization_id != org_id:
            return False
        del self._rows[conversation_id]
        self._messages.pop(conversation_id, None)
        return True

    def touch(self, conversation_id: uuid.UUID, org_id: uuid.UUID, *, at) -> bool:
        row = self.get(conversation_id, org_id)
        if row is None:
            return False
        self._rows[conversation_id] = replace(row, updated_at=at)
        return True

    def add_message(
        self, org_id, conversation_id, *, role, content, run_id, citations, abstention, at
    ) -> MessageSnapshot:
        snapshot = MessageSnapshot(
            id=uuid.uuid4(),
            organization_id=org_id,
            conversation_id=conversation_id,
            role=role,
            content=content,
            run_id=run_id,
            citations=[dict(item) for item in citations],
            abstention=abstention,
            created_at=at,
        )
        self._messages.setdefault(conversation_id, []).append(snapshot)
        return snapshot

    def messages(self, org_id, conversation_id, *, limit=200) -> list[MessageSnapshot]:
        return self._messages.get(conversation_id, [])[:limit]


class FakeWorkspaceMemoryRepository:
    def __init__(self) -> None:
        self._rows: dict[tuple[uuid.UUID, str], WorkspaceMemorySnapshot] = {}

    def list(self, org_id: uuid.UUID) -> list[WorkspaceMemorySnapshot]:
        return sorted(
            (r for (org, _), r in self._rows.items() if org == org_id),
            key=lambda r: r.key,
        )

    def upsert(self, org_id, *, author_user_id, key, content, provenance, at):
        snapshot = WorkspaceMemorySnapshot(
            id=uuid.uuid4(),
            organization_id=org_id,
            author_user_id=author_user_id,
            key=key,
            content=content,
            provenance=provenance,
            created_at=at,
            updated_at=at,
        )
        self._rows[(org_id, key)] = snapshot
        return snapshot

    def delete(self, org_id: uuid.UUID, key: str) -> bool:
        return self._rows.pop((org_id, key), None) is not None


class ScriptedAnalystAgent:
    """Returns scripted AgentTurnResults; records the requests it saw."""

    agent_kind = "scripted"

    def __init__(self, results: list[AgentTurnResult] | None = None) -> None:
        self._results = list(results or [])
        self.requests: list[AgentTurnRequest] = []

    def queue(self, result: AgentTurnResult) -> None:
        self._results.append(result)

    async def answer(self, request: AgentTurnRequest) -> AgentTurnResult:
        self.requests.append(request)
        if self._results:
            return self._results.pop(0)
        return AgentTurnResult(
            text="scripted",
            status=RunStatus.SUCCEEDED.value,
            abstention=None,
            citations=({"entity_type": "product", "entity_id": "x", "label": "y"},),
            confidence=0.7,
            tool_calls=(),
            limitations="scripted",
        )


class FakeInspector:
    """A canned ``WebInspector``: an honest report, or a raisable error."""

    def __init__(self, report: dict[str, Any] | None = None, error: Exception | None = None):
        self.report = report or {
            "extractor_version": "web-jsonld-v1",
            "pages_fetched": 1,
            "capabilities": {"list_products": ["verified", "1 products"]},
            "samples": [{"title": "A"}],
        }
        self.error = error
        self.asked_urls: list[str | None] = []

    def inspect_detailed(self, request: Any) -> dict[str, Any]:
        self.asked_urls.append(request.source_url)
        if self.error is not None:
            raise self.error
        return self.report


class FakeSearchProvider:
    """A canned ``SearchProvider``: proposals out, or a domain error."""

    def __init__(
        self,
        proposals: list[CandidateProposal] | None = None,
        error: CompetitorError | None = None,
    ) -> None:
        self.name = "fake-search"
        self.proposals = proposals or []
        self.error = error
        self.asked: list[dict[str, Any]] = []

    def search(
        self,
        *,
        market: str | None,
        business_type: str | None,
        category_slugs: Sequence[str],
        query: str | None,
        limit: int,
    ) -> list[CandidateProposal]:
        self.asked.append(
            {
                "market": market,
                "business_type": business_type,
                "category_slugs": list(category_slugs),
                "query": query,
                "limit": limit,
            }
        )
        if self.error is not None:
            raise self.error
        return self.proposals[:limit]


# --- Phase 13: reports + monitoring center doubles ------------------------------


class FakeReportRepository:
    """In-memory drafts keyed by (org, id); idempotency lookups recorded."""

    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, ReportSnapshot] = {}
        self.deleted: list[uuid.UUID] = []

    def save(self, snapshot: ReportSnapshot) -> bool:
        self._rows[snapshot.id] = snapshot
        return True

    def get(self, report_id: uuid.UUID, org_id: uuid.UUID) -> ReportSnapshot | None:
        row = self._rows.get(report_id)
        return row if row is not None and row.organization_id == org_id else None

    def find_by_idempotency_key(self, org_id: uuid.UUID, key: str) -> ReportSnapshot | None:
        for row in self._rows.values():
            if row.organization_id == org_id and row.idempotency_key == key:
                return row
        return None

    def list(
        self,
        org_id: uuid.UUID,
        *,
        kind: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ReportSnapshot]:
        rows = [r for r in self._rows.values() if r.organization_id == org_id]
        if kind is not None:
            rows = [r for r in rows if r.kind == kind]
        rows.sort(key=lambda r: (r.created_at, r.id), reverse=True)
        return rows[offset : offset + limit]

    def delete(self, report_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        row = self._rows.get(report_id)
        if row is None or row.organization_id != org_id:
            return False
        del self._rows[report_id]
        self.deleted.append(report_id)
        return True


class FakeReportInputsProvider:
    """Canned inputs per kind (the composer's test seam)."""

    def __init__(
        self,
        *,
        snapshot: SnapshotInputs | None = None,
        prices: PriceInputs | None = None,
        competitors: CompetitorInputs | None = None,
        opportunities: OpportunityInputs | None = None,
    ) -> None:
        self._snapshot = snapshot
        self._prices = prices
        self._competitors = competitors
        self._opportunities = opportunities
        self.calls: list[str] = []

    def gather_snapshot(self, org_id: uuid.UUID) -> SnapshotInputs:
        self.calls.append("snapshot")
        return self._snapshot or SnapshotInputs(
            generated_at=datetime.now(UTC),
            categories=(),
            sources=(),
            competitors=(),
            open_alerts=(),
        )

    def gather_prices(self, org_id: uuid.UUID, *, category_slug: str | None) -> PriceInputs:
        self.calls.append("prices")
        return self._prices or PriceInputs(
            generated_at=datetime.now(UTC), category_slug=None, products=()
        )

    def gather_competitors(self, org_id: uuid.UUID) -> CompetitorInputs:
        self.calls.append("competitors")
        return self._competitors or CompetitorInputs(
            generated_at=datetime.now(UTC), competitors=(), sources=()
        )

    def gather_opportunities(self, org_id: uuid.UUID) -> OpportunityInputs:
        self.calls.append("opportunities")
        return self._opportunities or OpportunityInputs(
            generated_at=datetime.now(UTC), opportunities=()
        )


class FakeSourceCredentialRepository:
    """In-memory credential store for the authorized-API services (Phase 14)."""

    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, Any] = {}

    def upsert(self, credential: Any) -> None:
        self._rows[credential.source_id] = credential

    def get_by_source(self, source_id: uuid.UUID, org_id: uuid.UUID) -> Any | None:
        row = self._rows.get(source_id)
        return row if row is not None and row.organization_id == org_id else None

    def delete(self, source_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        row = self._rows.get(source_id)
        if row is None or row.organization_id != org_id:
            return False
        del self._rows[source_id]
        return True


class FakeWebhookEventRepository:
    """In-memory delivery log; add() enforces the (source_id, event id) rule."""

    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, Any] = {}

    def add(self, event: Any) -> bool:
        for row in self._rows.values():
            if (
                row.source_id == event.source_id
                and row.provider_event_id == event.provider_event_id
            ):
                return False
        self._rows[event.id] = event
        return True

    def find(self, source_id: uuid.UUID, provider_event_id: str, org_id: uuid.UUID) -> Any | None:
        for row in self._rows.values():
            if (
                row.source_id == source_id
                and row.provider_event_id == provider_event_id
                and row.organization_id == org_id
            ):
                return row
        return None

    def mark_processed(
        self, event_id: uuid.UUID, org_id: uuid.UUID, *, workflow_run_id: uuid.UUID, at: datetime
    ) -> None:
        row = self._rows.get(event_id)
        if row is not None:
            self._rows[event_id] = replace(
                row, workflow_run_id=workflow_run_id, status="accepted", processed_at=at
            )

    def list_for_org(self, org_id: uuid.UUID, *, limit: int = 50) -> list[Any]:
        rows = [r for r in self._rows.values() if r.organization_id == org_id]
        rows.sort(key=lambda r: r.received_at or datetime.now(UTC), reverse=True)
        return rows[:limit]

    def list_for_source(
        self, org_id: uuid.UUID, source_id: uuid.UUID, *, limit: int = 20
    ) -> list[Any]:
        rows = [
            r
            for r in self._rows.values()
            if r.organization_id == org_id and r.source_id == source_id
        ]
        rows.sort(key=lambda r: r.received_at or datetime.now(UTC), reverse=True)
        return rows[:limit]
