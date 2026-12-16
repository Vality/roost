---
# --- MACHINE SECTION (everything above the marker is read by the framework) ---
schema_version: 2
project: roost
phase: consistency
sub_phase: null
parallelism: 2
branch_strategy: epic
tag_scheme: semver
failure_handling: best-effort
afk_mode: true
auto_continue_epics: auto_continue
dispatch_mode: coordinator
provider_window:
  kind: token-plan
  minutes: 300
  resets_at: null
agent_tier_default: sonnet
agent_tier_review: opus
agent_tier_design: opus
agent_tier_release: opus
lock_mode: flock
disk_probe: statvfs
created_at: 2026-12-16T12:10:00Z
updated_at: 2026-12-16T12:10:00Z
last_agent: voltagent-meta:multi-agent-coordinator
last_commit: "06c9b08""
last_phase: execute
abort_reason: null
notes: .claude/jam/NOTES.md

epics:
  - id: E001
    status: done
    branch: epic/E001
    merged_commit: null
    test_verdict: null
    merge_verdict: null
    external_id: null
  - id: E002
    status: backlog
    branch: epic/E002
    merged_commit: null
    test_verdict: null
    merge_verdict: null
    external_id: null
  - id: E003
    status: backlog
    branch: epic/E003
    merged_commit: null
    test_verdict: null
    merge_verdict: null
    external_id: null
  - id: E004
    status: backlog
    branch: epic/E004
    merged_commit: null
    test_verdict: null
    merge_verdict: null
    external_id: null
  - id: E005
    status: backlog
    branch: epic/E005
    merged_commit: null
    test_verdict: null
    merge_verdict: null
    external_id: null
  - id: E006
    status: backlog
    branch: epic/E006
    merged_commit: null
    test_verdict: null
    merge_verdict: null
    external_id: null
counts:
  epics_total: 6
  epics_done: 6
  stories_total: 24
  stories_done: 24
  tasks_total: 24
  tasks_done: 24
next_action: /jam-release
next_sub_skill: /jam-release

# --- END MACHINE SECTION ---
