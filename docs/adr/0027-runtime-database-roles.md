# ADR-0027: Dedicated NOBYPASSRLS runtime roles for provisioning and webhooks

- Status: Accepted in v9.3.1; database execution and live integration verification pending.
- Date: 2026-12-01
- Supersedes: the owner-role runtime use implied by the original ADR-0023 provisioning design.

## Context

The API previously used the direct project-owner connection for signup and for pre-tenant
webhook lookup. Separating the ordinary `marketpulse_app` role from the owner was not enough:
a compromised API process could still use the owner credential through these two paths.

## Decision

Production/staging use three distinct NOBYPASSRLS runtime roles:

1. `marketpulse_app`: ordinary tenant-scoped API and worker work, using existing tenant RLS.
2. `marketpulse_provisioner`: signup only. It receives SELECT/INSERT on the identity and
   tenant bootstrap tables and a role-specific policy on organizations, memberships,
   workspaces and audit events. It has no access to catalogue, source credentials, evidence,
   observations, reports or Analyst data.
3. `marketpulse_webhook`: pre-tenant verification only. It receives column-level SELECT on
   `sources(id, organization_id, source_type, status)` and
   `source_credentials(source_id, encrypted_payload)`, plus role-specific SELECT policies.
   It cannot insert or update records.

The database owner/direct connection is reserved for migrations and role bootstrap. The
API process does not use it in staging/production. Migration 0015 creates the policies and
grants; `scripts/db/bootstrap_runtime_roles.py` creates the two dedicated roles before the
migration is applied.

Local/test keeps a compatibility fallback to the direct URL to avoid silently breaking the
existing one-command developer setup. This fallback is not permitted in staging/production;
settings validation requires the two runtime-role URLs and verifies the exact role names.

## Consequences

- Production deployment must configure three separate runtime URLs and keep the owner URL
  only in the migration/bootstrap job.
- Role bootstrap and migration 0015 must be tested against a disposable PostgreSQL database
  before production rollout.
- Signup and webhook integration tests must run with the restricted roles, not the owner.
- Role rotation is independent; secrets must be stored in the deployment secret manager.
