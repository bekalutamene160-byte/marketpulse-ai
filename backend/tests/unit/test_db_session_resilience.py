"""v9.6.1 regression: the DB session dependency must answer 503 even when the
connection dies mid-request.

The live Neon outage (all pooler IPs timing out) leaked raw 500s because
``tx.rollback()`` ITSELF raised on the dead connection inside the
``OperationalError`` handler — the friendly AppError never fired, and the crash
also skipped ``circuit.record_failure`` so the breaker never opened and every
request re-paid the full connect timeout. These tests pin the guarded rollback:
the 503 always wins and the breaker always records.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import OperationalError

from marketpulse.api.deps import get_db_session
from marketpulse.core.errors import AppError, ErrorCode


class _DeadTransaction:
    """A transaction whose rollback explodes (the connection is gone)."""

    def __init__(self) -> None:
        self.rollback_called = False

    def rollback(self) -> None:
        self.rollback_called = True
        raise OperationalError("ROLLBACK", {}, Exception("connection already closed"))


class _DeadSession:
    def __init__(self) -> None:
        self.invalidated = False

    def execute(self, *_args: object, **_kwargs: object) -> None:
        return None  # set_tenant_context's SET LOCAL is a no-op on this stub

    def invalidate(self) -> None:
        self.invalidated = True

    def close(self) -> None:
        return None


class _StubCircuit:
    def __init__(self) -> None:
        self.failures: list[str] = []

    def allow_attempt(self) -> bool:
        return True

    def record_failure(self, detail: str) -> None:
        self.failures.append(detail)

    def record_success(self) -> None:
        pass


def _make_manager(tx: object, session: object) -> MagicMock:  # type: ignore[no-untyped-def]
    manager = MagicMock()
    manager.session_factory.return_value = session
    session.begin = lambda: tx
    manager.circuit = _StubCircuit()
    return manager


def test_dead_rollback_still_yields_503_and_records_failure() -> None:
    tx = _DeadTransaction()
    session = _DeadSession()
    manager = _make_manager(tx, session)
    ctx = MagicMock()

    gen = get_db_session(ctx=ctx, manager=manager)  # type: ignore[call-arg]
    next(gen)  # enter the dependency
    with pytest.raises(AppError) as excinfo:
        try:
            # Simulate the request hitting a dead connection.
            raise OperationalError("SELECT 1", {}, Exception("connection timeout expired"))
        except OperationalError as exc:
            gen.throw(exc)
    assert excinfo.value.code == ErrorCode.SERVICE_UNAVAILABLE
    assert excinfo.value.status_code == 503
    assert tx.rollback_called, "rollback attempted (it crashed, but it was attempted)"
    assert session.invalidated, "the dead session was invalidated, not left poisoned"
    assert manager.circuit.failures == ["OperationalError"], "breaker recorded the failure"


def test_clean_rollback_path_still_works_for_other_errors() -> None:
    # A non-OperationalError mid-request: guarded rollback, then re-raise.
    class _Tx:
        def __init__(self) -> None:
            self.rolled_back = False

        def rollback(self) -> None:
            self.rolled_back = True

    tx = _Tx()
    session = _DeadSession()
    manager = _make_manager(tx, session)
    ctx = MagicMock()

    gen = get_db_session(ctx=ctx, manager=manager)  # type: ignore[call-arg]
    next(gen)
    with pytest.raises(ValueError, match="business error"):
        try:
            raise ValueError("business error")
        except ValueError as exc:
            gen.throw(exc)
    assert tx.rolled_back
