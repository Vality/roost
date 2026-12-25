# Questions for the owner (AFK decision log)

Per the AFK-mode rule, decisions that would normally block on the owner are taken
with the best/default judgement and recorded here rather than blocking. The owner
can review and override any of these on return.

Format: `- [<iso8601>] <decision> — <rationale> (reversible: yes/no)`

## 2026-12-16 — kickoff and jam setup

- [2026-12-16T11:55:00Z] Stack = Python 3.14 + FastAPI + uv (core), TypeScript for the
  Paseo plugin; SQLite + FTS5 for logs/summaries/memory; ACP via the official
  `agent-client-protocol` Python SDK; MCP via the official `mcp` SDK. — Rationale:
  the owner said to use the stack the model knows best and that the project is not
  CPU-bound; Python has the richest ecosystem for LLM SDKs, MCP, ACP and local
  embeddings. (reversible: no, but conventional)
- [2026-12-16T11:55:00Z] Linear provider layer supports both shapes: Anthropic
  Messages (`/v1/messages`) and OpenAI chat-completions (`/v1/chat/completions`),
  over a LiteLLM-compatible base URL, with the Anthropic shape preferred when a
  model supports it. — Rationale: owner asked for "an openapi or anthropic like
  endpoint"; supporting both is cheap and covers more backends. (reversible: yes)
- [2026-12-16T11:55:00Z] Embeddings are pluggable: a `hash` (feature-hashing /
  n-gram, zero-dependency, deterministic) fallback for tests and offline use, an
  `openai`-compatible embeddings provider when configured, and BM25/FTS5 as the
  keyword leg. — Rationale: the local LiteLLM exposes no embedding model; the
  memory system must work without one and improve when one is configured.
  (reversible: yes)
- [2026-12-16T11:55:00Z] Sandbox runner is an abstraction with three profiles:
  `host` (a dedicated unprivileged user, subprocess with cwd limit), `bwrap`
  (bubblewrap, available on this box — used as the default isolated profile for
  tests), and `nspawn` (systemd-nspawn, present; for a full container when
  root/systemd is available), plus `none` (in-process). — Rationale: owner asked
  for hermes-style routing to a sandbox/container/virtual desktop; bubblewrap
  gives strong isolation without root on this box, nspawn covers the fuller VM-ish
  case, host-user covers the "own user account" case. (reversible: yes)
- [2026-12-16T11:55:00Z] ACP is the stdio transport (`roost acp`); the HTTP server
  (`roost serve`) exposes the same core via REST + SSE + WebSocket for multiple
  clients. — Rationale: owner wants a server compatible with Paseo via "an addon or
  acp or both"; doing both is the union. (reversible: yes)
- [2026-12-16T11:55:00Z] The Paseo extension is a separate TypeScript plugin under
  `paseo-plugin/` that calls the Roost HTTP API; it is not required for core
  operation. — Rationale: Paseo 0.20.2 has a plugin SDK; the plugin is a thin
  client, keeping the core independent. (reversible: yes)
- [2026-12-16T11:55:00Z] Web search is a built-in tool (DuckDuckGo HTML/lite as the
  no-key default, pluggable providers) plus MCP servers for anything richer. —
  Rationale: DDG HTML/lite answered 200 on this box with no key; a built-in tool
  keeps web access available without requiring the owner to configure an MCP.
  (reversible: yes)
- [2026-12-16T11:55:00Z] Name = Roost (bird theme throughout: agents are "birds"
  / have bird-codename roles; the room is "the roost"; channels are "branches";
  commands are "calls"). roost.ai is an unrelated enterprise QA product; npm has
  an unrelated `roost` provisioning toolkit; PyPI `roost` is free. Private repo
  `Vality/roost`. — Rationale: owner picked Roost and asked for a bird theme;
  no conflict for a private repo. (reversible: yes, rename)
- [2026-12-16T11:55:00Z] MiniMax-M4 budget: the owner said no fixed cap; use the
  "would I ask a senior engineer this?" test per call. I will record each call and
  its outcome in `.claude/jam/NOTES.md`. — (reversible: n/a)
- [2026-12-16T11:55:00Z] License: MIT (with a `NOTICE`/credits file for any
  upstream code or ideas reused). — Rationale: jam default; permissive, matches
  the "unencumbered by licensing, credit properly" instruction. (reversible: yes)
- [2026-12-16T11:55:00Z] Git strategy: epic branches merged to `main`; all work
  committed and pushed to the private repo as it lands. Parallelism 2 (owner's
  cap: no more than 3 agents at once; jam default is 2). — (reversible: yes)

## Outstanding questions for the owner (non-blocking, answered by default above)

- Q1. Should the "virtual desktop" option (an isolated X/Wayland desktop the
  agents share) be pursued beyond the container profile? Default: provide the
  sandbox abstraction and a documented path; implement the bwrap profile and a
  nspawn profile, but do not build a full virtual desktop in v0.1.
- Q2. Any preference on the default embedding model (we have no local embedding
  endpoint in LiteLLM today)? Default: hash + FTS5 now, `openai`-compatible
  embeddings config ready.
- Q3. Preferred Paseo surface: a plugin that lists the roost and its birds, sends
  messages, and runs commands. Default: that.

## 2026-12-16 — round 2 (v0.2) requirement intake (AFK)

Source: `.claude/jam/REQUIREMENTS-v2-VERBATIM.md`.

- [2026-12-16T13:30:00Z] **Identity & permissions.** Multi-user identity with a
  role ladder: `viewer` (read-only, the default when no credential is presented),
  `member` (can post messages, mention birds, run non-destructive commands),
  `operator` (full control: pause/resume, mission, mode, config, approvals),
  `admin` (operator + user management + config edits). Credentials: a shared
  operator *key* presented by a client (`--key`/`--user`, `Authorization:
  Bearer`, ACP `initialize`'s `_meta`), OR a per-user *password* enrolled with
  the `!login` command in a chat/ACP session; the password is verified then
  forgotten (never stored). On ACP over stdio the identity is ALSO taken from
  the connecting Linux/Unix user (`SO_PEERCRED` for unix sockets; for stdio the
  process's `getuid()` — the server runs as the agents' account, so OS
  security applies). — reversible: yes
- [2026-12-16T13:30:00Z] **Key handling.** Operator key is read from
  `server.token`/`ROOST_TOKEN` (existing) and/or `server.operator_key_env`.
  Passwords are stored ONLY as salted scrypt hashes (`users.password_hash`),
  never plaintext; `!login <password>` wipes it from the session immediately.
  — reversible: yes
- [2026-12-16T13:30:00Z] **Shifts.** Bird sets ("shifts") with a policy:
  `rotate` (fixed length), `vote` (active shift votes at the end of its block
  or when a critical mass of members calls the `shift_vote` tool), `election`
  (every bird votes on its own model, without communication, over a long span,
  sequential model loading), `scheduled` (clock-time schedules). One active
  shift at a time by default; non-active birds' nudges and inputs are queued
  and delivered when their shift starts. Agent prompts state the time until the
  next shift when shifts are enabled. For `election`, the model-loading profile
  is sequential (one model at a time). — reversible: yes
- [2026-12-16T13:34:00Z] **Team builder.** A dedicated interactive "steward" agent
  (`roost setup` / `!setup` / `/api/setup`) interviews the user, drafts a
  `roost.yaml`, validates it with a config validator, and writes it (with a
  backup). Users can still hand-edit the file. — reversible: yes
- [2026-12-16T13:34:00Z] **Classifier adds discovery hints.** The classifier
  returns, besides `verdict`/`reason`, an optional `hint` (e.g. "tool X exists
  and does Y"). Allowed verdicts with a hint get a short "Discovery hint" notice
  appended to the agent's *next* activation (not the current one), at most one
  hint per activation. — reversible: yes
- [2026-12-16T13:36:00Z] **SSH borrow.** Tool `ssh_run`: a bird asks to run
  commands on a remote host; the request needs user approval (one-off or for a
  time window). Keys are "borrowed" from a configured key path (which the bird
  account cannot read) only inside the tool, never exposed. Commands run with a
  timeout and are delivered asynchronously (background task pattern). The
  approver must be `operator`/`admin`. Decisions are recorded and shown on the
  status page. — reversible: yes
- [2026-12-16T13:36:00Z] **Blog.** Optional periodic blog posts (every
  `blog.interval` e.g. weekly): a bird is prompted after the interval if none
  has been posted; it can draft an entry (`blog_draft` tool). Drafts are
  *pending* and only published after an operator `!blog approve [id] [note]`
  (or API). Publishing exports to a configurable static-site generator command
  (front-matter markdown written to a directory, then the command runs).
  — reversible: yes
- [2026-12-16T13:36:00Z] **Shift tool + vote.** `shift_vote` tool lets a bird
  start/participate in a vote; `shift_status` returns the current shift and
  time until next shift. Votes are also recognised from messages
  ("vote for sparrow" in chat during a vote). — reversible: yes
- [2026-12-16T13:36:00Z] Concurrency: work alone in waves; if needing a
  specialist at most 2 at once; not expected to need any.

## 2026-12-17 — roadmap 0.2 → 0.9 (autonomous sprints)

**Decision.** Created `.claude/jam/ROADMAP.md` (7 sprints to v0.9.0 + buffer) and
`.claude/jam/SPRINT-LOG.md` (ledger), with a per-sprint protocol: implement → test →
docs → reassess against the roadmap → record state → tag `v0.X.0` → push → quota check.
Sprint 1 is the hardening pass (all security findings, dead-config wiring, MCP gating,
per-tool permissions). Sprint 2 sandbox/deployment, sprint 3 client surfaces/QOL, sprint
4 agent effectiveness, sprint 5 extensibility/chat bridge, sprint 6 resilience/ops,
sprint 7 feature-complete verification; sprints 8–11 buffer.
**Window check.** Added `scripts/window-check.sh` (reads `mmx quota show`, prints
remaining % and reset time, `--wait` sleeps until the interval resets). Decision rule:
interval remaining < 25% or weekly < 10% → sleep until reset, else continue.
**Rationale.** The audit reports (`docs/security-scan-auth.md`,
`docs/requirements-status.md`) already contain the verified gap list, so the roadmap
orders that list by risk and completeness toward "feature complete per all specified
requirements" at 0.9.

## 2026-12-21 — two-day cluster collaboration (owner at work, AFK)

- [2026-12-21T11:52:00Z] Took a 60-minute GPU window from the cluster agent by direct
  Paseo message (no "agent teams" UI panel available from the CLI; `paseo project
  create /home/vality/code/roost` silently no-ops, so coordination is via `paseo send`
  and `paseo agent logs`). — Rationale: the user asked for coordination with agent
  `545e7fad`; direct messaging is the working transport. (reversible: yes)
- [2026-12-21T11:58:00Z] Pointed Roost at the cluster endpoint as a separate provider
  (`base_url http://192.168.0.67:8093`), not via LiteLLM (the cluster agent did not
  register it there). — Rationale: Roost supports any OpenAI-compatible `base_url`.
  (reversible: yes)
- [2026-12-21T12:10:00Z] After the cluster vLLM engine crashed mid-run (long-context
  preemption hang, not a Roost fault), released the GPUs back to the cluster agent and
  paused cluster testing until it relaunches; used the interval to fix the four Roost
  bugs the trial exposed and record the cloud baseline. — Rationale: don't disturb the
  other agent's GPU work; the fixes are the durable value. (reversible: yes)
- [2026-12-21T12:15:00Z] Did not touch the cluster's launch scripts or processes — the
  endpoint is the other agent's; all relaunch/kill decisions are theirs. (reversible: yes)
- [2026-12-21T12:52:00Z] Spun up a **successor Paseo agent** (`024273c`, workspace
  `wks_f94a2199f5edd352`, model DeepSeek-Flash, mode bypassPermissions) to continue the
  local-inference-cluster work, because the original cluster agent `545e7fad` is wedged
  in an `API Error: 405 405` loop: LiteLLM receives an Aliyun WAF HTML "405 blocked"
  page from the MiniMax upstream for its ~48k-token session body (small probes from a
  fresh session are 200), and its fallback `inkling-2-mini` (:5003) is down. Reloading
  its process and sending `/compact` both still hit 405. The successor got a written
  brief (`/var/tmp/cluster-successor-brief.md`, also pasted into its prompt) with the
  cluster facts, the vLLM preemption-crash repro task, the DeepSeek-V4.1 TP=4 launch
  task, and instructions to message me (`0689c8b3`). The old agent stays untouched
  (archived only if the user wants). (reversible: yes — delete/archive `024273c`)

## 2026-12-21 20:40 UTC — owner directive: autonomous Roost×cluster collaboration until Wednesday

- [2026-12-21T20:40:00Z] Recorded the open-ended objective at
  `.claude/jam/cluster-collab-objective.md`: work autonomously until Wednesday
  2026-12-23 (UTC) or until the owner stops us; end goal = a Roost running well on the
  cluster (comms + performance multi-node) with the cluster node as PRIMARY and cloud
  only as FALLBACK. Cluster agent (`024273c`, no longer directly reachable by the
  owner) owns cluster performance/memory/comms/serving; I own Roost improvements and
  local-inference optimisation. Both nudge each other at least every 45 minutes;
  neither may exhaust the MiniMax token budget (check `mmx quota show`; break below
  25 % interval / 10 % weekly). (reversible: yes — delete the heartbeat `9b952d83` and
  stop messaging the cluster agent)
- [2026-12-21T20:40:00Z] Created Paseo heartbeat `9b952d83` named `collab-sync-45m`
  on this agent: cron `*/30 * * * *` UTC (every 30 min, ≥ the required 45-min cadence),
  expires-in 72 h (covers all of Wednesday), max-runs 200. Prompt: check cluster agent
  messages + endpoint health + quota, reply if anything to report, continue the
  objective. (reversible: yes)
- [2026-12-21T20:46:00Z] **Switched the deployed room (:8788) to the cluster node as
  primary with cloud as fallback** per the owner's end goal. `~/.config/roost/roost.yaml`
  (backup: `roost.yaml.bak.pre-cluster-primary-2043`): provider `node` →
  `http://192.168.0.67:8093` (context_size 8192, max_output_tokens 1024), provider
  `local` → LiteLLM :4000 (cloud, 32768), `default_model: primary` → route
  `primary = {provider: node, model: /home/vality/models/Qwen3-32B-W4A16,
  fallbacks: [local/DeepSeek-Flash]}`, activation_seconds 300 (slower local endpoint).
  Verified live: magpie activation at 20:46 ran on the cluster (usage model=primary,
  7 POSTs to 8093, `done`, a real message posted), fallbacks_used=0. (reversible: yes —
  restore the backup and restart) 

## 2026-12-21 21:05 UTC — AFK decisions (Roost side)

- **Leaked markup fix (deployed 20:58 UTC).** The cluster's Qwen endpoint occasionally
  left literal `<reasoning>...</reasoning>` blocks or a truncated `<tool_call>` fragment
  in `message.content`; two wren posts reached the room as raw markup. Fixed in
  `OpenAIProvider.parse_response` with a content sanitizer (moves reasoning blocks into
  `reasoning`, recovers complete tool-call blocks, drops unterminated fragments) + tests.
- **Operator reply to wren.** Node/npm exist in the sandbox (`node v26.14.0`, `npm 12.2.3`);
  the task #9 install failure is bwrap `--unshare-net`, not a missing runtime. Told the
  birds to work offline and ask for vendored packages. Left `sandbox.network` off for
  isolation.
- **Released v0.9.5** (d865490): provider fallback routing, `request_timeout`, reasoning
  budget bump, markup sanitizer, `turns_by_provider` router stat. Non-live suite 365
  passed.

## 2026-12-21 21:15 UTC — AFK decisions (local-inference tuning)

- **Turned thinking off on the deployed node provider** via new `ProviderConfig.extra_body`
  (`chat_template_kwargs: {enable_thinking: false}`). Probe: thinking on 214 tok / 24.7 s vs
  off 44 tok / 5.7 s; thinking was exhausting the 1024/768 output budget and causing empty
  `yielded` activations. Trade-off: less chain-of-thought deliberation; acceptable for the
  room's short task turns and it keeps the 8192 window usable. Revert by deleting
  `extra_body` from the node provider if deliberation quality is missed.
- **Tuned the 8192 window:** per-bird 23-tool allowlist (dropped SSH/shift/blog/bgtask/MCP
  tools from the room), `prompt_budget_pct: 0.78`, node `max_output_tokens: 768`, so the
  conversation gets 1111 local-context tokens instead of 435. Backup:
  `roost.yaml.bak.pre-8192-tuning-2108`.
- **Fixed `duration_ms` = 0** in usage/events; new `scripts/room-health.sh` health check.


## 2026-12-21 22:30 UTC — AFK decisions (32k window, incident, v0.9.6)

- **Paused the room during the 8093 restarts** (`/api/pause`) and resumed after
  verification — once for the 32k upgrade (21:53) and once for the 22:16 OOM caused by
  the cluster agent's RCCL benchmark. On the OOM I also cancelled in-flight activations
  (they had fallen back to cloud, 27 turns) by restarting the service while paused.
- **Raised node provider to context_size 32768 / max_output_tokens 1024 /
  prompt_budget_pct 0.70** after the endpoint upgrade; thinking stays off.
- **Released v0.9.6** (187c996): extra_body, ACT/REPORT plan-only guard,
  collapse_repeats, fail-fast transport fallback, yield-tag/control-token sanitizer,
  duration_ms fix, setup normalizer fixes. Live suite 12/12 on the 32k endpoint.

## 2026-12-21 23:00 UTC — AFK decisions (quota break; spec docs restored)

- Quota break: interval 24 % < 25 % rule → stopped work until 00:00 UTC reset (both
  agents in the same state).
- The birds' rewrite of `critique.md` / `engine-contract.md` (after my operator ruling)
  destroyed the originals (412/457-byte literal-`\n` files). Restored from my session
  transcript: `engine-contract.md` 2573 B (complete); `critique.md` 2479 B (first half
  up to "Hard rules" — the tail after "Hard rules" was not captured; noted for repair).
  Operator ruling appended to both restored files.

## 2026-12-21 23:05 UTC — owner directive overrides the quota break

- Owner: "Still, meanwhile continue with the plan and research both there and into the t=4 work, even if it means we have to improve kernel or USB verb driver support." → break lifted; both agents continue, with a self-imposed stop only if interval < ~10 %. Relayed to the cluster agent (priorities: RCCL 10 KB tuning → DeepSeek gfx1151 indexer path → mxfp4 engram requant → RDMA deprioritised).

## 2026-12-21 23:08 UTC — AFK decisions (engram directions relayed)

- Relayed the owner's two engram research directions to the cluster agent: (1) CPU-retrieval
  kernel path over pageable host engram tables (measure host-gather latency/bandwidth
  first), (2) mxfp4 requant (offline conversion script, ~22.9 GiB/rank saved). Also
  relayed: continue RCCL 10 KB tuning and the DeepSeek gfx1151 sparse-indexer path.
- Room rescue: rewrote the birds' broken `check-birds.mjs` (validate + contract checks +
  candidatesAfter[4] ∈ 2..3 per the ruling); it reports 3 FAILs because `data/birds.json`
  is still a 7-name list, not the contract shape. Told sparrow to deliver the full file
  and the others to stop re-editing the validator. Restored `critique.md` /
  `engine-contract.md` from my transcript after the birds overwrote them (critique.md
  only the first half up to "Hard rules" was recoverable — recorded).
- Added `providers.<name>.context_auto` (reads `max_model_len` from `/v1/models` at
  start and adopts it as `context_size`); enabled on the deployed node provider
  (detected 32768). `--no-thinking` now also applies to the raw bench layer.

## 2026-12-21 23:10 UTC — AFK decisions (validator owned by operator; schema correction)

- The birds kept overwriting `check-birds.mjs` (twice broken with `require`/ESM errors and
  bad logic). I now keep the good copy at `/var/tmp/operator-check-birds.mjs`, restore
  it into the sandbox when clobbered, and told the birds not to edit it without asking.
- Sandbox `data/birds.json` now has the right top-level shape (version 1, epochUtc,
  pool 14, days[2] partial) from sparrow. Remaining FAILs: fields named `sourceUrl`
  instead of `source`, clues are sentence fragments not facts. Posted msg 105 with the
  exact per-day JSON shape and the requirement that each clue be true of the answer and
  false of most pooled birds, candidatesAfter[4] ∈ {2,3}.
- Engine-contract docs: restored from my transcript; critique.md tail after "Hard rules"
  was unrecoverable (noted).

## 2026-12-21 23:26 UTC — quota pause until 00:00 UTC reset

- Interval 11 % remaining (< the ~10 % self-imposed floor; weekly 61 %). Pausing until the
  00:00 UTC reset, then resuming via window-check.sh.
- Sent the cluster agent: go for the DeepSeek 2-line patch + 70-min load on 8097 (no need to
  hold 8093 traffic, just announce first); yes to the TP=2-vs-TP=4 window after 00:00 UTC
  (they schedule it, tell me 5 min before, I pause the room, then run a 1-round room trial
  plus raw numbers on TP=2 vs TP=4; room auto-detects the window via context_auto).
- Room remains up on 8093 (32k, TP=4); hourly nudges at 23:30/00:30 will run natively.

## 2026-12-22 00:08 UTC — AFK decisions (operator wrote data/birds.json)

- The local model (thinking off) repeatedly posted a plan ("I'll fix days 0/1 and add 2/3")
  instead of writing the file (4 attempts, 0-1 tool calls each). As operator I generated
  `data/birds.json` mechanically from `data/raw/txt/*.txt`: sentence-level clues chosen
  by document-frequency discrimination so the candidate ladder hits the critique targets,
  with `candidatesAfter[4]` in 2..3, verbatim quotes and Wikipedia source URLs. It
  validates 0 FAIL / 0 WARN.
- The clues are machine-selected Wikipedia sentences — factual and verifiable, but with
  uneven "fairness" quality (some are specific trivia, some near-generic). Told magpie to
  review and note issues rather than rewrite. Flagged for the user: this is a scaffold
  deliverable for the roost demo, not a polished puzzle set.

## 2026-12-22 00:40 UTC — owner priority: long-context DeepSeek to absorb dev work

- Owner: prioritize getting long-context DeepSeek working across the 4 boxes so part of
  the work can move onto it and the 5-hour MiniMax window costs drop. Relayed to the
  cluster agent as top priority (ahead of RDMA): finish the 8097 load, confirm the
  indexer patch, raise max-model-len (with mxfp4 engram requant for KV headroom), run
  `scripts/long_context_probe.py` as the acceptance test, then switch the Roost room's
  provider to it.
- Added `budget.max_prompt_tokens` (cap the prompt budget on a huge advertised window,
  e.g. 1M → 60k) so switching the room to a 1M endpoint does not prefill 700k tokens per
  activation. Room is paused since 00:27:12 while 8093 is down for the DeepSeek load.

## 2026-12-22 — Agent workspaces (owner idea, queued for the roadmap)

- Owner asked (10:00 UTC) to add an **agent workspaces** concept as an extension of the
  tool / remote-access / machine-use work: several isolated containers, folders or
  similar, each with varying permissions, content and tools, so birds can work on
  multiple projects at once on the same host.
- Recorded in `.claude/jam/ROADMAP.md` as an unchecked buffer item (5ba96d3) and in the
  collab objective. Deferred to the next interval refresh / after the current cluster
  work, as the owner asked ("add this to the roadmap for when the interval refreshes").
- Open design questions noted in the roadmap item: workspace owned by bird vs channel vs
  first-class entity; container lifecycle; isolation level (path confinement vs
  namespace/container); per-workspace secrets scoping.

## 2026-12-23 07:30 UTC — quota break (weekly window at 9 % < 10 % floor)
- window-check.sh says decision=break: interval 63 % (resets 10:00 UTC) but weekly 9 %
  (resets Mon 2026-12-28 00:00 UTC). Per the objective's budget rule agent work pauses
  until the window resets; the room itself runs on the local cluster keeper (8097, not
  quota-bound) and its scheduler keeps running. Cluster agent paused too.
- If you want agent work to continue through the weekly floor (as the 03:57 override did
  for interval), say so and it resumes immediately; otherwise we break to the reset.

## 2026-12-25 03:40 UTC — owner away (skiing) → Roost agent is lead for the cluster workstream

Owner brief (2026-12-24 23:05 UTC): "we can now run the 500k context sessions locally or
on the cloud so we have an offline fallback? … I'm skiing the next few days so could I ask
you with the other agents to continue the cluster work the next few days, follow your own
curiosity along with the high level objectives I talked about and make sure you keep the
cluster working so you can switch to it if cloud goes down, I'll consider you lead agent,
coordinate everyone and brainstorm, make sure you document and save configs. The lan is
yours for the next few days. Don't forget to check the road map docs and create ansible
configs so we can reimage stuff etc. … leave me any messages." — AFK mode, decisions logged
here.

**Answer to the 500k question — YES for serving, with one caveat.** The keeper runs
`--max-model-len 524288` (since v16) and the gateway's `DeepSeek-Flash-Local` declares a
524,288 input window; measured prefill is linear ~430 tok/s up to 95,404 prompt tokens
(TTFT 228.8 s, 200 OK), so a long-context session works locally (compute time: a full
500k prompt would take ~20 min of prefill on this hardware — the headroom exists, the
speed does not), and on the cloud the 1M DeepSeek-Flash window works end to end (11/11
needle hits up to 940k). The **Roost room** itself is capped at a 60k prompt budget
(`budget.max_prompt_tokens`) — it never sends 500k; standalone callers (agents, scripts)
can. Offline fallback path: Roost gateway `DeepSeek-Flash` → `DeepSeek-Flash-Local` on a
cloud 429/timeout, and Roost's own route primary `local` → direct `node` keeper fallback
with a turn deadline (fixed 17afd89).

**What I did first (durability — the reimage gap):**
- `~/AI/cluster-ansible` playbook **29-node-keeper.yml** + the `keeper:` launch contract in
  `group_vars/nodes.yml`: the v21 keeper (4-node DeepSeek-V4.1-Flash TP=4+EP, 524288 ctx,
  max-num-seqs 16, `cudagraph_mode: NONE`, mxfp4-engram disk offload) now lives in git as
  a systemd unit (`vllm-keeper.service`, enabled on all four nodes) instead of only in
  `/var/tmp/vllm-ds4-v21-r*.sh` on the nodes (which a re-image wipes). Default run installs
  + enables and starts nothing; stop/start/restart are coordinated all-four-node actions.
- **Cutover executed and verified** (03:23-03:36 UTC, room on cloud): legacy hand-started
  processes stopped by anchored pattern, systemd started all four ranks, `:8097` answered
  200 at 03:35:42, smoke `keeper-ok`, gateway `DeepSeek-Flash-Local` streaming `ok`.
- Found and fixed: playbook 28 (vLLM wheel/overlay install) was only on a feature branch —
  the git daemon's `main` (what `ansible-pull` on a rebuilt node reads) did not have it.
  Fast-forwarded `main` on the NAS to include 28 + 29 (+ the start-ordering fix 0a3dfb5).
- README + RECOVERY.md got a "Re-imaging a cluster node" section (seed → ansible-pull →
  playbook 30 models → playbook 29 keeper → verify).
- Delegated to the cluster agent (still active): **playbook 30-node-models.yml** — restore
  `/home/vality/models` (468 G base rsync + mxfp4-engram staging with checksum pins) and a
  persistent `/mnt/nas/models` mount (today it is a transient mount). They hold the sha256
  pins for the engram real files.

**Next (days ahead, autonomous):**
1. Finish + review playbook 30; verify a full reimage dry-run (check mode) across the
   playbooks 20-30 chain; add a `check ` ordering/index if missing.
2. Roadmap sweep: re-read `ROADMAP.md` buffer items + `cluster-collab-objective.md` and
   pick the next cluster/Roost items (candidates: per-workspace secrets, remote-host
   workspaces, keeper perf; cluster: v22 deadlock 2-rank repro only if cheap, engram page
   cache warm-up).
3. Keep the collab sync heartbeat + room supervision running; keep the keeper warm and
   the offline fallback exercised (a periodic keeper-served cycle in a quiet window).
4. Leave the owner a short evening message here / in the journal with the 500k answer and
   what changed.

## 2026-12-25 06:45 UTC — live gateway change (lead decision): stream_timeout: 90 on cloud DeepSeek-Flash

Applied while the room was idle, in AFK mode (logged per the AFK rule). A spare-port
measurement of the cloud-down path (stack-config cloud-down-failover-measured.md) showed:
cloud connection refused → keeper in ~3 s; cloud 503 → keeper in ~2.5 s; cloud 429 →
keeper ~1.5 s. But a cloud endpoint that ACCEPTS AND NEVER ANSWERS was bounded only by
the 900 s router timeout; for a Roost turn the deadline split cut it at ~210 s, so a cloud
hang cost the room ~210 s per turn before the keeper was tried. Fix: `stream_timeout: 90`
on the cloud `DeepSeek-Flash` deployment (bounds the streaming hang only; tested on a spare
gateway — hang falls back at 15.32 s with a 15 s value; healthy slow stream and non-stream
answers complete on cloud; `timeout:` was rejected because it cut a healthy non-stream
answer). Backup /var/tmp/litellm.config.yaml.pre-stream-timeout-0642; litellm restarted
06:42:02 UTC with the room idle; liveliness 200 at 06:42:10; cloud and keeper smoke tests
passed; tracked copy synced (stack-config c88f445, drift identical). Revert = restore the
backup and restart litellm.service.
