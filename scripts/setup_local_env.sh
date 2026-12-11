#!/usr/bin/env bash
# Build a local-mode backend/.env from .env.example + local Postgres URLs,
# then run the full DB bootstrap chain (role bootstrap + migrations + doctor).
set -euo pipefail
cd "$(dirname "$0")/../backend"

ENV_LINES=$(uv run python scripts/db/local_postgres.py start --env 2>/dev/null | grep '^MP_')
get() { echo "$ENV_LINES" | grep "^$1=" | cut -d= -f2-; }

python3 - "$ENV_LINES" <<'PY'
import sys
from pathlib import Path

lines = dict(l.split("=", 1) for l in sys.argv[1].splitlines() if "=" in l)
src = Path(".env.example").read_text().splitlines()
out = []
replaced = set()
for line in src:
    s = line.strip()
    if s.startswith("#"):
        body = s.lstrip("#").strip()
        if "=" in body:
            k = body.split("=", 1)[0].strip()
            if k in lines:
                out.append(f"{k}={lines[k]}")
                replaced.add(k)
                continue
    elif "=" in s:
        k = s.split("=", 1)[0].strip()
        if k in lines:
            out.append(f"{k}={lines[k]}")
            replaced.add(k)
            continue
    out.append(line)
# ensure local-dev essentials
ensure = {
    "MP_EXPOSE_SESSION_TOKEN": "true",
    "MP_ENVIRONMENT": "local",
}
for k, v in ensure.items():
    if k not in replaced:
        out.append(f"{k}={v}")
Path(".env").write_text("\n".join(out) + "\n", encoding="utf-8")
missing = set(lines) - replaced
print("WROTE .env; keys placed:", sorted(replaced))
if missing:
    print("MISSING (not in template):", sorted(missing))
PY

echo "--- bootstrap_app_role ---"
uv run python scripts/db/bootstrap_app_role.py
echo "--- bootstrap_runtime_roles ---"
uv run python scripts/db/bootstrap_runtime_roles.py
echo "--- alembic upgrade head ---"
uv run alembic upgrade head
echo "--- doctor ---"
uv run python scripts/check_setup.py
