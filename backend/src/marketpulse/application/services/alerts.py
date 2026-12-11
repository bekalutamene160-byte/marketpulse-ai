"""The alerting use cases (Phase 9, blueprint §12 + FR-080..084).

The service behind the §12.1 lifecycle: evaluate → dedupe/cooldown → persist →
preference gate → deliver. Its rules:

1. **Exactly one alert per fact** (exit gate): every evaluator builds a
   DETERMINISTIC dedupe key (domain/alerts.py); ``create`` returns False when
   the (org, dedupe_key) unique index already holds it — re-running anything
   is a no-op, never a duplicate.
2. **Cool-down per (rule, entity)** (§12.4): the first occurrence always
   fires; repeats inside the rule's cool-down window are suppressed (and the
   suppression is counted, not hidden).
3. **A source failure is a HEALTH alert** (exit gate): the evaluators are
   explicit kinds — a failed collection can never produce a price-change
   alert, and its evidence says so in plain language.
4. **The in-app record is unconditional; EMAIL is gated** (§12.4/ADR-012):
   the alert row always exists; the email delivery row is created only when
   the user's preferences allow it, and the SEND records every attempt —
   queued is never reported as delivered, and an unconfigured provider is an
   honest SKIPPED attempt (FR-084).
5. **Evidence is the §12.3 contract**: before/after, source, observation ids,
   confidence, freshness, why-fired, and a next action LABELLED a suggestion.
6. **Noise caps** (§12.4): one evaluation emits at most ``_DIGEST_THRESHOLD``
   individual alerts; the overflow becomes ONE digest alert so a single sync
   revealing many changes cannot flood the center.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from marketpulse.application.ports.alerts import (
    AlertRepository,
    AlertRuleRepository,
    AlertSnapshot,
    DeliveryRepository,
    DeliverySnapshot,
    EmailSender,
    NotificationContext,
    PreferenceRepository,
    PreferenceSnapshot,
    RecipientReader,
    RuleSnapshot,
    UnconfiguredEmailSender,
    default_preference,
)
from marketpulse.application.services.price_intelligence import PriceIntelligenceService
from marketpulse.core.clock import Clock
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.alerts import (
    ALERT_INVALID_TRANSITION,
    ALERT_NOT_FOUND,
    AlertError,
    AlertKind,
    AlertRule,
    AlertStatus,
    DeliveryChannel,
    DeliveryStatus,
    QuietHours,
    Severity,
    dedupe_key_customer_source_change,
    dedupe_key_match_review,
    dedupe_key_new_listing,
    dedupe_key_price_change,
    dedupe_key_source_health,
    email_allowed,
    price_change_crosses_threshold,
    within_cooldown,
)
from marketpulse.domain.price_intelligence import PricePoint, detect_changes

#: §12.4: one sync revealing many changes becomes individual alerts up to the
#: cap, then ONE digest alert for the overflow.
_DIGEST_THRESHOLD = 20
#: The digest alert itself does not recursively digest.
_MAX_CHANGES_PER_EVALUATION = 200


def _from_domain(exc: AlertError) -> AppError:
    status = 409 if exc.error_code == ALERT_INVALID_TRANSITION else 422
    return AppError(
        ErrorCode.VALIDATION_ERROR,
        exc.message,
        status_code=status,
        diagnostic=exc.error_code,
    )


class AlertService:
    """Evaluate / dedupe / persist / gate — the §12.1 pipeline's brain."""

    def __init__(
        self,
        *,
        alerts: AlertRepository,
        rules: AlertRuleRepository,
        deliveries: DeliveryRepository,
        prefs: PreferenceRepository,
        clock: Clock,
    ) -> None:
        self._alerts = alerts
        self._rules = rules
        self._deliveries = deliveries
        self._prefs = prefs
        self._clock = clock

    # --- rule bookkeeping (FR-082) -------------------------------------------

    def ensure_rules(self, ctx: TenantContext) -> list[RuleSnapshot]:
        """The default rule set, ensured on first use (never re-created)."""
        defaults = [
            RuleSnapshot(
                id=uuid.uuid4(),
                organization_id=ctx.organization_id,
                rule_type=rule.rule_type,
                severity=rule.severity,
                threshold_pct=rule.threshold_pct,
                cooldown_minutes=rule.cooldown_minutes,
                enabled=True,
            )
            for rule in _default_rules_for(ctx)
        ]
        self._rules.ensure_defaults(ctx.organization_id, defaults)
        return self._rules.list(ctx.organization_id)

    def list_rules(self, ctx: TenantContext) -> list[RuleSnapshot]:
        return self.ensure_rules(ctx)

    def update_rule(
        self,
        ctx: TenantContext,
        rule_id: uuid.UUID,
        *,
        severity: str | None = None,
        threshold_pct: Decimal | None = None,
        cooldown_minutes: int | None = None,
        enabled: bool | None = None,
    ) -> RuleSnapshot:
        """FR-082 tuning with validated vocabulary."""
        if severity is not None and severity not in {s.value for s in Severity}:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Unknown severity {severity!r}.",
                status_code=422,
                diagnostic="ALERT_INVALID_SEVERITY",
            )
        if cooldown_minutes is not None and cooldown_minutes < 0:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "A cool-down cannot be negative.",
                status_code=422,
                diagnostic="ALERT_INVALID_COOLDOWN",
            )
        rules_before = self._rules.list(ctx.organization_id)
        if all(r.id != rule_id for r in rules_before):
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The rule does not exist for this organization.",
                status_code=404,
                diagnostic=f"ALERT_RULE_NOT_FOUND: {rule_id}",
            )
        return self._rules.update(
            rule_id,
            ctx.organization_id,
            severity=severity,
            threshold_pct=threshold_pct,
            cooldown_minutes=cooldown_minutes,
            enabled=enabled,
        )

    # --- the emit core (dedupe + cooldown + preference gate) -------------------

    def _emit(
        self,
        ctx: TenantContext,
        rule: RuleSnapshot,
        notification: NotificationContext,
    ) -> dict[str, Any]:
        now = self._clock.utcnow()
        existing = self._alerts.find_by_dedupe(ctx.organization_id, notification.dedupe_key)
        if existing is not None:
            return {"alert": existing, "created": False, "suppressed": None}
        if not rule.enabled:
            return {"alert": None, "created": False, "suppressed": "rule disabled"}
        if notification.entity_id is not None and within_cooldown(
            self._alerts.last_fired_for_entity(
                ctx.organization_id, rule.rule_type, notification.entity_id
            ),
            now,
            rule.cooldown_minutes,
        ):
            return {"alert": None, "created": False, "suppressed": "cool-down window"}
        snapshot = AlertSnapshot(
            id=uuid.uuid4(),
            organization_id=ctx.organization_id,
            rule_id=rule.id,
            rule_type=rule.rule_type,
            severity=notification.severity or rule.severity,
            entity_type=notification.entity_type,
            entity_id=notification.entity_id,
            title=notification.title,
            summary=notification.summary,
            evidence=dict(notification.evidence),
            dedupe_key=notification.dedupe_key,
            status=AlertStatus.UNREAD.value,
            created_at=now,
            read_at=None,
            acknowledged_at=None,
            resolved_at=None,
        )
        inserted = self._alerts.create(snapshot)
        if not inserted:
            stored = self._alerts.find_by_dedupe(ctx.organization_id, notification.dedupe_key)
            return {"alert": stored, "created": False, "suppressed": None}
        # the in-app record exists; the EMAIL gate is the user's preferences
        self._queue_email_if_allowed(ctx, snapshot)
        return {"alert": snapshot, "created": True, "suppressed": None}

    def _queue_email_if_allowed(self, ctx: TenantContext, alert: AlertSnapshot) -> None:
        now = self._clock.utcnow()
        prefs = self._prefs.get(ctx.organization_id, ctx.user_id) if ctx.user_id else None
        if prefs is None:
            prefs = default_preference(ctx.organization_id, ctx.user_id or uuid.uuid4())
        quiet = (
            QuietHours(start=prefs.quiet_start, end=prefs.quiet_end)
            if prefs.quiet_start is not None and prefs.quiet_end is not None
            else None
        )
        allowed, reason = email_allowed(
            preferences_enabled=prefs.email_enabled,
            minimum_severity=prefs.minimum_severity,
            severity=alert.severity,
            muted_rule_types=frozenset(prefs.muted_rule_types),
            rule_type=alert.rule_type,
            quiet=quiet,
            now=now,
        )
        if not allowed:
            return  # honest: no delivery row, no pretend delivery
        self._deliveries.create(
            DeliverySnapshot(
                id=uuid.uuid4(),
                organization_id=ctx.organization_id,
                alert_id=alert.id,
                channel=DeliveryChannel.EMAIL.value,
                status=DeliveryStatus.PENDING.value,
                attempts=0,
                last_attempt_at=None,
                last_error=None,
                provider_ref=None,
            )
        )

    # --- 1) price changes (§12.2, reusing the Phase 8 projection) --------------

    def evaluate_price_changes_for_product(
        self,
        ctx: TenantContext,
        product_id: uuid.UUID,
        price_service: PriceIntelligenceService,
    ) -> dict[str, Any]:
        """Competitor price movements beyond the rule's threshold (§12.2).

        Only the COMPETITOR side fires alerts: the customer's own price moves
        are their own actions, not market news. Changes come from the SAME
        deterministic projection the history endpoint shows — an alert and its
        evidence are always reproducible.
        """
        rules = {r.rule_type: r for r in self.ensure_rules(ctx)}
        rule = rules.get(AlertKind.PRICE_CHANGE.value)
        if rule is None:  # unrepresentable: ensure_rules always creates it
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "The price-change rule vanished mid-transaction.",
                status_code=500,
            )
        comparable = price_service.comparable_set(ctx, product_id)
        if not comparable["buckets"]:
            return {
                "product_id": str(product_id),
                "created": 0,
                "suppressed": 0,
                "digest": None,
                # v9.4.3 fix: the response model requires this key; omitting it
                # 500-ed the on-demand evaluation for products with no comparable
                # competitor data yet (caught by the E2E journey).
                "digest_overflow": 0,
                "changes_seen": 0,
            }
        created = 0
        suppressed = 0
        changes_seen = 0
        digest_overflow = 0
        for bucket in comparable["buckets"]:
            outcome = price_service.history(
                ctx,
                product_id,
                currency=bucket.currency,
                variant=bucket.variant_key,
            )
            competitor_changes = detect_changes(outcome["competitor_series"])
            changes_seen += len(competitor_changes)
            for change in competitor_changes[:_MAX_CHANGES_PER_EVALUATION]:
                if not price_change_crosses_threshold(
                    change.before, change.after, rule.threshold_pct
                ):
                    continue
                after_point = _point_by_observation(
                    outcome["competitor_series"], change.after_observation_id
                )
                evidence = {
                    "before": str(change.before),
                    "after": str(change.after),
                    "currency": change.currency,
                    "variant_key": change.variant_key,
                    "absolute_delta": str(change.absolute_delta),
                    "percent_delta": (
                        str(change.percent_delta) if change.percent_delta is not None else None
                    ),
                    "detected_at": change.detected_at.isoformat(),
                    "before_observation_id": change.before_observation_id,
                    "after_observation_id": change.after_observation_id,
                    "source_id": change.source_id,
                    "source_name": after_point.source_name if after_point else None,
                    "source_url": after_point.source_url if after_point else None,
                    "listing_id": after_point.listing_id if after_point else None,
                    "confidence": change.confidence.value,
                    "extractor_version": change.extractor_version,
                    "freshness": "fresh",
                    "why_fired": (
                        f"rule price_change at {rule.threshold_pct}% threshold"
                        if rule.threshold_pct
                        else "rule price_change (no threshold configured)"
                    ),
                    "suggestion": (
                        "Suggestion: verify the competitor page and consider a "
                        "repricing review. This is a suggestion, not a fact."
                    ),
                }
                percent = (
                    f" ({change.percent_delta:.1f}%)" if change.percent_delta is not None else ""
                )
                notification = NotificationContext(
                    rule_type=rule.rule_type,
                    severity=rule.severity,
                    entity_type="product",
                    entity_id=product_id,
                    title=(
                        f"Competitor price moved: {change.before} → {change.after} "
                        f"{change.currency}{percent}"
                    ),
                    summary=(
                        "A matched competitor listing changed price beyond the "
                        f"configured threshold ({change.before} → {change.after} "
                        f"{change.currency}{percent})."
                    ),
                    evidence=evidence,
                    dedupe_key=dedupe_key_price_change(change.after_observation_id),
                )
                if created >= _DIGEST_THRESHOLD:
                    # §12.4 flood control: past the cap the change is still
                    # counted, but it no longer spawns its own alert — one
                    # digest below summarizes the overflow honestly.
                    digest_overflow += 1
                    continue
                outcome_row = self._emit(ctx, rule, notification)
                if outcome_row["created"]:
                    created += 1
                elif outcome_row["suppressed"] is not None:
                    suppressed += 1
        if digest_overflow > 0:
            digest = NotificationContext(
                rule_type=rule.rule_type,
                severity=rule.severity,
                entity_type="product",
                entity_id=product_id,
                title=f"{digest_overflow} more competitor price changes",
                summary=(
                    f"{digest_overflow} additional price change(s) beyond the "
                    f"{_DIGEST_THRESHOLD}-alert digest threshold were observed "
                    "for this product — see the price history for details."
                ),
                evidence={
                    "overflow_count": digest_overflow,
                    "digest_threshold": _DIGEST_THRESHOLD,
                    "why_fired": "a single evaluation revealed many changes",
                    "suggestion": (
                        "Suggestion: open the Price Intelligence history for the "
                        "full picture. This is a suggestion, not a fact."
                    ),
                },
                dedupe_key=f"price_change_digest:{product_id}:{digest_overflow}",
            )
            self._emit(ctx, rule, digest)
        return {
            "product_id": str(product_id),
            "created": created,
            "suppressed": suppressed,
            "digest_overflow": digest_overflow,
            "changes_seen": changes_seen,
        }

    # --- 1b) customer source data changed (Phase 14, §12.2) --------------------

    def evaluate_customer_source_changes_for_product(
        self,
        ctx: TenantContext,
        product_id: uuid.UUID,
        price_service: PriceIntelligenceService,
        *,
        currency: str,
        variant: str | None = None,
    ) -> dict[str, Any]:
        """§12.2's "Customer source data changed": the owner's OWN catalogue
        moved through an authorized connection (Phase 14).

        The demo store's price change lands as a new observation; THIS turns
        the detected change into exactly ONE alert — the dedupe key is the
        after-observation id (the same one-per-price-fact identity as the
        competitor rule), DB-guaranteed by the (organization_id, dedupe_key)
        unique index. Re-evaluations and redeliveries are no-ops.

        ``variant`` defaults to the product's CURRENT deterministic variant key
        (``PriceIntelligenceService.history``), so a webhook reconciliation
        evaluates exactly the series it just extended — never a mixture.
        """
        rules = {r.rule_type: r for r in self.ensure_rules(ctx)}
        rule = rules.get(AlertKind.CUSTOMER_SOURCE_CHANGE.value)
        if rule is None:  # unrepresentable: ensure_rules always creates it
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "The customer-source-change rule vanished mid-transaction.",
                status_code=500,
            )
        outcome = price_service.history(ctx, product_id, currency=currency, variant=variant)
        # history() returns a DIFFERENT shape when the bucket is empty (a "series"
        # list + a note instead of per-source series) — read it defensively.
        customer_series = outcome.get("customer_series") or []
        customer_changes = detect_changes(customer_series)
        created = 0
        suppressed = 0
        digest_overflow = 0
        for change in customer_changes[:_MAX_CHANGES_PER_EVALUATION]:
            after_point = _point_by_observation(
                outcome["customer_series"], change.after_observation_id
            )
            evidence = {
                "kind": "customer_source_data_changed",
                "before": str(change.before),
                "after": str(change.after),
                "currency": change.currency,
                "variant_key": change.variant_key,
                "absolute_delta": str(change.absolute_delta),
                "percent_delta": (
                    str(change.percent_delta) if change.percent_delta is not None else None
                ),
                "detected_at": change.detected_at.isoformat(),
                "before_observation_id": change.before_observation_id,
                "after_observation_id": change.after_observation_id,
                "source_id": change.source_id,
                "source_name": after_point.source_name if after_point else None,
                "source_url": after_point.source_url if after_point else None,
                "listing_id": after_point.listing_id if after_point else None,
                "confidence": change.confidence.value,
                "extractor_version": change.extractor_version,
                "freshness": "fresh",
                "why_fired": (
                    "rule customer_source_change (the owner's own catalogue "
                    "changed via a connected source)"
                ),
                "suggestion": (
                    "Suggestion: confirm this price change was intended and review "
                    "the dashboard history. This is a suggestion, not a fact."
                ),
            }
            percent = f" ({change.percent_delta:.1f}%)" if change.percent_delta is not None else ""
            notification = NotificationContext(
                rule_type=rule.rule_type,
                severity=rule.severity,
                entity_type="product",
                entity_id=product_id,
                title=(
                    f"Your catalogue changed: {change.before} → {change.after} "
                    f"{change.currency}{percent}"
                ),
                summary=(
                    "A connected source recorded a price change for this product "
                    f"({change.before} → {change.after} {change.currency}{percent}). "
                    "The previous price is retained in history."
                ),
                evidence=evidence,
                dedupe_key=dedupe_key_customer_source_change(change.after_observation_id),
            )
            if created >= _DIGEST_THRESHOLD:
                digest_overflow += 1  # §12.4 flood control, same as the competitor rule
                continue
            outcome_row = self._emit(ctx, rule, notification)
            if outcome_row["created"]:
                created += 1
            elif outcome_row["suppressed"] is not None:
                suppressed += 1
        if digest_overflow > 0:
            digest = NotificationContext(
                rule_type=rule.rule_type,
                severity=rule.severity,
                entity_type="product",
                entity_id=product_id,
                title=f"{digest_overflow} more catalogue changes",
                summary=(
                    f"{digest_overflow} additional catalogue change(s) beyond the "
                    f"{_DIGEST_THRESHOLD}-alert digest threshold were observed "
                    "for this product — see the price history for details."
                ),
                evidence={
                    "overflow_count": digest_overflow,
                    "digest_threshold": _DIGEST_THRESHOLD,
                    "why_fired": "a single evaluation revealed many changes",
                    "suggestion": (
                        "Suggestion: open the Price Intelligence history for the "
                        "full picture. This is a suggestion, not a fact."
                    ),
                },
                dedupe_key=f"customer_source_change_digest:{product_id}:{digest_overflow}",
            )
            self._emit(ctx, rule, digest)
        return {
            "product_id": str(product_id),
            "created": created,
            "suppressed": suppressed,
            "digest_overflow": digest_overflow,
            "changes_seen": len(customer_changes),
        }

    # --- 2) source health (exit gate: failures are NOT market changes) ---------

    def evaluate_source_failure(
        self,
        ctx: TenantContext,
        *,
        source_id: uuid.UUID,
        source_name: str,
        run_id: uuid.UUID,
        error_code: str,
        source_url: str | None = None,
        error_message: str | None = None,
    ) -> dict[str, Any]:
        """One failed collection → exactly one HEALTH alert (per run)."""
        rules = {r.rule_type: r for r in self.ensure_rules(ctx)}
        rule = rules.get(AlertKind.SOURCE_HEALTH.value)
        if rule is None:  # unrepresentable: ensure_rules always creates it
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "The source-health rule vanished mid-transaction.",
                status_code=500,
            )
        evidence = {
            "source_id": str(source_id),
            "source_name": source_name,
            "source_url": source_url,
            "run_id": str(run_id),
            "error_code": error_code,
            "error_message": error_message,
            "freshness": "failed",
            "why_fired": "the website collection failed; this is a SOURCE issue",
            "suggestion": (
                "Suggestion: check the source's site and capability report. This "
                "is a suggestion, not a fact."
            ),
        }
        notification = NotificationContext(
            rule_type=rule.rule_type,
            severity=rule.severity,
            entity_type="source",
            entity_id=source_id,
            title=f"Collection failed for {source_name}",
            summary=(
                f"The website collection for {source_name} failed ({error_code}). "
                "This is a source problem, NOT a market change — no price was "
                "recorded from this attempt."
            ),
            evidence=evidence,
            dedupe_key=dedupe_key_source_health(str(source_id), str(run_id)),
        )
        outcome_row = self._emit(ctx, rule, notification)
        return {
            "source_id": str(source_id),
            "created": 1 if outcome_row["created"] else 0,
            "suppressed": outcome_row["suppressed"],
        }

    # --- 3) new competitor listings (§12.2) --------------------------------------

    def evaluate_new_listings(
        self,
        ctx: TenantContext,
        *,
        source_name: str,
        listings: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """New listings from a competitor source → one INFO alert each.

        ``listings`` items carry listing_id/title/listing_url/product_id; the
        caller bounds the list (the worker passes the run's fresh listings).
        """
        rules = {r.rule_type: r for r in self.ensure_rules(ctx)}
        rule = rules.get(AlertKind.NEW_COMPETITOR_LISTING.value)
        if rule is None:  # unrepresentable: ensure_rules always creates it
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "The new-listing rule vanished mid-transaction.",
                status_code=500,
            )
        created = 0
        suppressed = 0
        for listing in listings:
            listing_id = str(listing["listing_id"])
            title = str(listing.get("title") or "Untitled listing")
            notification = NotificationContext(
                rule_type=rule.rule_type,
                severity=rule.severity,
                entity_type="product",
                entity_id=listing.get("product_id"),
                title=f"New listing at {source_name}: {title}",
                summary=f"{source_name} added a new catalogue listing: {title}.",
                evidence={
                    "source_name": source_name,
                    "listing_id": listing_id,
                    "listing_url": listing.get("listing_url"),
                    "title": title,
                    "why_fired": "a new competitor product listing appeared",
                    "suggestion": (
                        "Suggestion: run match proposal for this listing to link "
                        "it to your catalogue. This is a suggestion, not a fact."
                    ),
                },
                dedupe_key=dedupe_key_new_listing(listing_id),
            )
            outcome_row = self._emit(ctx, rule, notification)
            if outcome_row["created"]:
                created += 1
            elif outcome_row["suppressed"] is not None:
                suppressed += 1
        return {"created": created, "suppressed": suppressed}

    # --- 4) matches needing review (§12.2 + Phase 8's queue) ------------------

    def evaluate_match_review(
        self, ctx: TenantContext, pending_matches: list[Any]
    ) -> dict[str, Any]:
        """Pending match proposals older than a moment → one MEDIUM alert each.

        The caller passes the review-queue snapshots (already bounded to 100).
        """
        rules = {r.rule_type: r for r in self.ensure_rules(ctx)}
        rule = rules.get(AlertKind.MATCH_NEEDS_REVIEW.value)
        if rule is None:  # unrepresentable: ensure_rules always creates it
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "The match-review rule vanished mid-transaction.",
                status_code=500,
            )
        created = 0
        suppressed = 0
        for match in pending_matches:
            notification = NotificationContext(
                rule_type=rule.rule_type,
                severity=rule.severity,
                entity_type="product_match",
                entity_id=match.id,
                title="A product match needs your review",
                summary=(
                    f"An ambiguous {match.match_type} match (score {match.score}) "
                    "is waiting in the review queue."
                ),
                evidence={
                    "match_id": str(match.id),
                    "listing_id": str(match.listing_id),
                    "product_id": str(match.product_id),
                    "match_type": match.match_type,
                    "score": str(match.score),
                    "conflicts": list(match.conflicts),
                    "why_fired": "an ambiguous match waits for a human decision",
                    "suggestion": (
                        "Suggestion: open the Price Intelligence review queue. "
                        "This is a suggestion, not a fact."
                    ),
                },
                dedupe_key=dedupe_key_match_review(str(match.id)),
            )
            outcome_row = self._emit(ctx, rule, notification)
            if outcome_row["created"]:
                created += 1
            elif outcome_row["suppressed"] is not None:
                suppressed += 1
        return {"created": created, "suppressed": suppressed}

    # --- 5) the notification center reads (FR-080/081) ---------------------------

    def list_notifications(
        self,
        ctx: TenantContext,
        *,
        status: str | None = None,
        rule_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[AlertSnapshot]:
        return self._alerts.list(
            ctx.organization_id, status=status, rule_type=rule_type, limit=limit, offset=offset
        )

    def unread_count(self, ctx: TenantContext) -> int:
        return self._alerts.unread_count(ctx.organization_id)

    def mark_read(self, ctx: TenantContext, alert_id: uuid.UUID) -> AlertSnapshot:
        return self._transition(ctx, alert_id, AlertStatus.READ)

    def acknowledge(self, ctx: TenantContext, alert_id: uuid.UUID) -> AlertSnapshot:
        return self._transition(ctx, alert_id, AlertStatus.ACKNOWLEDGED)

    def resolve(self, ctx: TenantContext, alert_id: uuid.UUID) -> AlertSnapshot:
        return self._transition(ctx, alert_id, AlertStatus.RESOLVED)

    def _transition(
        self, ctx: TenantContext, alert_id: uuid.UUID, status: AlertStatus
    ) -> AlertSnapshot:
        snapshot = self._alerts.get(alert_id, ctx.organization_id)
        if snapshot is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The notification does not exist for this organization.",
                status_code=404,
                diagnostic=f"{ALERT_NOT_FOUND}: {alert_id}",
            )
        if snapshot.status == AlertStatus.RESOLVED.value:
            raise AppError(
                ErrorCode.CONFLICT,
                "A resolved notification cannot change state again.",
                status_code=409,
                diagnostic=ALERT_INVALID_TRANSITION,
            )
        now = self._clock.utcnow()
        self._alerts.set_status(alert_id, ctx.organization_id, status=status.value, at=now)
        stored = self._alerts.get(alert_id, ctx.organization_id)
        if stored is None:  # unrepresentable: just updated in this transaction
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "The notification vanished mid-transaction.",
                status_code=500,
            )
        return stored

    # --- 6) preferences (FR-082) ----------------------------------------------

    def get_preferences(self, ctx: TenantContext) -> PreferenceSnapshot:
        if ctx.user_id is None:  # authenticated routes always have a user
            raise AppError(ErrorCode.UNAUTHORIZED, "No authenticated user.", status_code=401)
        prefs = self._prefs.get(ctx.organization_id, ctx.user_id)
        if prefs is None:
            prefs = default_preference(ctx.organization_id, ctx.user_id)
            return self._prefs.upsert(prefs)
        return prefs

    def update_preferences(self, ctx: TenantContext, **changes: Any) -> PreferenceSnapshot:
        current = self.get_preferences(ctx)
        if changes.get("minimum_severity") is not None and changes["minimum_severity"] not in {
            s.value for s in Severity
        }:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Unknown severity {changes['minimum_severity']!r}.",
                status_code=422,
                diagnostic="ALERT_INVALID_SEVERITY",
            )
        muted = changes.get("muted_rule_types")
        if muted is not None:
            known = {k.value for k in AlertKind}
            unknown = [m for m in muted if m not in known]
            if unknown:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Unknown rule type(s): {', '.join(sorted(unknown))}.",
                    status_code=422,
                    diagnostic="ALERT_INVALID_RULE_TYPE",
                )
        updated = PreferenceSnapshot(
            id=current.id,
            organization_id=current.organization_id,
            user_id=current.user_id,
            email_enabled=(
                bool(changes["email_enabled"])
                if changes.get("email_enabled") is not None
                else current.email_enabled
            ),
            quiet_start=changes.get("quiet_start", current.quiet_start),
            quiet_end=changes.get("quiet_end", current.quiet_end),
            minimum_severity=(
                changes["minimum_severity"]
                if changes.get("minimum_severity") is not None
                else current.minimum_severity
            ),
            muted_rule_types=(frozenset(muted) if muted is not None else current.muted_rule_types),
        )
        return self._prefs.upsert(updated)


class DeliveryService:
    """The §12.5 send path: outbox row → provider → RECORDED attempt (FR-084)."""

    def __init__(
        self,
        *,
        alerts: AlertRepository,
        deliveries: DeliveryRepository,
        prefs: PreferenceRepository,
        recipients: RecipientReader,
        email: EmailSender | None,
        clock: Clock,
    ) -> None:
        self._alerts = alerts
        self._deliveries = deliveries
        self._prefs = prefs
        self._recipients = recipients
        self._email = email if email is not None else UnconfiguredEmailSender()
        self._clock = clock

    def deliver_one(self, ctx: TenantContext, delivery_id: uuid.UUID) -> DeliverySnapshot:
        """One delivery attempt, honestly recorded (queued ≠ sent)."""
        target = self._deliveries_by_id(ctx, delivery_id)
        alert = self._alerts.get(target.alert_id, ctx.organization_id)
        if alert is None:  # unrepresentable: the delivery references its alert
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "The delivery's alert vanished mid-transaction.",
                status_code=500,
            )
        now = self._clock.utcnow()
        recipient = (
            self._recipients.email_for_user(ctx.organization_id, ctx.user_id)
            if ctx.user_id is not None
            else None
        )
        if recipient is None:
            self._deliveries.record_attempt(
                delivery_id,
                ctx.organization_id,
                status=DeliveryStatus.SKIPPED.value,
                at=now,
                error="no recipient email for this user",
            )
            return self._deliveries_by_id(ctx, delivery_id)
        subject = f"[MarketPulse AI] {alert.title}"
        body = _render_email(alert)
        try:
            provider_ref = self._email.send(to_email=recipient, subject=subject, body=body)
        except AlertError as exc:
            self._deliveries.record_attempt(
                delivery_id,
                ctx.organization_id,
                status=DeliveryStatus.SKIPPED.value,
                at=now,
                error=f"{exc.error_code}: {exc.message}",
            )
            return self._deliveries_by_id(ctx, delivery_id)
        except Exception as exc:  # provider failure: recorded, never swallowed
            self._deliveries.record_attempt(
                delivery_id,
                ctx.organization_id,
                status=DeliveryStatus.FAILED.value,
                at=now,
                error=f"{exc.__class__.__name__}",
            )
            return self._deliveries_by_id(ctx, delivery_id)
        self._deliveries.record_attempt(
            delivery_id,
            ctx.organization_id,
            status=DeliveryStatus.SENT.value,
            at=now,
            provider_ref=provider_ref,
        )
        return self._deliveries_by_id(ctx, delivery_id)

    def _deliveries_by_id(self, ctx: TenantContext, delivery_id: uuid.UUID) -> DeliverySnapshot:
        rows = [row for row in self._deliveries_for_org(ctx) if row.id == delivery_id]
        if not rows:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The delivery does not exist for this organization.",
                status_code=404,
                diagnostic="ALERT_DELIVERY_NOT_FOUND",
            )
        return rows[0]

    def _deliveries_for_org(self, ctx: TenantContext) -> list[DeliverySnapshot]:
        # the port's read is by target; a list read keeps the API simple
        return self._deliveries.list_for_organization(ctx.organization_id, limit=200)

    def deliver_pending(self, ctx: TenantContext) -> dict[str, int]:
        """All PENDING deliveries of the org (bounded); each attempt recorded."""
        pending = [
            row
            for row in self._deliveries_for_org(ctx)
            if row.status == DeliveryStatus.PENDING.value
        ]
        sent = 0
        skipped = 0
        failed = 0
        for row in pending[:50]:
            outcome = self.deliver_one(ctx, row.id)
            if outcome.status == DeliveryStatus.SENT.value:
                sent += 1
            elif outcome.status == DeliveryStatus.FAILED.value:
                failed += 1
            else:
                skipped += 1
        return {"sent": sent, "skipped": skipped, "failed": failed, "pending_seen": len(pending)}


def _point_by_observation(series: list[PricePoint], observation_id: str) -> PricePoint | None:
    for point in series:
        if point.observation_id == observation_id:
            return point
    return None


def _render_email(alert: AlertSnapshot) -> str:
    """The §12.3 plain-language email body (evidence + labelled suggestion)."""
    lines = [alert.title, "", alert.summary, ""]
    evidence = alert.evidence
    for key in ("before", "after", "currency", "source_name", "confidence", "why_fired"):
        if evidence.get(key) is not None:
            lines.append(f"{key.replace('_', ' ')}: {evidence[key]}")
    suggestion = evidence.get("suggestion")
    if suggestion:
        lines += ["", str(suggestion)]
    return "\n".join(lines)


def _default_rules_for(ctx: TenantContext) -> list[AlertRule]:
    from marketpulse.domain.alerts import default_rules

    return list(default_rules())
