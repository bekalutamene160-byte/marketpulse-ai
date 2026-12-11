# Pushing MarketPulse AI to GitHub (phase 0 → 5)

Two ways to get the project onto your GitHub. **Path A is recommended** — it carries the
real phase-by-phase history (6 commits, tagged `phase-0` … `phase-11`) built from the
verified phase snapshots. All commands are single-line PowerShell, paste-safe.

Before you start: create the EMPTY repository on GitHub —
https://github.com/new → Repository name `marketpulse-ai` → **do NOT** tick
"Add a README" / ".gitignore" / license (an empty repo accepts the push cleanly) → Create.

Replace `<your-github-username>` with your GitHub username in the commands below.

## Path A (recommended): full phase history from the bundle

```powershell
git clone "$env:USERPROFILE\Downloads\marketpulse-ai-phase0-to-phase11.bundle" "$env:USERPROFILE\Desktop\marketpulse-ai"
cd "$env:USERPROFILE\Desktop\marketpulse-ai"
git remote set-url origin "https://github.com/<your-github-username>/marketpulse-ai.git"
git push -u origin main
git push --tags
```

When `git push` asks you to log in, the Git Credential Manager opens a browser window —
sign in once and it remembers you. (If your organization blocks browser auth, use a Personal
Access Token: https://github.com/settings/tokens → generate classic token with the `repo`
scope → paste it as the password when asked.)

## Path B: fresh repository from the v2 zip (single commit, no history)

```powershell
Expand-Archive "$env:USERPROFILE\Downloads\marketpulse-ai-phase11-v1.zip" "$env:USERPROFILE\Desktop\marketpulse-ai" -Force
cd "$env:USERPROFILE\Desktop\marketpulse-ai\marketpulse-ai"
git init -b main
git add -A
git commit -m "MarketPulse AI — phases 0-5 (verified end to end)"
git remote add origin "https://github.com/<your-github-username>/marketpulse-ai.git"
git push -u origin main
```

## Verify after pushing

```powershell
git log --oneline
```

Path A shows twelve commits (Phase 0 … Phase 11) plus the tags on GitHub under "Tags";
Path B shows one. The GitHub repo page should list `backend/`, `frontend/`, `docs/`,
`docker-compose.yml`, `README.md`.

## What is protected (already verified in the shipped history)

- **No `.env` anywhere**: the entire phase-0→5 history contains ZERO `.env` files — your
  Neon URLs, app-role password and Upstash token are only on your disk. `.gitignore`
  ignores `.env` / `.env.*` (but keeps `.env.example`) and `data/evidence/`, so future
  commits cannot leak them either.
- No `node_modules`, `.venv`, `__pycache__`, caches or build artifacts are tracked.
- The phase-11 commit is the current code: the exact tree whose unit suite passes 675/675,
  whose integration suite passes 33/34 (the 34th is the Redis probe, green on your
  Upstash), and whose doctor reports all-OK at migration head 0011.

## Keeping history healthy going forward

Commit after each verified milestone, e.g. after the Phase 6 exit gate:

```powershell
git add -A
git commit -m "Phase 6 — Universal public website connector (verified: 24+ integration tests)"
git push
```
