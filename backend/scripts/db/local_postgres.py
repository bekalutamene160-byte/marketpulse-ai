"""Local embedded PostgreSQL manager (v9.7) - run MarketPulse with ZERO external services.

The owner's recurring pain: Neon free-tier cold starts (first request after idle
took 5-88 s live), network outages, and quotas. This script boots a REAL
PostgreSQL server on your own machine using the binaries bundled by the
``pgserver`` pip package (Windows / macOS / Linux wheels, no admin rights, no
Docker) - the same engine Neon runs, so RLS, JSONB and SKIP LOCKED behave
identically, but there are no cold starts, no quotas and no network dependency.

Usage (from the backend folder, after `uv sync --extra localdb`):

    uv run python scripts/db/local_postgres.py start            # boot / reuse
    uv run python scripts/db/local_postgres.py start --env      # ... + print MP_* lines
    uv run python scripts/db/local_postgres.py status
    uv run python scripts/db/local_postgres.py stop
    uv run python scripts/db/local_postgres.py reset             # DELETE data dir (asks)

What it owns (all under backend/data/localdb/, which is git-ignored):

    pgdata/          the PostgreSQL cluster (initdb once, then reused)
    instance.json    port + generated passwords (chmod 600 where supported)
    postgres.log     server log

It listens on 127.0.0.1 ONLY (never the network), with scram-sha-256 password
auth for every TCP connection. It creates the ``marketpulse`` database and the
three least-privilege NOBYPASSRLS runtime roles the app expects:

    marketpulse_app         the application role (RLS-enforced)
    marketpulse_provisioner first-tenant signup bootstrap
    marketpulse_webhook     signed webhook pre-tenant lookup

setup.ps1 offers this as the RECOMMENDED database mode; Neon / Supabase / RDS
remain fully supported by pasting their URLs instead (the app only ever sees
MP_DATABASE_URL - any PostgreSQL works).
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PORT = 54329
PORT_ATTEMPTS = 20
DATABASE_NAME = "marketpulse"
APP_ROLE = "marketpulse_app"
PROVISION_ROLE = "marketpulse_provisioner"
WEBHOOK_ROLE = "marketpulse_webhook"

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_LOCALDB_DIR = _BACKEND_DIR / "data" / "localdb"


@dataclass(frozen=True, slots=True)
class Instance:
    """The persisted facts about the local server (instance.json)."""

    port: int
    superuser_password: str
    app_password: str
    provision_password: str
    webhook_password: str

    def to_json(self) -> str:
        return json.dumps(dataclasses.asdict(self), indent=2)

    @classmethod
    def load(cls, path: Path) -> Instance | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not all(key in data for key in cls.__annotations__):
            return None
        return cls(
            port=int(data["port"]),
            superuser_password=str(data["superuser_password"]),
            app_password=str(data["app_password"]),
            provision_password=str(data["provision_password"]),
            webhook_password=str(data["webhook_password"]),
        )

    @classmethod
    def generate(cls, port: int) -> Instance:
        return cls(
            port=port,
            superuser_password=secrets.token_urlsafe(24),
            app_password=secrets.token_urlsafe(24),
            provision_password=secrets.token_urlsafe(24),
            webhook_password=secrets.token_urlsafe(24),
        )

    # --- the URL set the app consumes -------------------------------------

    def _url(self, user: str, password: str) -> str:
        return f"postgresql://{user}:{password}@127.0.0.1:{self.port}/{DATABASE_NAME}"

    @property
    def app_url(self) -> str:
        return self._url(APP_ROLE, self.app_password)

    @property
    def owner_url(self) -> str:
        return self._url("postgres", self.superuser_password)

    @property
    def provision_url(self) -> str:
        return self._url(PROVISION_ROLE, self.provision_password)

    @property
    def webhook_url(self) -> str:
        return self._url(WEBHOOK_ROLE, self.webhook_password)

    def env_lines(self) -> list[str]:
        """The MP_* block setup.ps1 pastes into backend/.env."""
        return [
            f"MP_DATABASE_URL={self.app_url}",
            f"MP_DATABASE_DIRECT_URL={self.owner_url}",
            f"MP_DATABASE_PROVISION_URL={self.provision_url}",
            f"MP_DATABASE_WEBHOOK_URL={self.webhook_url}",
            f"MP_DB_APP_ROLE={APP_ROLE}",
            f"MP_DB_APP_PASSWORD={self.app_password}",
        ]


def _bin(name: str) -> str:
    """Path to a bundled PostgreSQL binary (pgserver's pginstall/bin)."""
    try:
        import pgserver  # noqa: PLC0415 - optional dependency by design
    except ImportError as error:
        raise SystemExit(
            "The pgserver package is not installed. Run:\n"
            "  uv sync --extra localdb\n"
            "It bundles real PostgreSQL binaries for Windows, macOS and Linux\n"
            "(no admin rights, no Docker).",
        ) from error
    suffix = ".exe" if os.name == "nt" else ""
    path = Path(pgserver.__file__).parent / "pginstall" / "bin" / f"{name}{suffix}"
    if not path.is_file():
        raise SystemExit(f"PostgreSQL binary not found in the pgserver package: {path}")
    return str(path)


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _psycopg():
    try:
        import psycopg  # noqa: PLC0415 - the backend always depends on it

        return psycopg
    except ImportError as error:
        raise SystemExit(
            "psycopg is not installed - run `uv sync --extra localdb` first."
        ) from error


def _connect(instance: Instance, *, user: str, password: str, db: str = "postgres"):
    return _psycopg().connect(
        host="127.0.0.1",
        port=instance.port,
        user=user,
        password=password,
        dbname=db,
        connect_timeout=3,
    )


def _server_answers(instance: Instance) -> bool:
    """True when OUR server (matching passwords) answers on the port."""
    try:
        with (
            _connect(instance, user="postgres", password=instance.superuser_password) as conn,
            conn.cursor() as cur,
        ):
            cur.execute("SELECT 1")
            return cur.fetchone() is not None
    except Exception:  # noqa: BLE001 - any failure means "not our server"
        return False


def _run(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run a bundled PostgreSQL utility, capturing output via temp files.

    ``pg_ctl start`` spawns the long-lived postgres daemon, which INHERITS the
    parent's stdout/stderr handles. With pipes (``capture_output=True``) the
    daemon keeps the pipe write-ends open forever, so ``subprocess.run`` never
    sees EOF and the call deadlocks - even past its own timeout (Windows then
    retries the pipe read without any timeout at all). This is the documented
    reason pgserver's own command helper uses temporary files instead of pipes;
    we do the same here. The grandchild writes nothing anyway (``-l`` logs to
    file, and it is the daemon, not ``pg_ctl``, that survives).
    """
    with (
        tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as out,
        tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as err,
    ):
        result = subprocess.run(  # noqa: S603 - fixed bundled binaries, no shell
            cmd, stdout=out, stderr=err, text=True, timeout=120
        )
        out.seek(0)
        err.seek(0)
        stdout = out.read()
        stderr = err.read()
    if check and result.returncode != 0:
        raise SystemExit(
            f"command failed ({result.returncode}): {' '.join(cmd)}\n"
            f"stdout: {stdout[-800:]}\nstderr: {stderr[-800:]}"
        )
    return subprocess.CompletedProcess(
        args=cmd, returncode=result.returncode, stdout=stdout, stderr=stderr
    )


def _init_pgdata(pgdata: Path, instance: Instance) -> None:
    if (pgdata / "PG_VERSION").is_file():
        return  # already initialized (passwords live in instance.json)
    pgdata.mkdir(parents=True, exist_ok=True)
    pwfile = _LOCALDB_DIR / "initdb-password.txt"
    pwfile.write_text(instance.superuser_password + "\n", encoding="utf-8")
    try:
        _run(
            [
                _bin("initdb"),
                "-D",
                str(pgdata),
                "--username=postgres",
                f"--pwfile={pwfile}",
                "--auth-local=scram-sha-256",
                "--auth-host=scram-sha-256",
                "--encoding=UTF8",
            ]
        )
    finally:
        pwfile.unlink(missing_ok=True)


def _prepare_database(instance: Instance) -> None:
    """Create the app database + the three NOBYPASSRLS roles (idempotent)."""
    psycopg = _psycopg()
    with _connect(instance, user="postgres", password=instance.superuser_password) as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DATABASE_NAME,))
            if cur.fetchone() is None:
                # Identifier composed via psycopg.sql: safe, no interpolation.
                cur.execute(
                    psycopg.sql.SQL("CREATE DATABASE {}").format(
                        psycopg.sql.Identifier(DATABASE_NAME)
                    )
                )
            roles = (
                (APP_ROLE, instance.app_password),
                (PROVISION_ROLE, instance.provision_password),
                (WEBHOOK_ROLE, instance.webhook_password),
            )
            for role, password in roles:
                cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
                exists = cur.fetchone() is not None
                cur.execute(
                    psycopg.sql.SQL(
                        "{verb} ROLE {role} WITH LOGIN NOBYPASSRLS PASSWORD {password}"
                    ).format(
                        verb=psycopg.sql.SQL("ALTER" if exists else "CREATE"),
                        role=psycopg.sql.Identifier(role),
                        password=psycopg.sql.Literal(password),
                    )
                )


def _find_free_port(instance_path: Path, instance: Instance | None) -> int:
    if instance is not None and not _port_in_use(instance.port):
        return instance.port  # persisted port is free - keep URLs stable
    for offset in range(PORT_ATTEMPTS):
        port = DEFAULT_PORT + offset
        if not _port_in_use(port):
            return port
    raise SystemExit(f"No free port in {DEFAULT_PORT}-{DEFAULT_PORT + PORT_ATTEMPTS - 1}.")


def _load_or_create(instance_path: Path) -> tuple[Instance, bool]:
    instance = Instance.load(instance_path)
    if instance is not None:
        return instance, False
    port = _find_free_port(instance_path, None)
    instance = Instance.generate(port)
    _write_instance(instance_path, instance)
    return instance, True


def _write_instance(path: Path, instance: Instance) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(instance.to_json(), encoding="utf-8")
    # contains generated passwords; POSIX chmod, Windows already user-profile-scoped
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)


def cmd_start(env: bool) -> int:
    pgdata = _LOCALDB_DIR / "pgdata"
    instance_path = _LOCALDB_DIR / "instance.json"
    instance, _created = _load_or_create(instance_path)

    if not _server_answers(instance):
        if _port_in_use(instance.port):
            # Something else grabbed our persisted port: pick a fresh one and
            # persist it so the generated URLs stay correct from now on.
            instance = Instance.load(instance_path) or instance
            new_port = _find_free_port(instance_path, instance)
            from dataclasses import replace

            instance = replace(instance, port=new_port)
            _write_instance(instance_path, instance)
        _init_pgdata(pgdata, instance)
        logfile = _LOCALDB_DIR / "postgres.log"
        print(f"[..] starting local PostgreSQL on 127.0.0.1:{instance.port} ...")
        _run(
            [
                _bin("pg_ctl"),
                "-D",
                str(pgdata),
                "-l",
                str(logfile),
                "-w",
                "-t",
                "60",
                "-o",
                f"-h 127.0.0.1 -p {instance.port}",
                "start",
            ]
        )
    _prepare_database(instance)
    _write_instance(instance_path, instance)  # persist any port change

    print(
        f"[ OK ] local PostgreSQL ready on 127.0.0.1:{instance.port} (database '{DATABASE_NAME}')"
    )
    print(f"[ OK ] roles: {APP_ROLE}, {PROVISION_ROLE}, {WEBHOOK_ROLE} (all NOBYPASSRLS)")
    if env:
        print("--- .env block ---")
        for line in instance.env_lines():
            print(line)
    return 0


def cmd_status() -> int:
    instance_path = _LOCALDB_DIR / "instance.json"
    instance = Instance.load(instance_path)
    if instance is None:
        print("[-- ] no local database initialized (run: start)")
        return 1
    if _server_answers(instance):
        print(f"[ OK ] local PostgreSQL running on 127.0.0.1:{instance.port}")
        print(f"       database '{DATABASE_NAME}', app URL user '{APP_ROLE}'")
        return 0
    print(f"[-- ] local PostgreSQL stopped (port {instance.port})")
    return 1


def cmd_stop() -> int:
    instance_path = _LOCALDB_DIR / "instance.json"
    instance = Instance.load(instance_path)
    if instance is None:
        print("[-- ] no local database initialized - nothing to stop")
        return 0
    if not _server_answers(instance):
        print("[ OK ] already stopped")
        return 0
    _run([_bin("pg_ctl"), "-D", str(_LOCALDB_DIR / "pgdata"), "-m", "fast", "-w", "stop"])
    print("[ OK ] local PostgreSQL stopped")
    return 0


def cmd_reset() -> int:
    pgdata = _LOCALDB_DIR / "pgdata"
    if sys.stdin.isatty():
        answer = input(
            "This DELETES the local MarketPulse database and all its data. Type 'delete' to confirm: "
        )
        if answer.strip().lower() != "delete":
            print("[-- ] aborted - nothing deleted")
            return 1
    else:
        print("[-- ] reset requires a terminal (run interactively)")
        return 1
    with contextlib.suppress(SystemExit):  # not running - fine
        _run([_bin("pg_ctl"), "-D", str(pgdata), "-m", "fast", "-w", "stop"], check=False)
    import shutil

    shutil.rmtree(pgdata, ignore_errors=True)
    (_LOCALDB_DIR / "instance.json").unlink(missing_ok=True)
    print("[ OK ] local database deleted - 'start' creates a fresh one")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="boot (or reuse) the local PostgreSQL server")
    start.add_argument("--env", action="store_true", help="print the MP_* .env lines")
    sub.add_parser("status", help="is the local server running?")
    sub.add_parser("stop", help="stop the local server (data is kept)")
    sub.add_parser("reset", help="DELETE the data directory (interactive confirm)")
    args = parser.parse_args()
    if args.command == "start":
        return cmd_start(env=args.env)
    if args.command == "status":
        return cmd_status()
    if args.command == "stop":
        return cmd_stop()
    return cmd_reset()


if __name__ == "__main__":
    raise SystemExit(main())
