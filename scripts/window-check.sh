#!/usr/bin/env bash
# window-check.sh — report the MiniMax quota windows. ADVISORY ONLY.
#
# Since 2026-12-23 the local cluster (DeepSeek on 8097) is the primary for the
# gateway and the room; cloud (MiniMax/DeepSeek-Flash-Cloud) is only the
# fallback. Cloud quota therefore no longer gates work — a low window is a
# signal that a cloud fallback hop may be rate-limited, not a reason to stop.
#
# Usage:
#   scripts/window-check.sh            # summary + advisory (decision is always "continue")
#   scripts/window-check.sh --json     # the parsed general window as JSON
#   scripts/window-check.sh --strict   # old behaviour: decision=break / exit 10 under
#                                      # interval < 25% or weekly < 10% (cloud-only work)
#   scripts/window-check.sh --wait     # strict mode: sleep until the interval resets
#
# Decision thresholds (matching ~/.local/bin/minimax-quota-guard):
#   interval remaining < 25% or weekly remaining < 10%  -> low (advisory)
#   otherwise                                           -> ok
#
# Exit codes: 0 = continue (advisory default; also --strict continue),
#             10 = break (only with --strict), 2 = quota could not be read.
set -uo pipefail
STRICT=0
if [ "${1:-}" = "--strict" ]; then STRICT=1; fi
ADVISORY_ONLY=$(( 1 - STRICT ))

MMX="${MMX_BIN:-$HOME/.local/bin/mmx}"
NOW_MS() { date -u +%s%3N; }

read_quota() {
  "$MMX" quota show --output json --quiet 2>/dev/null
}

summarise() {
  # the JSON arrives on stdin; pass it to python via a temp file so the heredoc
  # script does not consume it
  local raw
  raw=$(cat)
  QUOTA_RAW="$raw" WINDOW_CHECK_ADVISORY="$ADVISORY_ONLY" python3 - <<'PY'
import json, os, sys, time
raw = os.environ.get("QUOTA_RAW", "")
try:
    d = json.loads(raw)
except Exception:
    print("QUOTA_UNREADABLE")
    sys.exit(2)
rows = {m.get("model_name"): m for m in d.get("model_remains", [])}
g = rows.get("general")
if not g:
    print("QUOTA_NO_GENERAL_ROW")
    sys.exit(2)
interval = int(g.get("current_interval_remaining_percent", -1))
weekly = int(g.get("current_weekly_remaining_percent", -1))
end_ms = int(g.get("end_time", 0) or 0)
weekly_end_ms = int(g.get("weekly_end_time", 0) or 0)
now = time.time() * 1000
def iso(ms):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ms / 1000)) if ms else "?"
low = (0 <= interval < 25) or (0 <= weekly < 10)
advisory_only = os.environ.get("WINDOW_CHECK_ADVISORY", "1") == "1"
break_ = low and not advisory_only
if break_:
    decision = "break"
elif low:
    decision = "continue (advisory: cloud quota low — local primary unaffected)"
else:
    decision = "continue"
out = {
    "interval_remaining_pct": interval,
    "weekly_remaining_pct": weekly,
    "interval_resets_at": iso(end_ms) if end_ms else None,
    "interval_resets_in_min": round(max(0, end_ms - now) / 60000, 1) if end_ms else None,
    "weekly_resets_at": iso(weekly_end_ms) if weekly_end_ms else None,
    "cloud_quota": "low" if low else "ok",
    "advisory": advisory_only,
    "decision": decision,
}
print(json.dumps(out))
sys.exit(10 if break_ else 0)
PY
}

case "${1:-}" in
  --json)
    read_quota | summarise
    exit $?
    ;;
  --wait)
    while :; do
      out=$(read_quota | summarise); rc=$?
      echo "$out"
      if [[ $rc -ne 10 ]]; then exit 0; fi
      reset_in=$(echo "$out" | python3 -c "import json,sys; print(int(json.load(sys.stdin).get('interval_resets_in_min') or 5))")
      sleep_for=$(( reset_in * 60 + 30 ))
      if (( sleep_for < 60 )); then sleep_for=60; fi
      if (( sleep_for > 5400 )); then sleep_for=5400; fi
      echo "sleeping ${sleep_for}s until the quota window resets..."
      sleep "$sleep_for"
    done
    ;;
  *)
    out=$(read_quota | summarise); rc=$?
    echo "$out"
    if [[ $rc -eq 10 ]]; then
      echo "DECISION: take a break (sleep until the interval resets, then resume)"
    elif [[ $rc -eq 0 ]]; then
      if echo "$out" | grep -q '"cloud_quota": "low"'; then
        echo "DECISION: continue — cloud quota is low but this is advisory only (local cluster primary; cloud is fallback)"
      else
        echo "DECISION: continue to the next sprint"
      fi
    else
      echo "DECISION: quota unreadable — continue cautiously (avoid a long unattended run)"
    fi
    exit $rc
    ;;
esac
