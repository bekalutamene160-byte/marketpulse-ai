"""Audit action vocabulary (blueprint 7.4 ``audit_events``, 16.3 structured logs).

An audit row records WHO did WHAT to WHICH entity, WHEN, under which request and
trace. Actions are a closed enum so retention queries and dashboards filter
reliably. Add a new action only in the same change that produces it, with a test.
"""

from __future__ import annotations

from enum import StrEnum


class AuditAction(StrEnum):
    ORGANIZATION_CREATED = "organization.created"
    WORKSPACE_CREATED = "workspace.created"
    MEMBERSHIP_ADDED = "membership.added"
    MEMBERSHIP_REMOVED = "membership.removed"
    MEMBERSHIP_ROLE_CHANGED = "membership.role_changed"
    USER_CREATED = "user.created"
    USER_DISABLED = "user.disabled"
    USER_REENABLED = "user.reenabled"
    CATEGORY_CREATED = "category.created"
    SOURCE_CREATED = "source.created"
    PRODUCT_CREATED = "product.created"
    PRODUCT_UPDATED = "product.updated"
    OBSERVATION_RECORDED = "observation.recorded"
    EVIDENCE_UPLOADED = "evidence.uploaded"
    IMPORT_COMPLETED = "import.completed"
    IMPORT_DUPLICATE_SKIPPED = "import.duplicate_skipped"
    WORKFLOW_ENQUEUED = "workflow.enqueued"
    WORKFLOW_DUPLICATE_SKIPPED = "workflow.duplicate_skipped"
    WORKFLOW_CANCELLED = "workflow.cancelled"
    WORKFLOW_SUCCEEDED = "workflow.succeeded"
    WORKFLOW_FAILED = "workflow.failed"
    # --- Phase 6 (website connector lifecycle) ---
    SOURCE_INSPECTED = "source.inspected"
    SOURCE_APPROVED = "source.approved"
    SOURCE_PAUSED = "source.paused"
    SOURCE_RESUMED = "source.resumed"
    SOURCE_SCHEDULE_UPDATED = "source.schedule_updated"
    WEB_COLLECTION_COMPLETED = "web.collection_completed"
    WEB_COLLECTION_FAILED = "web.collection_failed"
    # --- Phase 14 (authorized-API connections, §8.8/§15.6) ---
    SOURCE_CONNECTED = "source.connected"
    SOURCE_CREDENTIALS_ROTATED = "source.credentials_rotated"
    SOURCE_DISCONNECTED = "source.disconnected"
    API_RECONCILIATION_COMPLETED = "api.reconciliation_completed"
    # --- Phase 7 (competitor records, discovery, approval) ---
    COMPETITOR_CREATED = "competitor.created"
    COMPETITOR_UPDATED = "competitor.updated"
    COMPETITOR_VERIFIED = "competitor.verified"
    COMPETITOR_APPROVED = "competitor.approved"
    COMPETITOR_REJECTED = "competitor.rejected"
    COMPETITOR_PAUSED = "competitor.paused"
    COMPETITOR_RESUMED = "competitor.resumed"
    # --- Phase 10 (global trends + customer voice) ---
    TRENDS_INGESTED = "trends.ingested"
    FEEDBACK_INGESTED = "feedback.ingested"
    # --- Phase 15 (v9.2: owner-requested deletes) ---
    TREND_DELETED = "trend.deleted"
    FEEDBACK_DELETED = "feedback.deleted"
    ANALYST_CONVERSATION_DELETED = "analyst.conversation_deleted"
    # --- Phase 11 (opportunity engine) ---
    OPPORTUNITIES_REFRESHED = "opportunities.refreshed"
    OPPORTUNITY_STATUS_CHANGED = "opportunity.status_changed"
    OPPORTUNITY_SETTINGS_UPDATED = "opportunity.settings_updated"
    # --- Phase 12 (AI analyst) ---
    ANALYST_QUESTION_ASKED = "analyst.question_asked"
    ANALYST_TOOL_CALLED = "analyst.tool_called"
    ANALYST_TOOL_REFUSED = "analyst.tool_refused"
    ANALYST_MEMORY_CHANGED = "analyst.memory_changed"
    COMPETITOR_REMOVED = "competitor.removed"
    COMPETITOR_COVERAGE_RECORDED = "competitor.coverage_recorded"
    COMPETITOR_SCHEDULE_UPDATED = "competitor.schedule_updated"
    DISCOVERY_REQUESTED = "discovery.requested"
    DISCOVERY_COMPLETED = "discovery.completed"
    # --- Phase 8 (product matching + price intelligence) ---
    MATCH_PROPOSED = "match.proposed"
    MATCH_CONFIRMED = "match.confirmed"
    MATCH_REJECTED = "match.rejected"
    # --- Phase 13 (reports, monitoring center, operational polish) ---
    REPORT_GENERATED = "report.generated"
    REPORT_DELETED = "report.deleted"
    WORKFLOW_REPLAYED = "workflow.replayed"
