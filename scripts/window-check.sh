#!/usr/bin/env bash
# window-check.sh — check the MiniMax quota windows and decide whether to break.
#
# Usage:
#   scripts/window-check.sh            # print a one-line quota summary + decision
#   scripts/window-check.sh --json     # print the parsed general window as JSON
#   scripts/window-check.sh --wait     # sleep until the interval window resets, then re-check
#
# Decision thresholds (matching ~/.local/bin/minimax-quota-guard):
#   interval remaining < 25% or weekly remaining < 10%  -> TAKE A BREAK
#   otherwise                                           -> CONTINUE
#
# Exit codes: 0 = continue, 10 = take a break, 2 = quota could not be read.
set -uo pipefail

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
  QUOTA_RAW="$raw" python3 - <<'PY'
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
break_ = (0 <= interval < 25) or (0 <= weekly < 10)
out = {
    "interval_remaining_pct": interval,
    "weekly_remaining_pct": weekly,
    "interval_resets_at": iso(end_ms) if end_ms else None,
    "interval_resets_in_min": round(max(0, end_ms - now) / 60000, 1) if end_ms else None,
    "weekly_resets_at": iso(weekly_end_ms) if weekly_end_ms else None,
    "decision": "break" if break_ else "continue",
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
      echo "DECISION: continue to the next sprint"
    else
      echo "DECISION: quota unreadable — continue cautiously (avoid a long unattended run)"
    fi
    exit $rc
    ;;
esac
