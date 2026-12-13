"""Unit tests for the setup doctor's decision logic (scripts/check_setup.py).

The DB-touching helpers are exercised by the integration suite implicitly (they
wrap the same psycopg calls as the live tests); here we prove the pure rules:
exit-code aggregation, .env detection, the empty-template URL diagnosis, the
evidence-directory probe, and that the migration head resolves from the real
migrations folder.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from marketpulse.config import Settings

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_setup.py"
_spec = importlib.util.spec_from_file_location("check_setup", _SCRIPT)
assert _spec is not None and _spec.loader is not None
doctor = importlib.util.module_from_spec(_spec)
# Register BEFORE exec: dataclass processing resolves the module via sys.modules.
sys.modules["check_setup"] = doctor
_spec.loader.exec_module(doctor)

Check = doctor.Check


def test_summarize_fails_only_on_failures() -> None:
    ok = Check("a", "ok")
    assert doctor.summarize([ok, Check("b", "warn"), Check("c", "skip")]) == 0
    assert doctor.summarize([ok, Check("bad", "fail")]) == 1
    assert doctor.summarize([]) == 0


def test_env_file_check(tmp_path: Path) -> None:
    missing = doctor.env_file_check(tmp_path)
    assert missing.status == "warn"  # real environment variables are a valid setup
    (tmp_path / ".env").write_text("MP_DATABASE_URL=\n", encoding="utf-8")
    found = doctor.env_file_check(tmp_path)
    assert found.status == "ok" and str(tmp_path / ".env") in found.detail


def test_env_file_forensics_flags_utf16_and_names_the_fix(tmp_path: Path) -> None:
    (tmp_path / ".env").write_bytes("MP_DATABASE_URL=postgresql://a@b".encode("utf-16-le"))
    check = doctor.env_file_forensics(tmp_path)
    assert check.status == "fail"
    assert "UTF-16 without BOM" in check.detail and "UTF-8" in check.detail


def test_env_file_forensics_confirms_a_readable_file(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "MP_DATABASE_URL=postgresql://a@b/db\nMP_DATABASE_DIRECT_URL=postgresql://c@d/db\n",
        encoding="utf-8",
    )
    check = doctor.env_file_forensics(tmp_path)
    assert check.status == "ok"
    assert "MP_DATABASE_URL" in check.detail and "MP_DATABASE_DIRECT_URL" in check.detail


def test_env_file_forensics_skips_when_there_is_no_file(tmp_path: Path) -> None:
    assert doctor.env_file_forensics(tmp_path).status == "skip"


def test_env_file_forensics_names_corruption_when_no_assignments_survive(tmp_path: Path) -> None:
    # The incident as it actually ended: the file decodes as UTF-8 (so "valid UTF-8"
    # would be true and useless) but not one MP_ key/value survived a botched
    # encoding conversion. The verdict must refuse and point at the rebuild.
    (tmp_path / ".env").write_bytes("乱码示例文件\n第二行乱码\n".encode())
    check = doctor.env_file_forensics(tmp_path)
    assert check.status == "fail"
    assert "NO readable MP_" in check.detail and "make_env.py" in check.detail


def test_env_file_forensics_ok_without_urls(tmp_path: Path) -> None:
    # A readable file that simply has no URLs yet is NOT corruption: OK, not FAIL.
    (tmp_path / ".env").write_text("MP_ENVIRONMENT=local\n", encoding="utf-8")
    check = doctor.env_file_forensics(tmp_path)
    assert check.status == "ok"
    assert "no database URLs set" in check.detail


def _test_settings() -> Settings:
    # Hermetic on purpose: EVERY url-bearing field is passed explicitly, so
    # ambient MP_* variables (the CI backend job exports MP_DATABASE_URL and
    # MP_DATABASE_DIRECT_URL for the integration steps) cannot leak into
    # Settings via os.environ and flip a "missing URL" check to "ok".
    return Settings(
        _env_file=None,
        environment="test",
        log_level="WARNING",
        database_url=None,
        database_direct_url=None,
        database_provision_url=None,
        database_webhook_url=None,
        redis_url=None,
    )


def test_url_checks_name_the_missing_required_urls() -> None:
    checks = doctor.url_checks(_test_settings())
    assert [c.status for c in checks] == ["fail", "fail"]
    assert "MP_DATABASE_URL" in checks[0].label
    assert "alembic" in checks[1].detail  # the hint says what needs the direct URL


def test_url_checks_recognize_a_filled_env() -> None:
    settings = Settings(
        _env_file=None,
        environment="test",
        log_level="WARNING",
        database_url="postgresql://app:p@pool.example/db",
        database_direct_url="postgresql://owner:p@direct.example/db",
        redis_url=None,
    )
    checks = doctor.url_checks(settings)
    assert [c.status for c in checks] == ["ok", "ok"]


def test_evidence_dir_check_creates_and_probes(tmp_path: Path) -> None:
    target = tmp_path / "data" / "evidence"
    check = doctor.evidence_dir_check(str(target))
    assert check.status == "ok"
    assert target.is_dir()
    assert not list(target.iterdir())  # the probe file was deleted again


def test_script_head_resolves_from_the_real_migrations_folder() -> None:
    head = doctor.script_head()
    assert head is not None
    assert head.isdigit()  # "0001", "0002", ... the migrations/ head
