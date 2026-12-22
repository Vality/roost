#!/usr/bin/env bash
# room-health.sh — one-command health snapshot of a running Roost server.
#
# Usage:
#   scripts/room-health.sh                  # uses http://127.0.0.1:8788 + ~/.config/roost/env
#   scripts/room-health.sh --url http://host:port --env-file /path/env
#   scripts/room-health.sh --json           # raw JSON blob for scripting
#
# Reports: server ok/running, per-bird state/health/last activation, router counters
# (turns_by_provider, fallback_attempts, fallbacks_used, last_error), and whether the
# newest room message contains leaked model markup (<reasoning>, <tool_call>, <think>).
# Exit codes: 0 = healthy, 1 = unhealthy / unreachable, 2 = bad usage.
set -uo pipefail

URL="http://127.0.0.1:8788"
ENV_FILE="${ROOST_ENV_FILE:-$HOME/.config/roost/env}"
JSON=0

while [ $# -gt 0 ]; do
  case "$1" in
    --url) URL="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --json) JSON=1; shift ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

TOKEN=""
if [ -z "${ROOST_TOKEN:-}" ] && [ -r "$ENV_FILE" ]; then
  TOKEN=$(grep -oP '(?<=ROOST_TOKEN=).*' "$ENV_FILE" | tr -d '"' | head -1)
else
  TOKEN="${ROOST_TOKEN:-}"
fi

fetch() {
  local path="$1"
  if [ -n "$TOKEN" ]; then
    curl -fsS -m 8 -H "Authorization: Bearer $TOKEN" "$URL$path"
  else
    curl -fsS -m 8 "$URL$path"
  fi
}

HEALTH=$(fetch /api/health) || { echo "UNREACHABLE: $URL/api/health" >&2; exit 1; }
METRICS=$(fetch /api/metrics) || METRICS='{}'
MSGS=$(fetch "/api/messages?limit=3") || MSGS='{}'

HEALTH="$HEALTH" METRICS="$METRICS" MSGS="$MSGS" JSON="$JSON" python3 - <<'PY'
import json, os, re, sys

health = json.loads(os.environ["HEALTH"] or "{}")
try:
    metrics = json.loads(os.environ["METRICS"] or "{}")
except Exception:
    metrics = {}
try:
    msgs = json.loads(os.environ["MSGS"] or "{}")
except Exception:
    msgs = {}
rows = msgs.get("messages", msgs) if isinstance(msgs, dict) else msgs

leaks = []
pat = re.compile("<reasoning>|<\u200btool_call>|</\u200btool_call>|<think>|</think>|</parameter>|\uff5cDSML\uff5c", re.I)
for m in rows[:5]:
    t = m.get("text") or ""
    if pat.search(t):
        leaks.append({"id": m.get("id"), "author": m.get("author_id"), "len": len(t),
                      "head": t[:60]})

router = metrics.get("router", {})
bird_rows = []
for b in health.get("birds", []):
    bird_rows.append({"id": b.get("bird_id"), "state": b.get("state"),
                      "healthy": b.get("healthy"), "score": b.get("score"),
                      "turns": b.get("turn_count"), "errors": b.get("error_count"),
                      "last_active": b.get("last_active_at")})

ok = bool(health.get("ok")) and bool(health.get("running"))
all_birds_ok = all(b["healthy"] for b in bird_rows) if bird_rows else True
blob = {
    "ok": ok, "url_ok": ok, "birds": bird_rows,
    "router": {k: router.get(k) for k in ("turns_by_provider", "fallback_attempts",
                                         "fallbacks_used", "by_provider", "last_error",
                                         "last_fallback_at")},
    "leaked_markup": leaks,
    "verdict": "healthy" if ok and all_birds_ok and not leaks else "attention",
}
if os.environ.get("JSON") == "1":
    print(json.dumps(blob, indent=1))
else:
    print(f"server: {'ok' if ok else 'DOWN'}  running={health.get('running')}  "
          f"mode={health.get('mode')}  warnings={len(health.get('warnings', []) or [])}")
    for b in bird_rows:
        print(f"  {b['id']:8} state={b['state']:8} healthy={b['healthy']} score={b['score']} "
              f"turns={b['turns']} errors={b['errors']} last={b['last_active']}")
    r = blob["router"]
    print(f"router: turns_by_provider={r['turns_by_provider']} "
          f"fallback_attempts={r['fallback_attempts']} fallbacks_used={r['fallbacks_used']} "
          f"last_error={r['last_error']}")
    if leaks:
        print(f"LEAKED MARKUP in newest messages: {leaks}")
    print(f"verdict: {blob['verdict']}")
sys.exit(0 if blob["verdict"] == "healthy" else 1)
PY
