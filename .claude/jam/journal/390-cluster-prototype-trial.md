---
journal_kind: narrative
phase: execute
sub_phase: null
unit: null
date: 2026-12-21T13:00:00Z
agent: none
model_used: claude-code coordinator; live tests against cloud LiteLLM + 4-node local inference cluster
dispatch_mode: coordinator
artefact_sha: pending
state_sha: pending
committed: true
status: complete
verdict: PASS
plan: null
plan_verdict: null
---

# Local inference cluster prototype trial + harness benchmark — 2026-12-21

Owner asked (AFK, two days at work) to coordinate with the local-inference-cluster
agent, prototype Roost on the cluster for compute, run real trials, and build harness
benchmark evidence. Work so far (still ongoing as the cluster agent brings an
endpoint back):

## Coordination

- Direct Paseo messages to cluster agent `545e7fad` (which was bringing up
  DeepSeek-V4.1-Flash-W4A16 TP=4 and Qwen3-32B-W4A16 TP=4 on thunderbird1..4).
- Took a 60-minute GPU window (11:56–12:40 UTC) for the Qwen3 endpoint
  `http://192.168.0.67:8093/v1` (model id `/home/vality/models/Qwen3-32B-W4A16`).
- Flaggd to the cluster agent that the launch had tool calling OFF (`--tool-call-parser`
  missing) and the `qwen3` reasoning parser was needed; it relaunched with
  `--enable-auto-tool-choice --tool-call-parser hermes --reasoning-parser qwen3`.
- The original cluster agent became wedged in an `API Error: 405 405` loop (LiteLLM
  receives an Aliyun WAF HTML "405 blocked" page from the MiniMax upstream for its
  ~48k-token session body; small fresh-session probes are 200; its `inkling-2-mini`
  fallback was down). Reload and `/compact` both still hit 405. Logged to
  `.claude/questions_for_user.md`; spawned a successor agent `024273c` with a full
  written brief (`/var/tmp/cluster-successor-brief.md`).
- Cluster vLLM crash during the trial: twice the Qwen3 TP=4 engine died with
  `Running: 2-3 reqs, Waiting: 1 reqs` → `shm_broadcast ... 60 s` ×4 →
  `RPC call to sample_tokens timed out` → `EngineDeadError`. After a crash the
  API-server process lingered holding ~110 GB/node; the exact PIDs this session
  started were stopped and all four nodes returned to ~1 GB used / 120 GB free.
  Successor's hypothesis: in-inference Triton JIT compile of the W4A16 skinny-GEMM
  kernel at a new decode batch size stalls a rank on the NCCL all_gather.
- Cluster is now being diagnosed by the successor; Roost runs cloud-only until it
  reports a stable endpoint.

## What the cluster run exposed in Roost (all fixed + regression tests)

1. `config.route` / `providers.resolve` truncated slash-bearing model ids
   (`/home/vality/models/...` → `home/vality/...`, HTTP 404). Now only a configured
   provider name or an `openai`/`anthropic` kind prefix is stripped.
2. vLLM reasoning parsers emit `message.reasoning`, not `reasoning_content` — read both.
3. `prompt_tokens` was counted once per activation while `cached_tokens` was summed per
   turn → impossible cache-hit ratio (>800%%). Prompt tokens are now summed per turn
   from provider usage (local context estimate only as fallback).
4. A provider outage (HTTP 500 / connection refused) was recorded as an empty turn and
   put the whole flock into a degeneracy cooldown. Activations that fail before any
   model turn (`error`/`timeout`, 0 turns) no longer feed the degeneracy detector.
5. A read-only + `yield` activation was scored as an "empty turn" → cooldown. TurnRecord
   now carries the tool-call count; any tool call means the turn is not empty.
6. Steward normalizer: `auth.os_users: [operator]` (a list) failed validation; it is
   now coerced to a mapping.
7. New `run.concurrent_max` global activation cap (FIFO slot queue in `AgentRunner`,
   all trigger paths): the cluster engine died at 2–3 concurrent requests and mention
   cascades previously bypassed the scheduler's cap.

## New tooling

- `scripts/bench_harness.py`: raw endpoint throughput (concurrency 1..N, tool-call
  probe) + live 3-bird room trial metrics (wall time, turns, tool calls, tokens, cache
  hits, board progress, health) with JSON + markdown output.
- `tests/test_live.py` / `scripts/calibrate.py`: `ROOST_LIVE_CONTEXT_SIZE`,
  `ROOST_LIVE_ACTIVATION_SECONDS`, `ROOST_LIVE_MAX_OUTPUT_TOKENS` env knobs; live
  tool-call round trip uses `max_tokens=600` for reasoning-parser endpoints.

## Evidence

- Cloud DeepSeek-Flash (LiteLLM :4000): raw 66.6 / 148.0 / 278.8 tok/s agg at conc
  1/2/4; 3-bird room trial clean: 15 turns, 14 tool calls, 2 posts, 31 s, 88.9 % cache
  hit, both tasks done; two-round trial: birds self-extended the board (#3 audit task)
  and verified each other's evidence, all healthy.
- Cluster Qwen3-32B TP=4 (:8093): raw 16.7 / 31.3 / 56.6 agg tok/s at conc 1/2/4;
  provider shape tests (OpenAI text+tool, Anthropic) PASS; single-bird `say`
  activation PASS; two-bird room both birds posted then engine crashed.
- Cloud live suite 12/12 PASS after the fixes (`/var/tmp/roost-live-cloud-1221.log`).
- Non-live suite: 350 passed (`-m "not live"`).

## Files

Docs: `docs/live-validation.md` (cluster trial + benchmark section, clean cloud room
numbers, crash evidence), `docs/user.md` / `docs/architecture.md` (concurrency cap),
`CHANGELOG.md` `[Unreleased]`. Commits `6523caa`, `5907b15`, `8dc4e0c`, `098dd71`,
`eb3178f`, `65b18f3`, `978c4d3`, `4983954`, `35a6ac1`, `771ccdf` on `main` (pushed).
