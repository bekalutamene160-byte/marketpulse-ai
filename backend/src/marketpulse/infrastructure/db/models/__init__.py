"""ORM models for the tenant foundation and authentication.

Importing this package imports every model module, registering them on ``Base`` so
that ``Base.metadata`` reflects the full schema for Alembic autogenerate and for the
offline DDL-compilation test. Keep this list in sync with the migrations.
"""

from __future__ import annotations

from marketpulse.infrastructure.db.models.alert import (
    AlertDeliveryORM,
    AlertORM,
    AlertRuleORM,
    NotificationPreferenceORM,
)
from marketpulse.infrastructure.db.models.analyst import (
    AgentRunORM,
    ConversationMessageORM,
    ConversationORM,
    WorkspaceMemoryORM,
)
from marketpulse.infrastructure.db.models.audit_event import AuditEventORM
from marketpulse.infrastructure.db.models.auth_session import AuthSessionORM
from marketpulse.infrastructure.db.models.category import CategoryDefinitionORM
from marketpulse.infrastructure.db.models.collection_run import CollectionRunORM
from marketpulse.infrastructure.db.models.collection_run_item import CollectionRunItemORM
from marketpulse.infrastructure.db.models.competitor import (
    CompetitorCategoryCoverageORM,
    CompetitorORM,
    DiscoveryRequestORM,
)
from marketpulse.infrastructure.db.models.evidence_item import EvidenceItemORM
from marketpulse.infrastructure.db.models.match import ProductMatchORM
from marketpulse.infrastructure.db.models.membership import MembershipORM
from marketpulse.infrastructure.db.models.opportunities import (
    OpportunityEvidenceORM,
    OpportunityORM,
    OpportunitySettingsORM,
)
from marketpulse.infrastructure.db.models.organization import OrganizationORM
from marketpulse.infrastructure.db.models.outbox_event import OutboxEventORM
from marketpulse.infrastructure.db.models.product import ProductORM
from marketpulse.infrastructure.db.models.product_listing import ProductListingORM
from marketpulse.infrastructure.db.models.product_observation import ProductObservationORM
from marketpulse.infrastructure.db.models.product_variant import ProductVariantORM
from marketpulse.infrastructure.db.models.reports import ReportORM
from marketpulse.infrastructure.db.models.scheduler_lease import SchedulerLeaseORM
from marketpulse.infrastructure.db.models.source import SourceORM
from marketpulse.infrastructure.db.models.source_capability import SourceCapabilityORM
from marketpulse.infrastructure.db.models.trends import (
    FeedbackItemORM,
    FeedbackThemeORM,
    TrendSignalORM,
)
from marketpulse.infrastructure.db.models.user import UserORM
from marketpulse.infrastructure.db.models.webhooks import SourceCredentialORM, WebhookEventORM
from marketpulse.infrastructure.db.models.workflow_run import WorkflowRunORM
from marketpulse.infrastructure.db.models.workflow_step import WorkflowStepORM
from marketpulse.infrastructure.db.models.workspace import WorkspaceORM

__all__ = [
    "AuditEventORM",
    "AuthSessionORM",
    "CategoryDefinitionORM",
    "CollectionRunItemORM",
    "CollectionRunORM",
    "EvidenceItemORM",
    "MembershipORM",
    "OrganizationORM",
    "ProductMatchORM",
    "AlertORM",
    "TrendSignalORM",
    "FeedbackItemORM",
    "FeedbackThemeORM",
    "OpportunityORM",
    "OpportunityEvidenceORM",
    "OpportunitySettingsORM",
    "AgentRunORM",
    "ConversationMessageORM",
    "ConversationORM",
    "WorkspaceMemoryORM",
    "AlertRuleORM",
    "AlertDeliveryORM",
    "NotificationPreferenceORM",
    "OutboxEventORM",
    "ProductListingORM",
    "ProductObservationORM",
    "ProductORM",
    "ProductVariantORM",
    "ReportORM",
    "SchedulerLeaseORM",
    "CompetitorCategoryCoverageORM",
    "CompetitorORM",
    "DiscoveryRequestORM",
    "SourceCredentialORM",
    "SourceORM",
    "WebhookEventORM",
    "SourceCapabilityORM",
    "UserORM",
    "WorkflowRunORM",
    "WorkflowStepORM",
    "WorkspaceORM",
]
