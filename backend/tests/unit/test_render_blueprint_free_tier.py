"""v10 free-tier deployment regression tests.

Locks in the $0 Render architecture so a later edit cannot silently
reintroduce paid-only or single-provider assumptions:

1. render.yaml must describe EXACTLY the free-tier topology: one API web
   service + one static frontend. No Background Worker service (Render Free
   has no free worker product — the worker runs in-process), no persistent
   disks (not available on Render Free), no Neon-specific anything.
2. The in-process worker flag must be wired with its safety constraint:
   MP_WORKER_INPROCESS=true refuses to coexist with MP_REDIS_URL (a broker
   embedded behind the API would be a half-started, unreliable queue).
"""

from pathlib import Path

import pytest

from marketpulse.config import Settings

_REPO = Path(__file__).resolve().parents[3]
_RENDER = (_REPO / "render.yaml").read_text(encoding="utf-8")


class TestRenderBlueprintFreeTier:
    def test_exactly_two_services_no_worker_service(self) -> None:
        import re as _re

        services = _re.findall(r"^  - type: (.+)$", _RENDER, _re.M)
        assert len(services) == 2, f"free tier is exactly API + static frontend, found {services}"

    def test_no_persistent_disks(self) -> None:
        assert "disk:" not in _RENDER, (
            "persistent disks are a paid feature; free tier must not require them"
        )

    def test_worker_runs_inprocess_not_as_a_service(self) -> None:
        assert "type: worker" not in _RENDER
        assert 'value: "true"' in _RENDER and "MP_WORKER_INPROCESS" in _RENDER

    def test_health_check_matches_a_real_endpoint(self) -> None:
        assert "healthCheckPath: /api/v1/health/live" in _RENDER

    def test_no_provider_specific_assumptions(self) -> None:
        assert "Neon" not in _RENDER and "neon" not in _RENDER

    def test_frontend_build_receives_api_base(self) -> None:
        assert "VITE_API_BASE_URL" in _RENDER


class TestInProcessWorkerConfig:
    def test_flag_round_trips(self) -> None:
        settings = Settings(_env_file=None, environment="test", worker_inprocess=True)
        assert settings.worker_inprocess is True

    def test_inprocess_with_redis_is_refused(self) -> None:
        with pytest.raises(ValueError, match="worker_inprocess"):
            Settings(
                _env_file=None,
                environment="test",
                worker_inprocess=True,
                redis_url="redis://localhost:6379/0",
            )
