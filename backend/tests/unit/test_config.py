import pytest
from pydantic import ValidationError

from marketpulse.config import Settings

NEON_LIKE = (
    "postgresql://marketpulse_app:s3cretpw@ep-demo-pooler.region.aws.neon.tech/db?sslmode=require"
)
PROVISION_LIKE = "postgresql://marketpulse_provisioner:provisionpw@ep-demo-pooler.region.aws.neon.tech/db?sslmode=require"
WEBHOOK_LIKE = "postgresql://marketpulse_webhook:webhookpw@ep-demo-pooler.region.aws.neon.tech/db?sslmode=require"


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """v9.5: strip every MP_ variable that can flip a validation rule.

    The v9.4.3 incident: this suite ran with a stray real
    ``MP_EXPOSE_SESSION_TOKEN=true`` in the operator's session (left over
    from a terminal experiment), so the "complete secure production config"
    test failed on a rule the test never set. ``_env_file=None`` stops .env
    leaks; only deleting the real environment variables stops session leaks.
    """
    for name in (
        "MP_ENVIRONMENT",
        "MP_EXPOSE_SESSION_TOKEN",
        "MP_ENABLE_DEV_TENANT_HEADER",
        "MP_CORS_ORIGINS",
        "MP_EVIDENCE_LOCAL_OK_IN_PRODUCTION",
    ):
        monkeypatch.delenv(name, raising=False)


def make(**overrides: object) -> Settings:
    # _env_file=None: ignore any local .env so tests are deterministic.
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


def test_defaults_are_safe_for_local_development() -> None:
    s = make(database_url=None, redis_url=None)
    assert s.environment == "local"
    assert s.database_url is None
    assert s.redis_url is None
    assert s.probe_timeout_seconds == 10.0


def test_config_holds_no_business_data() -> None:
    # Principle 11 / 4.1: markets, currencies, categories and retailer names are tenant data.
    fields = set(Settings.model_fields)
    assert not fields & {"retailer_name", "currency", "market_country", "product_category"}


def test_blank_url_means_unset() -> None:
    s = make(database_url="", redis_url="   ")
    assert s.database_url is None
    assert s.redis_url is None


def test_log_level_is_case_insensitive() -> None:
    assert make(log_level="debug").log_level == "DEBUG"


def test_environment_variable_overrides_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MP_LOG_LEVEL", "error")
    assert make().log_level == "ERROR"


def test_database_url_must_be_postgres() -> None:
    with pytest.raises(ValidationError):
        make(database_url="mysql://u:p@h/db")


def test_redis_url_must_be_redis() -> None:
    with pytest.raises(ValidationError):
        make(redis_url="http://example.com")


def test_validation_error_never_echoes_the_secret() -> None:
    with pytest.raises(ValidationError) as excinfo:
        make(database_url="mysql://user:topsecretpw@host/db")
    assert "topsecretpw" not in str(excinfo.value)


def test_secret_is_hidden_in_repr() -> None:
    s = make(database_url=NEON_LIKE)
    assert "s3cretpw" not in repr(s)
    assert "s3cretpw" not in str(s)


def test_dsn_drops_sqlalchemy_driver_suffix() -> None:
    s = make(database_url="postgresql+psycopg://u:p@h/db")
    assert s.database_dsn == "postgresql://u:p@h/db"


@pytest.mark.parametrize("bad", [0, -1, 61])
def test_probe_timeout_bounds(bad: float) -> None:
    with pytest.raises(ValidationError):
        make(probe_timeout_seconds=bad)


@pytest.mark.parametrize("env", ["staging", "production"])
def test_non_local_requires_database(env: str) -> None:
    with pytest.raises(ValidationError):
        make(environment=env, database_url=None)


@pytest.mark.parametrize("env", ["staging", "production"])
def test_non_local_requires_tls_database(env: str) -> None:
    with pytest.raises(ValidationError):
        make(environment=env, database_url="postgresql://u:p@h/db")


@pytest.mark.parametrize("env", ["staging", "production"])
def test_non_local_rejects_wildcard_cors(env: str) -> None:
    with pytest.raises(ValidationError):
        make(environment=env, database_url=NEON_LIKE, cors_origins=["*"])


def test_production_requires_tls_redis() -> None:
    with pytest.raises(ValidationError):
        make(
            environment="production",
            database_url=NEON_LIKE,
            database_provision_url=PROVISION_LIKE,
            database_webhook_url=WEBHOOK_LIKE,
            redis_url=None,
            evidence_s3_bucket="evidence-prod",
        )
    with pytest.raises(ValidationError):
        make(
            environment="production",
            database_url=NEON_LIKE,
            database_provision_url=PROVISION_LIKE,
            database_webhook_url=WEBHOOK_LIKE,
            redis_url="redis://h:6379",
            evidence_s3_bucket="evidence-prod",
        )


def test_production_accepts_a_complete_secure_configuration() -> None:
    s = make(
        environment="production",
        database_url=NEON_LIKE,
        database_provision_url=PROVISION_LIKE,
        database_webhook_url=WEBHOOK_LIKE,
        redis_url="rediss://:p@h:6379",
        evidence_s3_bucket="evidence-prod",
        evidence_s3_access_key_id="AKIAPROD",
        evidence_s3_secret_access_key="prod-secret",
    )
    assert s.environment == "production"


def test_production_rejects_wrong_runtime_role_names() -> None:
    with pytest.raises(ValidationError, match="marketpulse_provisioner"):
        make(
            environment="production",
            database_url=NEON_LIKE,
            database_provision_url="postgresql://marketpulse_app:p@host/db?sslmode=require",
            database_webhook_url=WEBHOOK_LIKE,
            redis_url="rediss://:p@h:6379",
        )


def test_production_requires_s3_evidence_storage() -> None:
    """Local-filesystem evidence is single-host; production must fail closed."""
    with pytest.raises(ValidationError, match="evidence_s3_bucket"):
        make(
            environment="production",
            database_url=NEON_LIKE,
            database_provision_url=PROVISION_LIKE,
            database_webhook_url=WEBHOOK_LIKE,
            redis_url="rediss://:p@h:6379",
        )


# --- Phase 1 settings ---
def test_database_direct_url_blank_means_unset() -> None:
    assert make(database_direct_url="").database_direct_url is None


def test_blank_template_values_mean_unset_for_every_optional_url() -> None:
    # The .env.example ships empty values; copying it without editing must behave
    # EXACTLY like "not configured" (fail closed), never like an invalid value.
    s = make(database_url="", database_direct_url="   ", redis_url="")
    assert s.database_url is None
    assert s.database_direct_url is None
    assert s.database_provision_url is None
    assert s.database_webhook_url is None
    assert s.redis_url is None
    assert s.database_dsn is None and s.database_direct_dsn is None


# --- v3: the .env file itself must be readable, and must fail LOUD when it is not ---
def test_env_file_saved_as_utf16_fails_loudly_with_the_fix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    # UTF-16 WITHOUT a BOM still decodes as UTF-8 (NUL between every character) and
    # would otherwise yield ZERO keys: Settings runs on pure defaults, migrations say
    # "no URL", integration tests skip — nothing points at the real cause. Regression:
    # the exact incident a user hit after editing .env in Windows Notepad.
    (tmp_path / ".env").write_bytes("MP_LOG_LEVEL=INFO\n".encode("utf-16-le"))  # no BOM
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MP_LOG_LEVEL", raising=False)
    with pytest.raises(ValueError, match="UTF-16 without BOM.*UTF-8"):
        Settings()


def test_env_file_with_utf8_bom_is_tolerated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    (tmp_path / ".env").write_bytes(b"\xef\xbb\xbfMP_LOG_LEVEL=DEBUG\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MP_LOG_LEVEL", raising=False)
    assert Settings().log_level == "DEBUG"  # utf-8-sig reads it; BOM poisons nothing


def test_env_file_guard_respects_env_file_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    # Scripts and tests pass _env_file=None to use REAL environment variables only;
    # a garbled .env in the working directory must not break that isolation.
    (tmp_path / ".env").write_bytes("MP_LOG_LEVEL=DEBUG\n".encode("utf-16-le"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MP_LOG_LEVEL", raising=False)
    assert Settings(_env_file=None).log_level == "INFO"  # defaults apply, no raise


# --- v4: a file that PARSES but silently yields nothing must ALSO fail loudly ---
def test_file_value_shadowed_by_empty_real_env_var_fails_loudly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    # A real MP_ variable always wins over .env — even an EMPTY one (a stale 'setx'
    # or System Properties leftover), which blank-means-unset turns into None. The
    # file's URL would be invisible with no error anywhere. Regression: the second
    # half of the silent-defaults incident class.
    (tmp_path / ".env").write_text(
        "MP_DATABASE_URL=postgresql://app:p@pool.example/db\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MP_DATABASE_URL", "")
    with pytest.raises(ValueError, match="MP_DATABASE_URL.*silently dropped"):
        Settings()


def test_unparseable_first_line_does_not_hide_later_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    # dotenv reports unparseable statements as WARNINGS and keeps parsing — so a
    # broken line must not be fatal, and a URL on a later line must still arrive.
    (tmp_path / ".env").write_text(
        "=this line cannot parse\nMP_DATABASE_URL=postgresql://app:p@pool.example/db\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MP_DATABASE_URL", raising=False)
    assert Settings().database_dsn == "postgresql://app:p@pool.example/db"


def test_commented_out_or_blank_file_values_do_not_raise(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    # Only NON-blank, uncommented file values are verified against the outcome.
    (tmp_path / ".env").write_text(
        "# MP_DATABASE_URL=postgresql://commented.out/db\nMP_REDIS_URL=   \n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MP_DATABASE_URL", raising=False)
    monkeypatch.delenv("MP_REDIS_URL", raising=False)
    s = Settings()
    assert s.database_dsn is None and s.redis_dsn is None  # template semantics


def test_file_value_lost_to_parse_error_fails_loudly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    # The incident as it actually happened: the file exists, decodes as UTF-8, but
    # the URL never arrives (a quoting/parse defect swallowed it). Settings must
    # name the file and the mechanism instead of running on pure defaults.
    (tmp_path / ".env").write_text(
        'MP_DATABASE_URL="postgresql://app:p@pool.example/db\n'  # opening quote, never closed
        "MP_DATABASE_DIRECT_URL=postgresql://owner:p@direct.example/db\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MP_DATABASE_URL", raising=False)
    monkeypatch.delenv("MP_DATABASE_DIRECT_URL", raising=False)
    with pytest.raises(ValueError, match="MP_DATABASE_URL.*silently dropped"):
        Settings()


def test_database_direct_url_must_be_postgres() -> None:
    with pytest.raises(ValidationError):
        make(database_direct_url="mysql://u:p@h/db")


def test_database_direct_dsn_strips_driver_suffix() -> None:
    s = make(database_direct_url="postgresql+psycopg://u:p@h/db")
    assert s.database_direct_dsn == "postgresql://u:p@h/db"


def test_db_app_role_defaults_to_marketpulse_app() -> None:
    assert make().db_app_role == "marketpulse_app"


def test_db_app_role_rejects_unsafe_names() -> None:
    # Hyphens, spaces and SQL metacharacters are rejected: the role name is
    # interpolated into DDL/GRANTs.
    for bad in ("marketpulse-app", "bad role", "role; DROP", "1starts-with-digit"):
        with pytest.raises(ValidationError):
            make(db_app_role=bad)


def test_db_app_role_accepts_underscore_identifiers() -> None:
    assert make(db_app_role="marketpulse_app").db_app_role == "marketpulse_app"
    assert make(db_app_role="app_role_v2").db_app_role == "app_role_v2"


def test_dev_tenant_header_defaults_off() -> None:
    assert make().enable_dev_tenant_header is False


@pytest.mark.parametrize("env", ["staging", "production"])
def test_dev_tenant_header_is_forbidden_in_non_local(env: str) -> None:
    with pytest.raises(ValidationError):
        make(environment=env, database_url=NEON_LIKE, enable_dev_tenant_header=True)


def test_pool_settings_are_bounded() -> None:
    with pytest.raises(ValidationError):
        make(db_pool_size=0)
    with pytest.raises(ValidationError):
        make(db_max_overflow=21)


# --- Phase 2: auth settings ---
def test_auth_session_and_rate_limit_defaults() -> None:
    s = make(database_url=None, redis_url=None)
    assert s.session_lifetime_hours == 168
    assert s.auth_rate_limit_attempts == 10
    assert s.auth_rate_limit_window_seconds == 300


def test_auth_settings_are_bounded() -> None:
    with pytest.raises(ValidationError):
        make(session_lifetime_hours=0)
    with pytest.raises(ValidationError):
        make(session_lifetime_hours=721)
    with pytest.raises(ValidationError):
        make(auth_rate_limit_attempts=0)
    with pytest.raises(ValidationError):
        make(auth_rate_limit_window_seconds=5)
