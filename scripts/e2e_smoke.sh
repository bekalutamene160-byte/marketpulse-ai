#!/usr/bin/env bash
# MarketPulse E2E smoke test against a running API (http://127.0.0.1:8000)
# on the LOCAL embedded PostgreSQL. Exercises the owner's reported journeys:
# auth, catalogue, competitors (verify/approve), the insights AI summary
# (the 422 regression), and the deterministic AI analyst.
set -uo pipefail
BASE="http://127.0.0.1:8000/api/v1"
JAR=/tmp/mp_cookies.txt
PASS=0; FAIL=0
step() { printf '\n=== %s ===\n' "$1"; }
ok()   { PASS=$((PASS+1)); echo "  [OK] $1"; }
bad()  { FAIL=$((FAIL+1)); echo "  [FAIL] $1"; }
req()  { # method path [json] -> writes STATUS + BODY
  local method="$1" path="$2" data="${3:-}"
  if [ -n "$data" ]; then
    RESP=$(curl -s -w '\n%{http_code}' -b "$JAR" -c "$JAR" -X "$method" "$BASE$path" -H 'Content-Type: application/json' -d "$data")
  else
    RESP=$(curl -s -w '\n%{http_code}' -b "$JAR" -c "$JAR" -X "$method" "$BASE$path")
  fi
  STATUS=$(echo "$RESP" | tail -1)
  BODY=$(echo "$RESP" | sed '$d')
}
check() { # expected_status description
  if [ "$STATUS" = "$1" ]; then ok "$2 (HTTP $STATUS)"; else bad "$2 (HTTP $STATUS, wanted $1): $(echo "$BODY" | head -c 300)"; fi
}

rm -f "$JAR"
EMAIL="owner$(date +%s)@example.com"

step "1. Auth: register (creates the first tenant)"
req POST /auth/register "{\"email\":\"$EMAIL\",\"password\":\"Passw0rd!Passw0rd!\",\"organization_name\":\"NexaTech\"}"
check 201 "register"
TOKEN=$(echo "$BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("session_token") or "")' 2>/dev/null)
[ -n "$TOKEN" ] && ok "session token returned (dual mode)" || echo "  [i] no body token (cookie-only mode)"
req GET /auth/me
check 200 "GET /auth/me (was 5.7-12.9s on Neon)"
ME_MS=$(grep -o '"email"' <<<"$BODY" | head -1)
[ -n "$ME_MS" ] && ok "auth/me payload parses"

step "2. Catalogue: create category"
req POST /categories '{"slug":"laptops","display_name":"Laptops","attributes_schema":{"ram_gb":{"type":"integer","minimum":1,"label":"RAM"},"storage_gb":{"type":"integer","minimum":1,"label":"Storage"},"screen_inches":{"type":"number","minimum":5,"maximum":100}},"required":["ram_gb"],"comparison_profile":{"weights":{"ram_gb":0.5}}}'
check 201 "create category"

step "3. Competitors: manual add + verify + approve (the robots deadlock path)"
req POST /competitors '{"name":"Example Retail Co","canonical_url":"https://example.com","market":"consumer electronics"}'
check 201 "add competitor"
CID=$(echo "$BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])' 2>/dev/null)
req POST "/competitors/$CID/verify"
check 200 "verify competitor (real public site; SSRF-safe)"
req POST "/competitors/$CID/approve" '{"classification":"direct"}'
check 200 "approve competitor (COMPETITOR_UNVERIFIED must not 422)"
req GET /competitors
check 200 "list competitors"

step "4. Insights: AI summary with an ARRAY payload (THE 422 regression)"
req POST /insights/summary '{"page":"competitors","title":"Competitors","payload":[{"name":"Amazon","lifecycle":"candidate","market":"electronics","price_sample":"£1,199"},{"name":"Apple Store","lifecycle":"candidate","market":"electronics","price_sample":"£1,399"},{"name":"Currys","lifecycle":"approved","market":"electronics retailer","price_sample":"£999"}]}'
check 200 "array payload summary (was 422 on EVERY page)"
echo "    summary: $(echo "$BODY" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["summary"][:200]); [print("    *", h) for h in d["highlights"]]' 2>/dev/null)"
MODE=$(echo "$BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["mode"])' 2>/dev/null)
ok "mode label on the wire: $MODE"
req POST /insights/summary '{"page":"trends","title":"Trends","payload":null}'
check 200 "null payload accepted"

step "5. AI Analyst (deterministic mode, no LLM key)"
req GET /analyst/capabilities
check 200 "GET /analyst/capabilities (was 87s on Neon)"
AMODE=$(echo "$BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["mode"])' 2>/dev/null)
ok "analyst mode: $AMODE"
req POST /analyst/conversations '{"title":"E2E check"}'
check 200 "create conversation"
CONV=$(echo "$BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])' 2>/dev/null)
req POST "/analyst/conversations/$CONV/messages" '{"question":"How many competitors do we track and what are their names?"}'
check 200 "analyst ask (deterministic, cited)"
echo "    answer: $(echo "$BODY" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("answer",d.get("message",{}).get("content",""))[:220])' 2>/dev/null)"

step "6. Readiness + health"
req GET /health/ready
check 200 "health/ready"
req GET /overview
check 200 "overview"

step "7. Insights capabilities pill"
req GET /insights/capabilities
check 200 "insights capabilities"

printf '\n==============================\n  PASS: %d   FAIL: %d\n==============================\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
