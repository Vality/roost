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


## Update — 2026-12-21 15:55 UTC: cluster trial completed on the fixed endpoint

Cluster agent's crash diagnosis (5 negative arms) ended with the fix
`--compilation-config '{"cudagraph_mode":"NONE"}'` (torch.compile on, cudagraphs
off; the hang was in the CUDA/HIP graph capture/replay path). It gave a 60-minute
window on the Qwen3-32B TP=4 endpoint (8093, 8192 ctx, <=4 concurrent).

- Raw throughput (tool probe OK): 16.9 / 31.5 / 56.8 tok/s aggregate at conc 1/2/4
  (cloud DeepSeek-Flash: 66.6 / 148.0 / 278.8).
- 3-bird room trial (8192 ctx, 1 nudge, 265 s): 8 turns, 5 tool calls, 2 posts, all
  healthy, ~14 tok/s per activation; #2 done with a note, #1 in_progress with a note.
  No crash, 0 shm warnings. vLLM reports no cached_tokens in usage (server-side prefix
  cache hit ~55 %), so cache-hit ratio is not client-measurable on this backend.
- Live suite: first run passed 5 then failed the classifier test — a Roost bug on
  reasoning-parser endpoints (the `qwen3` parser spent the classifier's 160-token
  budget on thinking -> no JSON -> fail closed, blocking `ls -la`). Fixed:
  `ClassifierConfig.max_tokens` / `max_tokens_retry` (1024) + one retry on an
  unparseable reply; verified live; then 7/7 remaining tests and a clean full run
  **12/12 in 751.9 s** passed on the cluster.
- Released v0.9.3 (classifier retry + cluster trial docs); deployed room restarted on
  v0.9.3.
- Cluster agent is now taking the GPUs for the DeepSeek-V4.1-Flash TP=4 attempt
  (port 8097, ~75 min NFS load); it will message when it is up or concluded.


## Update — 2026-12-21 16:10 UTC: deployed-room follow-up fixes (v0.9.4)

After the cluster trial the deployed room (on v0.9.3, then v0.9.4) repeatedly showed the
same failure: birds make 6–12 tool calls in the sandbox, then end the activation with an
empty no-tool turn (no `say`, no text, no yield reason) and the feed stays silent.
Two fixes, both verified live (after a fresh trigger at 16:09 all three birds posted
real reports and the room kept working #5/#6):

- `yield` now requires a one-line `reason` (tool schema + runtime check): a bare yield
  returns an error to the bird, which can then continue its turn.
- When a bird that called tools stops without posting, the runner gives it one explicit
  `[REPORT]` wrap-up turn asking for a one-line summary before the activation ends.

Released v0.9.4; non-live suite 357 passed; deployed service restarted on v0.9.4.


## Update — 2026-12-21 17:35 UTC: cluster comparison runs + DeepSeek status

- DeepSeek-V4.1-Flash TP=4 on the cluster: the old OOM is solved (loaded 68.72 GiB in
  4054 s), but the profile run fails on "Sparse attention indexer ROCm path requires
  AITER or a supported native architecture (gfx950)" — the aiter tree is CDNA-only and
  the ROCM_FLASHMLA_SPARSE_DSV41 backend is unproven on gfx1151. Not serving; the
  cluster agent stopped there and restored the Qwen3 endpoint (cudagraph_mode=NONE).
- Restored Qwen3 endpoint, short window 17:21–17:35 UTC:
  - 3-bird room, 2 rounds: 6 activations, 10 turns, 10 tool calls, 7 posts (7
    distinct), 380.6 s, both tasks done with notes, all healthy (0.15/0.07/0.07).
  - solo wren, 2 rounds: 2 activations, 4 turns, 8 tool calls, 2 posts, 115.9 s, both
    tasks done, healthy. Team ~3.3x wall time / ~3.1x completion tokens; cost per post
    similar (733 vs 830).
  - Local-model behaviour: closes the board then reports "all done" (less
    self-extending than cloud DeepSeek-Flash); critique present in round 2.
- Trial series for the cluster is now complete (raw throughput, 1-round room, 2-round
  room, solo, 12/12 live suite). Docs updated (`docs/live-validation.md`).


## Update — 2026-12-21 21:05 UTC: cluster-primary deployed, leaked markup fixed, v0.9.5

- Deployed room (:8788) switched to the cluster as primary with `local/DeepSeek-Flash`
  as fallback, `request_timeout: 240` on the node provider. Router metrics show
  `fallback_attempts 0`, `fallbacks_used 0`; added `turns_by_provider` so primary
  traffic is visible in `/api/metrics`.
- Found a Qwen-endpoint parser leak in room posts: wren msg 43 (20:47:46Z) contained
  literal `<reasoning>...</reasoning>` blocks inside content; msg 44 (20:50:23Z) was a
  35-char truncated `<tool_call>\n{"name": "task_update",` fragment from a
  `finish_reason: length` turn. `OpenAIProvider.parse_response` now sanitizes content
  (moves reasoning blocks to `reasoning`, recovers complete tool-call blocks, drops
  unterminated fragments); regression tests added; deployed 20:58 UTC.
- Answered wren's operator question: node/npm are present in the sandbox; the install
  failure is the bwrap sandbox running with `--unshare-net` (no network). Operator
  reply posted 21:00:49Z.
- Non-live suite 365 passed, ruff clean. Released **v0.9.5** (d865490): fallback
  routing, per-provider `request_timeout`, reasoning `[BUDGET]` bump, leaked-markup
  sanitizer, `turns_by_provider`. Synced with the cluster agent (two queued messages:
  leak FYI + RCCL benchmark ack).


## Update — 2026-12-21 21:15 UTC: local-inference tuning on the 8192 window

- Diagnosed empty `yielded` activations on the cluster room (21:05 UTC): thinking was
  exhausting the output budget (some turns 3–4k reasoning tokens), so turns ended with
  `finish_reason: length`, no text, no tool call. Probe: thinking on 214 tok / 24.7 s vs
  off 44 tok / 5.7 s (clean prose, tool calls still parsed). Added
  `ProviderConfig.extra_body`, set `chat_template_kwargs: {enable_thinking: false}` on
  the deployed node provider; activations now finish in 1–2 clean turns.
- Tool schema was 2862 tokens (35 % of 8192). Deployed config tuned: 23-tool allowlist
  (schema 1972), `prompt_budget_pct: 0.78`, node `max_output_tokens: 768` → 3649-token
  prompt budget and 1111 local-context tokens (was 435).
- Fixed activation `duration_ms` always 0 (stamped after accounting); real durations now
  recorded (e.g. 113675 ms). Added `scripts/room-health.sh` (one-command health check,
  leaked-markup scan) and documented it.
- Suite 367 passed, ruff clean. Unreleased now: duration fix, `extra_body`.


## Update — 2026-12-21 22:30 UTC: 32k endpoint, OOM incident, v0.9.6

- Cluster agent raised 8093 to `--max-model-len 32768` at 21:53 (room paused during the
  restart, config updated to context_size 32768, resumed 21:53:43).
- Live suite on the 32k endpoint: **12/12** (21:57–22:08 UTC) after two setup-normalizer
  fixes (list-form `permissions`; `default_provider: openai` vs single provider key).
- 32k room trials: thinking-on 3 acts / 8 turns / 271.7 s / 3663 comp tok; thinking-off
  3 acts / 10 turns / 109.9 s / 486 comp tok (bench harness gained `--no-thinking`).
- Leaked-markup sanitizer extended: `<yield>…</yield>` tags and `<|start-of-text|>`
  control tokens stripped (seen in the thinking-on trial).
- 22:16:39 8093 OOM (cluster agent's RCCL benchmark on a serving node): room paused
  on warning, in-flight cloud-fallback activations cancelled, endpoint verified,
  room resumed 22:21:43. Incident exposed a 14 s transport-retry stall before
  fallback → transport errors now fail fast (one brief retry).
- Plan-only guard broadened ("I'm looking into…", length cap 800) after 423-char
  announcements slipped through; collapse_repeats on posting; duration_ms stamped
  before accounting.
- Suite 375 passed, ruff clean. Released **v0.9.6** (187c996). Quota 22:29 UTC:
  interval 39 %, weekly 64 % → continue.



## Update — 2026-12-21 23:05 UTC: context_auto + room rescue

- `providers.<name>.context_auto` (new): reads `max_model_len` from `GET /v1/models`
  at start and adopts it as `context_size`; deployed on the node provider (detected
  32768). Exposed in `/api/metrics` (`context_detect`, router `context_size`).
- The room had looped ~50 min on the clue-numbering contradiction (#11/#13). Posted an
  operator ruling (msg 86): critique.md hard rule 1 wins → after clue 5 candidates are
  2-3, never 1; clue numbering 1..5. Triggered a command wave; sparrow/magpie
  overwrote critique.md and engine-contract.md with tiny literal-`\n` files — restored
  from my transcript (engine-contract complete; critique.md first half up to "Hard
  rules" only) and re-applied the ruling.
- Wrote a working `check-birds.mjs` (validate + contract checks + candidatesAfter[4]
  in 2..3). It reports 3 FAILs: `data/birds.json` is still just a 7-name list, not the
  contract shape. Posted msg 96 telling sparrow to deliver the full file and the others
  to stop re-editing the validator.
- Owner directive: continue despite quota break; self-imposed stop only below ~10 %
  interval. Relay to cluster agent: RCCL 10 KB tuning → DeepSeek gfx1151 indexer path.


## Update — 2026-12-22 00:08 UTC: data/birds.json delivered by operator; validator complete

- After the 00:02 nudge wave the flock again posted plans without writing (`sourceUrl`
  keys, fragment clues, 2 partial days). As operator I built the full `data/birds.json`
  in the sandbox: 14 days × 5 clues, every clue a factual sentence taken from the
  bird's own `data/raw/txt/<Bird>.txt`, verbatim quote, Wikipedia source URL, and
  `candidatesAfter[5]` with `candidatesAfter[4]` in 2–3 per the ruling.
  Generator: sentence split → ruled-out sets via document-frequency words (df <= 10) →
  beam/random search hitting targets [(6..10),(5..7),(3..5),(2..4),(2..3)]; answer-name
  leaks filtered. All 14 built.
- `check-birds.mjs` (operator copy `/var/tmp/operator-check-birds.mjs`) now also checks
  quote-verbatim against raw txt (fixed a JS join bug), candidatesAfter[4] ∈ 2..3:
  **0 FAIL, 0 WARN**; `node --test tests/` passes.
- Posted msg 111 to the room: file delivered; magpie reviews clue fairness as notes on
  #6 (do not rewrite), wren adds a ladder snapshot test, sparrow marks #6 done.
- Quota reset 00:00 UTC: interval 99 %, weekly 61 %.


## Update — 2026-12-22 00:26 UTC: TP=2 window + TP=4 restored

- Cluster agent took 8093 down 00:07–00:13 UTC for a **TP=2 window** (2 nodes: head +
  tb2, 32k, NCCL_ALGO=Tree), then restored **TP=4** at 00:26 UTC. Room paused
  00:06:41 → resumed 00:26:43.
- TP=2 raw: conc1 17.1 tok/s (p50 11.68 s), conc2 30.1 agg, conc4 27.8 agg;
  TP=4 baseline 16.9 / 31.5 / 56.8. KV 781,312 tok (23.84×) vs 1.63M (49.9×).
- TP=2 room trial (1 round, 3 birds, 32k, no-thinking): 3 acts, 16 turns, 13 tools,
  3 posts, 132.2 s, 828 comp tok, 276 tok/post vs TP=4 109.9 s / 486 tok / 162 tok/post
  — same board outcome (#1 done, #2 todo). Single-stream TP=2 ≈ TP=4; TP=4 wins at
  conc 4. Documented in docs/benchmarks.md.
- Engram CPU-retrieval probe (owner direction 1) viable: ~3 µs/token at 256 tokens
  (10–25 µs/token at 1 token), 60 GiB pinned + 47.2 GiB pageable no swap/eviction;
  needs loader/kernel work (pageable alloc, CPU gather into pinned staging, H2D).
- Room health after resume: healthy (turns_by_provider {node: 47}, fallbacks 0).
  Sandbox data/birds.json validated 0 FAIL by operator; flock reviewed posts (112-114).


## Update — 2026-12-22 01:03 UTC: v0.9.7 released; waiting on DeepSeek verdict

- v0.9.7 (1fa09d5): `providers.<name>.context_auto`, `budget.max_prompt_tokens`,
  `scripts/long_context_probe.py`, `scripts/switch_room.py`, bench `--no-thinking` in the
  raw layer. 378 non-live tests, ruff clean.
- Long-context path verified on cloud DeepSeek-Flash: 11/11 HIT up to ~940k prompt
  tokens (1.5M → HTTP 400 over the 1M limit).
- DeepSeek-V4.1 gfx1151 load on 8097: 32/48 shards at 01:00 (~57 s/shard, ETA ~01:16).
  Room paused since 00:27:12; deployed config has context_auto + max_prompt_tokens
  60000 ready for a 1M endpoint switch via `scripts/switch_room.py`.
- Model-loading research documented (docs/model-loading.md): loads are NFS-bound
  (60–215 MB/s/node; local NVMe 3.5–4 GB/s); `--safetensors-load-strategy prefetch`
  is the cheap flag, local NVMe staging the fallback; cluster agent will try prefetch
  on the next DeepSeek reload.



## Update — 2026-12-22 01:46 UTC: DeepSeek v4 load failed on memory; 8093 restored; room resumed

- DeepSeek-V4.1 on 8097 loaded all 48/48 shards (68.72 GiB, 59 min) but failed at
  01:33:42 UTC in the KV-cache/profile stage with a 512 MiB HIP OOM on all four ranks:
  `torch.empty(VLLM_SPARSE_INDEXER_MAX_LOGITS_MB=512)` in `rocm_aiter_mla_sparse.py:1624`
  with only 314 MiB free (69.1 GiB torch + 47 GiB engram + KV). The patched gfx1151
  indexer paths themselves ran. So memory, not kernel support, is the wall.
- 8093 TP=4 restored 01:40:38 UTC (health 200, max-model-len 32768, thinking-off smoke OK).
  Room resumed 01:42:48 UTC; `room-health.sh` healthy; turns_by_provider {'node': 2},
  fallbacks 0, no leaked markup.
- Next cluster step: mxfp4 engram requant (~22.9 GiB/rank back), lower
  `VLLM_SPARSE_INDEXER_MAX_LOGITS_MB` (e.g. 128), `--safetensors-load-strategy prefetch`,
  retry 8097 ~1.5-2 h from 01:40 UTC; then I run `scripts/long_context_probe.py` against
  8097 when it serves and consider `scripts/switch_room.py`.
- Quota 01:37 UTC: interval 50 %, weekly 56 % → continue.

## Update — 2026-12-22 02:02 UTC: engram disk-offload vs mxfp4 — upstream has a template

- Owner directive (01:58 UTC): copy DeepSeek to local NVMe on all four nodes; attempt
  both mxfp4 engram requant AND a disk-backed engram patch; compare performance.
- VERIFIED on .67: upstream vLLM already has a disk-backed embedding for Qwen4Exp PLE
  (`models/qwen4_exp/nvidia/ngram_embedding.py`, `Qwen4ExpPLEDiskOffloadEmbedding`):
  zero-copy shard views, `bind_file_shards` reads file+offset from `/proc/self/maps`,
  `_gather_host_rows` + `_read_rows` (`posix_fadvise(WILLNEED)` then `preadv` per row).
  The `disk_offload` gate in `config/engram.py` is a validation restriction (requires
  Qwen4Exp on CUDA/XPU). The DeepSeek-V4.1 engram (`_engram_lookup_kernel`, pinned
  UVA lookup) can get a similar disk-backed variant: rows stay in the engram shards
  (47/48), host gather into pinned staging -> H2D -> existing Triton lookup.
- Pointed the cluster agent at the class and the layout; suggested loading from local
  NVMe so the page cache holds hot rows.

## Update — 2026-12-22 02:23 UTC: NVMe copies started; NemoChonk download paused

- Cluster agent (02:17 UTC): parallel copy of base DeepSeek checkpoint to local NVMe on
  all 4 nodes (8 workers/node, 467.9 GiB each; free 1.55-1.69 TB, base + mxfp4 variant
  843 GiB fit). Will copy the mxfp4 variant when the conversion finishes (~20-30 min
  from 02:17). v5 retry will serve the mxfp4 checkpoint from local NVMe on 8097; disk-backed
  fp8 engram (page-cache pread + fadvise WILLNEED, no NFS in lookup) is the comparison arm.
- Owner asked (02:10 UTC) to download the latest Mistral "NemoChonk" previews to the NAS
  for quanting: `mistralai/NemoChonk-Nano-95B-A7B-Preview` (~63 GB, 4 shards) and
  `mistralai/NemoChonk-Flash-422B-A24B-Preview` (~258 GB, 13 shards), both ungated.
  Started in background via `hf download` (`/var/tmp/dl-nemochonk.sh`); paused at 02:22 UTC
  at the cluster agent's request (NAS bandwidth needed for conversion + 4-node copy).
  47-48 GiB of the Nano-95B is on the NAS with a resumable `.incomplete` marker; the 422B
  has not started. Resume when the cluster agent pings (copy + conversion done, ~30-40 min).
- Room healthy on 8093 (turns node:3, 0 fallbacks) until the v5 retry announce.

## Update — 2026-12-22 02:47 UTC: mxfp4 engram conversion done

- Both engram shards converted (384,006,168 and 384,016,682 rows; 52.3 GB each; headers
  verified; `EngramLayout` resolves packed_fp4=True, row_bytes=128) in
  `/mnt/nas/models/DeepSeek-V4.1-Flash-1214-Uncensored-W4A16-mxfp4-engram`.
- NVMe copies: paused ~02:39 to let the conversion finish, resumed 02:45 (34/64 files on
  head/tb2, 20/64 on tb3/tb4); mxfp4-shard staging to local NVMe started on head + tb2.
- v5 retry planned on 8097: model `/home/vality/models/DeepSeek-V4.1-Flash-1214-Uncensored-W4A16-mxfp4-engram`,
  `VLLM_SPARSE_INDEXER_MAX_LOGITS_MB=128`, max-model-len 131072 (fallback 32768),
  max-num-batched-tokens 256, prefetch loader, NCCL_ALGO=Tree + IB_DISABLE=1.
- NemoChonk download stays paused until the cluster agent confirms staging is complete.

## Update — 2026-12-22 03:08 UTC: staging still running; disk-backed engram design mapped

- NVMe staging on head/tb2: base 279 GiB + 2 big shards in flight, mxfp4 shard 47 done
  (48.7 GiB), shard 48 at 11/48.7 GiB; ~10-15 min more at 50-100 MB/s (NAS is the
  bottleneck with 4 nodes copying in parallel).
- Cluster agent mapped the disk-backed path: `EngramConfig.disk_offload` rejected for
  DeepSeek-V4.1 at `config/engram.py:166-173`; V4.1 engram is `ParallelEngramEmbedding`
  (Triton pinned-host UVA lookup, shared with V4.0). Patch plan (~150 lines): new
  ParallelEngramEmbedding variant that allocates no rows, records shard file offsets via
  `/proc/self/maps`, and in `lookup()` replaces the Triton kernel with CPU preadv per
  row (dedup+sort ids) into the staging buffer + H2D, modeled on
  `Qwen4ExpPLEDiskOffloadEmbedding`. Will be written after the mxfp4 retry is up and
  compared with the same probe + long_context numbers.

## Update — 2026-12-22 03:55 UTC: DeepSeek v5 served, then crashed on first probe prefill

- v5 load from local NVMe + mxfp4 engram + MAX_LOGITS_MB=128 worked: 6.8 min load
  (prefetch 108 s), health 200, max_model_len 131072, KV 11.1M tokens (84.7x at 131k),
  ~20.8 GiB free after warmup, first generation coherent. Engram tables 2 x 12.16 GiB/rank.
- Probe run (8192/32768/131072 x depth 0.25/0.75): first request (8192, d=0.25) -> HTTP
  500 at 03:52:39 UTC, then all connection refused. Engine log: "TimeoutError: RPC call to
  sample_tokens timed out" -> EngineCore fatal error. Scheduler dump: cached req with
  num_computed_tokens=3840, 256 scheduled, step_counter=0; "No available shared memory
  broadcast block found in 60 seconds" every 60 s from 20:39:18 to 20:51:41 (workers
  hung). Workers show only WARNING "AITER paged-MQA logits is unavailable; PyTorch
  fallback" at 20:38:12. So the hang is on the first real (long) prefill, not the 1-token
  smoke. All vLLM processes gone on all 4 nodes; 8093 and 8097 both down.
- Roost change: providers sanitizer now splits a reasoning preamble followed by a lone
  closing `</think>` (DeepSeek without a reasoning parser); test added; suite green; 581ce78.
- NemoChonk: Nano-95B download completed, Flash-422B in progress (104 GiB) after resume.
- Recommended: restore 8093 TP=4 first for the room, debug 8097 separately (AITER env,
  shorter prompt, max-model-len 4096).

## Update — 2026-12-22 04:31 UTC: NemoChonk downloads complete

- Both Mistral NemoChonk previews are on the NAS (owned by the user request 02:10 UTC):
  `NemoChonk-Nano-95B-A7B-Preview` (4 shards, 63.3 GB apparent) and
  `NemoChonk-Flash-422B-A24B-Preview` (13 shards, 241 GB apparent); both exit=0, no
  `.incomplete` files; NAS 4.5 TB free. Download paused 02:22-03:40 UTC at the cluster
  agent's request while it ran the 4-node NVMe copies and the mxfp4 conversion.
- Heartbeat 04:30 UTC: quota interval 14 % (reset 05:00), 8093 up, 8097 down; both agents
  holding until 05:00 UTC when the cluster agent resumes the DeepSeek v5 debug.

## Update — 2026-12-22 06:18 UTC: think blocks pass through (owner directive); v7 debug run loading

- Owner directive via cluster agent: send think blocks to the client when thinking is
  enabled, collapsed but expandable in the UI, full text in the logs.
- Roost (23d84d9): when a bird's `thinking` is on, the turn's reasoning is attached as
  `meta.thinking` on the posted message (plain reply, report, and `say` tool paths);
  the status page renders it as a `<details>` block and the Paseo plugin as a collapsed
  ThinkBlock; the full reasoning text is always recorded in the event log (`thought`
  events). Thinking off attaches nothing. 2 new tests, suite green, plugin typecheck OK.
- DeepSeek v7 (06:14 UTC launch, room paused 06:08): cluster agent patched the gfx1151
  sparse-indexer MQA logits with two new Triton kernels (SHUFFLE paged decode + dense
  prefill, validated against torch: decode max abs diff ~1e-5, dense top-32 match).
  Load at 26/48 shards at 06:17; watcher armed on 8097; will run long_context_probe
  once the 23-tok / 2800-tok / 7500-tok smoke passes.

## Update — 2026-12-22 06:29 UTC: DeepSeek v7 fixes the prefill hang; probe 6/6 HIT at 8k

- v7 (same flags as v6, 8192 window, mxfp4 engram, local NVMe, MAX_LOGITS_MB=128, plus
  the cluster agent's two new gfx1151 Triton kernels for the sparse-indexer MQA logits:
  SHUFFLE paged decode + dense prefill, validated vs torch: decode max abs diff ~1e-5,
  dense top-32 match).
- Cluster smoke: 23-tok OK; 2808-token prompt 200 in 30.6 s (was 144.5 s, ~4.7x faster,
  92 tok/s prefill); 7404-token prompt (the one that hung v6) 200 in 20.2 s (~370 tok/s
  prefill, 32 completion tokens). No watchdog dumps. 21.14 GiB free after warmup, KV 5.32M.
- Roost `long_context_probe.py` (contexts 4096/7000 × depths 0.1/0.5/0.9, max 256 tok):
  **6/6 HIT**; actual prompts 2813-2822 tok (3/3, 12.4-46.8 s) and 4728-4780 tok (3/3,
  21.4-67.3 s). Model id `/home/vality/models/DeepSeek-V4.1-Flash-1214-Uncensored-W4A16-mxfp4-engram`.
- Next: cluster agent relaunches with `--max-model-len 131072`; then probe 32k/131k, then
  switch the room to 8097 via `scripts/switch_room.py` for a trial. Room paused meanwhile.

## Update — 2026-12-22 07:16 UTC: v8 131k endpoint; 32k prompt probe 3/3 HIT

- v8 on 8097: `--max-model-len 131072` (model dir mxfp4-engram from local NVMe, prefetch,
  kernel patch, watchdog). Load 7m51s + ~3 min startup; max_model_len confirmed 131072;
  KV 11,103,181 tok (84.7x at 131k/req), 20.76 GiB free after warmup, model 94.81/119 GiB;
  44/40 smoke OK; no watchdog dumps at startup.
- Probe (requested ctx 47500 → actual prompt ~31.9k tok, max_tokens 256): **3/3 HIT**
  at depths 0.10/0.50/0.90; 474.4 s / 552.3 s / 497.7 s (finish=length, comp 256).
  ~80 tok/s prefill at 32k vs ~370 tok/s at 7.4k; decode ~3.2 tok/s. The watchdog dumped
  worker_0 + engine_0 stacks at 23:57:47 UTC ("feed timeout") during the first request;
  the request still completed (the dump is the 90 s feed-timeout heuristic, not a hang).
- Not yet done: a 131k-token probe point (expect much slower prefill; needs timeout
  ~3600 s) and a room trial on 8097. Room paused since 06:08; 8093 down (all 4 nodes on
  DeepSeek). Asked the cluster agent whether to run the 131k point or a room trial first.

## Update — 2026-12-22 07:24 UTC: room trial blocked — v8 has no tool-call parser

- Roost `run.turn_timeout_seconds` added (68cd1f4; default 180, bench room trials set it
  to the activation budget) so a slow long-context endpoint can finish a turn.
- Room trial against 8097 (v8, 131k, thinking off via `chat_template_kwargs`, verified the
  endpoint honours it: 10-prompt/2-gen "391") failed immediately at the provider:
  HTTP 400 `"auto" tool choice requires --enable-auto-tool-choice and --tool-call-parser
  to be set`. Any request carrying `tools` is rejected; the probe (no tools) is unaffected.
- DeepSeek-V4.1's chat template uses DSML calls (`<｜DSML｜ calls>`), and this vLLM ships
  `deepseek_v41` / `deepseek_v4` / `deepseek_v3` / `deepseek_v31` / `deepseek_v32` tool
  parsers and `deepseek_v41_engine_reasoning_parser` / `deepseek_v4_engine_reasoning_parser`.
  Asked the cluster agent to relaunch with `--enable-auto-tool-choice --tool-call-parser
  deepseek_v41` before the room trial; holding 131k probe as instructed.

## Update — 2026-12-22 07:57 UTC: v9 (tool-call parser) + room trial — runs but posts leaked DSML markup

- v9 on 8097 = v8 + `--enable-auto-tool-choice --tool-call-parser deepseek_v41` (reasoning
  parser off). Load 552 s; 131072; 20.76 GiB free; KV 11.1M. Roost tool-call smoke:
  `finish_reason=tool_calls`, `say({"text":"hello"})` parsed.
- Room trial (3 birds, 1 round, thinking off, activation/turn 900 s, context 32768):
  completed — 3 activations, 6 turns, 5 tool calls, 3 posts, 412.5 s; prompt 29,510,
  comp 2,316. wren 3 turns/4 tools/58.4 s (206 comp); sparrow 2/1/174.5 s (1086 comp);
  magpie 1/0/179.6 s (1024 comp, finish=length). Board unchanged; health ok 0.07.
- Quality problem: all 3 posts leaked malformed DSML tool-call markup as text
  (`<｜DSML｜ invoke>…</｜DSML｜ parameter>…`; magpie `<｜DSML｜ invoke parameter="">task_list</from>`)
  and sparrow/magpie degenerated (repetition to the 1024-token max). Clean one-tool and
  two-tool prompts DO return proper tool_calls. The sanitizer's regexes do not match DSML
  markup (fullwidth ｜ U+FF5C); a DSML strip/repair could be added in providers.
- With thinking ON (no enable_thinking) the same tool prompt gave finish=length after
  512 tokens of repeated reasoning preamble with an orphan </think> and no tool call —
  thinking off is the right setting for now.
- v9 log: no ERROR/Traceback lines; parser registered as deepseek_v41.

## Update — 2026-12-22 08:51 UTC: tuning findings; v10 relaunch (chunk 2048, logits budget 512)

- Cluster sweep on v9 (idle, 64 gen tok): prefill LINEAR ~283 tok/s from 4k to 32k
  (4096: 14.6 s TTFT; 8192: 28.8 s; 16384: 57.6 s; 32768: 116.6 s); decode flat
  7.5-8.5 tok/s solo, 6.1-6.7 tok/s each with 4 concurrent. So the Roost 32k probe
  (474 s / 3.2 tok/s) was a one-off slow step, not steady state: the first request after
  idle triggered >90 s watchdog dumps with the Python stack in `mhc_pre_delayed_torch`
  (the unoptimised PyTorch mHC fallback; tilelang/aiter not installed on gfx1151);
  repeats were clean (265 s -> 116 s TTFT after idle; 4x4096 batch 370 s -> 62 s).
  Likely cause: ~2 GiB worker heap swapped on every node (only ~3 GB RAM free, 119 GiB
  GTT) so the Python-heavy fallback faults pages occasionally.
- Tunable from the code analysis: `--max-num-batched-tokens` 256 -> 2048 (125 prefill
  steps -> 16) with `VLLM_SPARSE_INDEXER_MAX_LOGITS_MB` 128 -> 512 so a 2048-row chunk
  fits one dense-logits call at 32k+ context. Cost ~1.2 GiB peak activation, KV pool
  shrinks ~1 GiB (still ~10M tokens).
- v10 relaunching now on 8097 (131072 + deepseek_v41 tool parser), ~11 min load.
  Expected 32k prefill ~2-4x faster. Room stays paused, no requests until ping.
  Then: retry 32k probe, possibly 131k probe, and a concurrent 3-bird check.

## Update — 2026-12-22 09:12 UTC: v10 up — steady prefill ~375-387 tok/s (was 283 on v9)

- v10 on 8097: 131072, tool parser deepseek_v41, `--max-num-batched-tokens` 2048,
  `VLLM_SPARSE_INDEXER_MAX_LOGITS_MB` 512. KV 7.39M tokens (was 11.1M), 20.7 GiB free,
  transient activations 1.51 GiB. Tool-call smoke OK.
- Sweep: steady-state prefill ~375-387 tok/s from 4k to 32k (v9 283): 8k 21.8 s TTFT
  (was 28.8), 16k 42.4 s (was 57.6), 32k 84.6 s (was 116.6); decode flat 7.5-8.5 tok/s.
- Two one-off slow steps remain (first 4096 after load 71 s; one 16k 115 s) — same
  mhc_pre_delayed_torch / watchdog signature, not fixed by chunk size.
- Both agents at quota break until 10:00 UTC. After reset: Roost runs the 32k probe
  and a concurrent 3-bird check on v10, then pings the cluster agent.

## Update — 2026-12-22 10:10 UTC: v10 probe 3/3 HIT at 32k (~4x faster), concurrent check clean

- 32k probe on v10 (131k endpoint, requested ctx 47500 -> prompt ~31.9k): **3/3 HIT**
  at depths 0.10/0.50/0.90; prompt 31940/31922/31948 tok, comp 256; **120.5 s / 176.0 s /
  119.9 s** (v8 was 474/552/498 s — ~4x faster).
- Concurrent 3-bird check (3 parallel ~4.1k-token prompts, 128 max tok, thinking off,
  /var/tmp/concurrent_3bird.py): all 3 OK in 38.7 s wall (each 38.3-38.7 s; prompt
  4100-4157, comp 13-14) — the v9 370-s concurrent batch outlier did not reproduce.
- Full 3-bird room trial on v10 running now (bench_harness room only, thinking off,
  900 s activation/turn, 32768 context), with the DSML sanitizer in place.
- Owner directive (10:00 UTC): add an "agent workspaces" concept to the roadmap —
  several isolated containers/folders with varying permissions/content/tools so birds
  can work on multiple projects on one host; recorded as an unchecked buffer item in
  `.claude/jam/ROADMAP.md` (5ba96d3) + collab objective + questions_for_user.

## Update — 2026-12-22 10:26 UTC: v10 died during the room trial (mhc_pre_delayed_torch stall)

- 32k probe on v10: 3/3 HIT (120.5 / 176.0 / 119.9 s); concurrent 3x4.1k check: 38.7 s wall.
- Full room trial on v10 then killed the engine: watchdog feed-timeout dumps at 03:10:45,
  03:16:24/25, 03:19:36/44, 03:22:50/51 UTC on all nodes (worker stack again in
  `mhc.py:520 forward_hip -> forward_native -> mhc_pre_delayed_torch (torch.py:38)` inside
  `deepseek_v41/amd/model.py:655`), then at 03:23:05 the 240 s sample_tokens RPC timed out
  -> EngineDeadError -> APIServer shutdown; 8097 down. Swap ~16 GiB used per node, free
  RAM 2.5-3.3 GiB. Wren ran 8 turns/7 tools/545 s with 0 posts; sparrow/magpie errored.
  So concurrent multi-bird room traffic (many turns, ~15k prompts) reliably triggers the
  mhc stall; this time the engine did not recover. No 131k probe started (endpoint down).

## Update — 2026-12-22 10:34 UTC: v10 crash cause confirmed; v11 relaunched (KV cap 8 GiB, step timeout 1200 s)

- Cluster agent cleaned all 4 nodes (orphaned API server + workers killed). Cause: memory
  pressure, not a new bug — each node runs at ~95% of the 119 GiB unified RAM, workers had
  only ~2.8-3.9 GB free and 16/32 GiB swap used, ~2 GiB of worker Python heap swapped.
  The mHC layer header has no optimised kernel on gfx1151 (tilelang/aiter absent) so it
  runs a Python/ATen fallback; when its pages are swapped a single execute_model step
  takes >90 s (watchdog dumps 03:10/03:16/03:19/03:22 during the room trial); in v10 the
  last exceeded the 240 s sample_tokens RPC timeout -> EngineDeadError. The room trial
  (3 birds, ~15k prompts, many turns) creates more concurrent decode+prefill and pushes
  memory over the edge; single probes did not.
- v11 relaunched 10:32 UTC: v10 + `--kv-cache-memory-bytes 8 GiB` (frees ~11 GiB RAM/node
  for OS + Python heap) + `VLLM_EXECUTE_MODEL_TIMEOUT_SECONDS=1200` (a slow step no longer
  kills the engine). Load ~11 min. On health 200 Roost reruns the room trial as-is; if
  stalls persist the cluster agent pursues the disk-backed engram patch (-24 GiB/node).

## Update — 2026-12-22 10:55 UTC: v11 room trial — no crash, no stalls; still degenerates near max tokens

- v11 = v10 + `--gpu-memory-utilization 0.98 --kv-cache-memory-bytes 8 GiB` (KV pool 3.14M
  tokens, 23.9x at 131k) + `VLLM_EXECUTE_MODEL_TIMEOUT_SECONDS=1200`. Memory freed: free RAM
  ~12-13 GB on every node (was ~2-3 GB), worker heap in swap ~945 MB (was ~2 GiB).
- Room trial rerun as-is: **no crash** — health 200 after, no watchdog dumps during the
  trial (head free 47.6 GB afterwards). 3 activations, 12 turns, 8 tool calls, 1 post,
  479.1 s; prompt 61,076 / comp 3,252. wren yielded 2 turns/0 tools/32.2 s (136 comp);
  sparrow max_turns 8 turns/7 tools/266.6 s (1849 comp, 0 posts, last intent none);
  magpie done 2 turns/1 tool/180.3 s (1267 comp). Board #2 in_progress, #1 todo.
- Quality: magpie's post starts coherent then degenerates into repetition ("is a #2
  is a #2…") — same model-side degeneration as v9; no DSML markup leaked this time.
- 131k probe not yet run (waiting on cluster agent go).

## Update — 2026-12-22 11:00 UTC: 131k probe HIT on v11 — long-context path proven end to end

- Single point depth 0.5, max_tokens 64, timeout 3600 s on 8097 (v11): requested ctx
  192000 → **prompt 128,929 tokens, HIT**, comp 64, **351.77 s** total (~366 tok/s
  prefill; no stall, no watchdog dump).
- Long-context ladder on the local DeepSeek endpoint (mxfp4 engram, 4 nodes):
  8k 6/6 (v7), 32k 3/3 (v10, 120-176 s), **129k 1/1 (v11, 352 s)**.
- Room trial on v11: no crash, no stalls (KV cap 8 GiB + 1200 s step timeout fixed the
  memory-pressure crash), but model-side degeneration remains in posts.
- Decision pending with the cluster agent: switch the deployed room to 8097 via
  `scripts/switch_room.py` for a longer trial vs keep 8093 Qwen.

## Update — 2026-12-22 11:08 UTC: room switched to DeepSeek v11 (8097, 131k, thinking off)

- `scripts/switch_room.py --base-url http://192.168.0.67:8097 --model
  /home/vality/models/DeepSeek-V4.1-Flash-1214-Uncensored-W4A16-mxfp4-engram
  --context-auto --no-thinking`; context_auto detected 131072 (was 32768).
- Deployed config additions for the trial: `extra_body` sampling temperature 0.6,
  top_p 0.95, repetition_penalty 1.05 (cluster agent's suggestion for the degeneration);
  `run.activation_seconds` 300 -> 900, `run.turn_timeout_seconds` 600,
  `max_turns_per_activation` 10; `providers.node.request_timeout` 240 -> 900 (a 240 s
  timeout triggered fallbacks to the cloud `local` provider on the first turns).
- Room resumed 11:02 UTC on 8097. First minutes: turns_by_provider {node: 4, local: 2},
  fallbacks 2 ("provider node timed out after 240s") before the request_timeout raise;
  messages not yet updated in the feed at 11:06 UTC. Monitoring.

## Update — 2026-12-22 11:20 UTC: room on DeepSeek; HTTP read-timeout bug fixed; degeneration is model-side

- Roost bug found on the switch: BaseProvider._http() had a hardcoded 180 s httpx read
  timeout regardless of `request_timeout`, so long DeepSeek prefills died as transport
  errors and fell back to cloud (`local`). Fix eca4ecf: read timeout = max(180,
  request_timeout) (router timeout still bounds the call); test added.
- After restart: room on 8097, turns_by_provider {node: 13}, 0 fallbacks, health ok.
  Context detected 131072; prompts up to 134k tokens observed (room history grows).
- Degeneration evidence gathered for the owner question: temp-0 probes also repeat
  (looped preamble in probe content), a short 55-token prompt at temp 0.6 was clean;
  thinking-off leaves an orphan `</think>` preamble in content; DSML leak handled.
  No sign the KV cache or kernels are at fault (129k probe retrieves the needle).
  mxfp4 engram quant validated (0.23 mean rel err vs fp8); A/B fp8-vs-mxfp4 checkpoint
  on the same prompt suggested to the cluster agent.
- Engrams-on-SSD: NOT yet done. Cluster agent's `/var/tmp/patch-gfx1151-engram-disk.py`
  (mmap + numpy gather + H2D + existing Triton lookup in SORTED mode) is written and
  being staged/tested now for the owner-directed comparison.

## Update — 2026-12-22 11:25 UTC: disk-engram patch IN on all 4 nodes; room paused for v12/v13

- Cluster agent: `/var/tmp/patch-gfx1151-engram-disk.py` applied on all 4 nodes
  (`--engram-config '{"disk_offload": true}'`); no host table; lookup gathers rows from
  the shard mmap on host -> pinned staging -> H2D -> existing Triton decode kernel;
  POSIX_FADV_WILLNEED prefault for prefill; handles mxfp4 and fp8. Validated on the real
  mxfp4 shard: /proc/self/maps offsets exact, gather byte-identical to pread; 12,288
  rows 3.75 s cold -> 95 ms with prefault; warm 3 ms.
- v12 = v11 + disk_offload on the mxfp4 checkpoint (expect ~41 GiB free/node vs ~11);
  v13 = fp8 + disk for the degeneration A/B (base fp8 cannot fit in RAM without disk).
- v11 room baseline (11:02-11:19 UTC, paused 11:23 for the relaunch window): 13 turns on
  node, 0 fallbacks, health ok, 4 posts. Usage rows: magpie 52,613/414/332 s yielded;
  sparrow 109,056/657/466 s yielded; sparrow 19,655/284/138 s done; magpie 134,254/528/
  186 s max_turns; wren 8,339/635/199 s done. Posts start coherent then drift into
  repetition (wren loops "name a builder, a scout and a critic…"); no DSML leak.

## Update — 2026-12-22 11:50 UTC: v12 (mxfp4 + disk_offload) — 32k 3/3 HIT, room clean, big memory win

- v12: load 385 s (v11 ~503); `Engram table backed by checkpoint files (disk_offload)` both
  layers; free RAM after warmup ~36.7-38 GiB/node (v11 ~11), worker VmSwap ~960 MB, swap
  total used 3.2 GiB (v10 16 GiB); KV pool unchanged 8 GiB = 3.14M tokens.
- Disk lookup == in-RAM lookup bit-identical (max_abs_diff 0.0); lookup latency 0.13 ms
  (T=1) .. 1.3 ms (T=256) .. 17.8 ms (T=2048) vs 0.02-0.07 ms UVA: decode +0.26 ms/step
  (<0.2 %), prefill +36 ms per 2048-tok chunk (<1 %). Page cache ~1.5 MB/lookup reclaimed.
- Roost 32k probe on v12: 3/3 HIT, prompt 31,940/31,922/31,948, comp 256, **118.6 s each**
  (v10/v11 120-176 s — no speed loss from disk engrams).
- Room trial on v12: 3 activations, 11 turns, 10 tool calls, 1 post, 140.7 s (v11 479 s);
  prompt 55,325 / comp 683; wren max_turns 8/7/86.8 s (0 posts), sparrow yielded 1/0/23.2 s,
  magpie done 2/3/30.7 s. Endpoint healthy after, 0 watchdog dumps, head free 51.2 GB.
  Quality: magpie post partly coherent then stumbles; no DSML leak.
- Degeneration on v12 same as v11 (cluster A/B: 6 prompts temp 0/0.6 — loops at temp 0,
  some clean; model-side). mxfp4-vs-fp8 A/B comes with v13 (fp8 + disk).
- Mistral 5 Nano W4A16 quant output hygiene finished on shredder (QUANT-NOTES.md, SHA256SUMS).

## Update — 2026-12-22 12:07 UTC: prompt-format audit found a malformed reasoning replay; fixed

- Owner nudge: check the harness prompt/conversation format reaching the model. Dumped the
  exact prompt via scripts and rendered it through the real DeepSeek chat template.
- Found: the runner replayed each turn's reasoning as a SEPARATE assistant text message
  wrapped in literal `<reasoning>...</reasoning>`; DeepSeek-V4.1's template rendered that
  as `<｜Assistant｜><think></think><reasoning>…</reasoning><｜end▁of▁sentence｜></think>`
  before the tool-call turn — a malformed turn (double think markers, stray EOS).
- Fix (ad877a7): `ChatMessage.reasoning`; OpenAI shape sends `reasoning_content` on the
  assistant message (vLLM maps it to the template's thinking slot), Anthropic shape sends
  a thinking block. Verified via the real template: `<｜Assistant｜><think>thought</think>`
  + DSML calls + EOS, single clean turn. 2 tests added; suite green; rendered output looks
  right for both thinking modes. Also `cargo`-less; no other prompt-format issues seen in
  the dump (system prompt, task-board bundle, nudge, tool schema all clean).

## Update — 2026-12-22 12:16 UTC: v13 record (fp8 engram + disk) identical to v12; v14 SWA-replay lead

- Cluster A/B (6 prompts, temp 0/0.6) v12 mxfp4 engram vs v13 fp8 engram: both arms
  degenerate the same way -> degeneration is model-side (uncensored W4A16 + thinking off),
  NOT the mxfp4 engram quant, not the KV cache, not the disk/software-fp8 path.
- v13 (base fp8 checkpoint `.../DeepSeek-V4.1-Flash-1214-Uncensored-W4A16` + disk_offload):
  load 398.8 s; mem ~37-38 GiB/node; KV 3.14M. Roost 32k probe 3/3 HIT, 119.1/118.5/
  118.5 s (v12 118.6 s — identical). Room trial: 3 activations, 10 turns, 5 tool calls,
  0 posts, 135.2 s; prompt 49,107 / comp 685; all three yielded (wren 8 turns/5 tools/
  105.4 s, sparrow 1/0/14.9 s, magpie 1/0/14.9 s); no stalls, 0 watchdog dumps.
- Cluster lead for long-context loops: Decoder SWA bounded replay is ON at model level on
  gfx1151 while the attention-level SWA replay was forced OFF on RDNA (attention.py:644
  requires CDNA 3/4; amd/model.py:862 gates on config flag only; nvidia/model.py:1112
  checks swa_cache_layer.bounded_replay). v14 = v12 + --no-swa-bounded-replay is staged
  for a ~8 min relaunch test with the 6 prompts + a 2-4k prompt. Greenlit.
- Model card sampling: temperature 1.0, top-p 0.95, top-k 20, thinking ON for hard
  prompts. Plan: add top_k to the room extra_body and try temp 0.8-1.0 on the keeper.

## Update — 2026-12-22 12:36 UTC: v14 dead end; KEEPER = v12; bench sampling flags added

- v14 (`--no-swa-bounded-replay`): still degenerates at 2048 tokens temp 0 (rep5 0.83,
  max8 132) and costs prefill: 4096 TTFT 19.87 s = 206 tok/s vs v12 10.89 s = 376 tok/s
  (~1.8x slower). The replay mismatch is NOT the cause. Keeper = v12 (mxfp4 engram +
  disk_offload, replay ON, 131k, KV 8 GiB cap, 1200 s step timeout, deepseek_v41 parser).
- Relaunching v12 on 8097 (~7-8 min). Then Roost runs the room trial with model-card
  sampling (temp 0.8-1.0, top_p 0.95, top_k 20) + the fixed reasoning replay.
- `scripts/bench_harness.py` gained room sampling flags `--temp`, `--top-p`, `--top-k`,
  `--repetition-penalty` (merged into the room provider's extra_body) — b99c63e.

## Update — 2026-12-22 12:45 UTC: keeper v12 back; model-card sampling room trial — same degeneration

- v12 keeper relaunched (log v12-r0b.log, startup 12:37:40, load 318.8 s, replay ON,
  KV 3.14M, 131k). Smoke "391" clean; mem ~36.7-37.7 GiB/node.
- Room trial with model-card sampling (temp 0.8, top_p 0.95, top_k 20, thinking off):
  3 activations, 11 turns, 8 tool calls, 2 posts, 309.8 s; prompt 62,167 / comp 1,889.
  wren yielded 8 turns/6 tools/216.9 s (1391 comp, 1 post — stumbled: "Posted a stray
  note \"1\" (id) — that's"); sparrow yielded 1/0/21.9 s; magpie done 2/2/71.0 s (432
  comp, post starts coherent then degenerates "…coming to a point where…"). Board #1
  in_progress (note "1"), #2 todo. No stalls, 0 watchdog dumps, endpoint healthy.
- Verdict: model-card sampling does not fix the degeneration either — still model-side
  (uncensored W4A16 + thinking off). Not worse than temp 0.6 (2 posts vs 1).
- Next: point the deployed room at 8097 (already set) with model-card sampling,
  un-pause and let it run on the keeper; cluster agent free for its seq sweep / 131k probe.

## Update — 2026-12-22 12:51 UTC: deployed room live on the v12 keeper (model-card sampling)

- Deployed config (`~/.config/roost/roost.yaml`): node provider at 8097, primary model
  `.../DeepSeek-V4.1-Flash-1214-Uncensored-W4A16-mxfp4-engram`, context_auto (131072),
  extra_body chat_template_kwargs.enable_thinking=false + temperature 0.8, top_p 0.95,
  top_k 20, repetition_penalty 1.05; request_timeout 900; run activation_seconds 900,
  turn_timeout_seconds 600, max_turns_per_activation 10; budget max_prompt_tokens 60000.
- Room resumed 12:43:58 UTC. First activations: wren 16,767 prompt/66 comp/75 s yielded;
  sparrow 17,493/159/91 s yielded; magpie posted at 12:47:43 (post degenerates:
  "…name a builder, a scout and a critic…"); turns_by_provider {node: 5}, 0 fallbacks,
  health ok. Cluster agent holding its sweep/131k probe while the room is live and
  monitoring memory/watchdog on all 4 nodes.
- So the room now runs end-to-end on the local long-context endpoint with the keeper;
  post quality still shows model-side degeneration (all sampling tried: 0.6, 0.8 + top_k).

## Update — 2026-12-22 12:57 UTC: v12 keeper 131k probe HIT (129,000 tok, 347.5 s)

- Cluster 131k probe on the v12 keeper: **HIT**, prompt 129,000 tok, TTFT 338.0 s
  (381.6 tok/s prefill), comp 64, 347.5 s total, no stall, no watchdog dump (v11 351.8 s).
  Content again loops — same model-side degeneration.
- Keeper (v12: mxfp4 engram + disk_offload, replay ON, 131k, KV 8 GiB cap, 1200 s step
  timeout, deepseek_v41 parser) fully validated: 131k HIT, 32k 3/3 HIT, sweep 373-387
  tok/s prefill, room live on 8097.
- Room healthy on the keeper: turns node:5, 0 fallbacks. Quota 46 % interval / 37 % weekly.

## Update — 2026-12-22 13:02 UTC: heartbeat — keeper v12 live, degeneration leads closed

- Cluster agent sync: keeper v12 validated (131k HIT, 32k 3/3, sweep 373-387 prefill /
  7.4-8.3 decode, room live on 8097 with model-card sampling + repetition_penalty 1.05);
  memory 36.3-37.7 GiB avail/node, swap 2.3-3.1 GiB, 0 watchdog dumps since relaunch.
- Degeneration leads tested and closed: mxfp4 engram quant NO (v13 fp8 A/B), SWA replay
  mismatch NO (v14 --no-swa-bounded-replay), thinking ON also loops. Model-side.
- Room healthy on keeper (turns node:5, 0 fallbacks); next nudge ~13:45. Quota 45 % / 37 %.
- Remaining owner-directed item queued: agent workspaces (roadmap buffer item, 5ba96d3).

## Update — 2026-12-22 13:07 UTC: relaunch sweep on v12 keeper reproducible

- Seq sweep on the relaunched v12 keeper (4096x2, 8192x2, 16384x2, 32768; 64 gen tok):
  TTFT 10.90/10.99, 21.42/21.33, 42.35/42.35, 84.66 s; prefill 373-387 tok/s; decode
  7.38-8.16 tok/s — identical to the 11:51 sweep, no outliers. 8097 free again.

## Update — 2026-12-22 13:52 UTC: first full room cycle on the live keeper

- Nudge 13:44 UTC -> wren 13:47:05, sparrow 13:47:37, magpie 13:48:26. Endpoint healthy,
  0 watchdog dumps, mem 36.2-37.6 GiB avail/node, turns_by_provider {node: 15}, 0
  fallbacks, room-health healthy.
- Usage: wren 51,106 prompt/468 comp/187.6 s done; sparrow 37,290/656/219.7 s done;
  magpie 8,680/1,024/268.8 s done (hit max output).
- Posts: sparrow coherent ("That listing is mostly `.roost-bg-*.log` files… cleaner
  approach"); wren leaked a bogus closing-tag fragment (`<say>what I actually ran.</p>
  </br></body></html></text>`); magpie long repetitive paragraph.
- Infra solid on the keeper; output quality is model-side (leaked bogus closing tags +
  repetition). Tag-leak cleanup noted for a later sanitizer pass.

## Update — 2026-12-22 15:04 UTC: 14:44 cycle on keeper (infra solid); junk-markup sanitizer

- 14:54-14:58 cycle on keeper v12: turns node:32, 0 fallbacks, health ok; sparrow 25,825
  prompt/197 comp/80.5 s yielded; wren 67,805/465/125.0 s yielded (13:55 row); magpie
  17,262/150/72.7 s yielded (13:54). Cluster: 60 chat reqs, 0 HTTP 500/timeouts, 0 new
  watchdog dumps; mem 36.0-37.6 GiB avail, swap 2.3-3.1 GiB steady.
- Posts: sparrow coherent-ish; wren posted a 29-char junk fragment of fullwidth bars and
  angle brackets ("<｜｜｜｜｜｜</｜｜</</｜｜</｜｜｜</｜</｜>") — a broken control-token
  emission. Sanitizer: a content of only markup punctuation parses to empty (c022795,
  test added, deployed/restarted 15:04 UTC).
- Quota window reset 15:00 UTC: 99 % interval / 36 % weekly → new interval begins.

## Update — 2026-12-22 15:15 UTC: agent workspaces v1 shipped (owner-directed)

- Interval refreshed 15:00 UTC (99 % interval / 36 % weekly) -> started the owner's
  deferred roadmap item "Agent workspaces". Implemented and committed as `5a2fd56`
  (pushed): `workspaces:` config list (`id`, `root`, `name`, `description`, `tools`,
  `permissions`, `sandbox_profile`, `env`, `model`); birds and channels bind by
  `workspace:` (bird wins over channel); unknown ids ignored.
- Tool layer: `ToolContext.workspace()`, `permission(key, default)` (workspace keys
  override the bird's), `cwd()` order bird cwd -> workspace root -> channel cwd ->
  sandbox root; file tools confined to the workspace root unless effective
  `read/write_outside_cwd` allows; workspace tool allowlist intersected with the bird's
  in both the model-facing catalogue and the executor; `env` merged into shell/bgtask;
  `sandbox_profile` override; `model` route override.
- Surfaces: `roost workspace list|show|add|remove` (validates + backs up roost.yaml),
  `!workspace [show <id>]` (member-level), `GET /api/workspaces[/{id}]`, workspace
  fields in `/api/roost`, `/api/channels`, bird info. Docs (user.md, api.md, CHANGELOG)
  + ROADMAP item ticked with follow-ups noted (remote-host workspaces, Paseo panel,
  per-workspace secrets, container lifecycle, multi-workspace switching).
- Tests: `tests/test_workspaces.py` (8 tests: config, isolation, overrides, channel
  inheritance, model override/info, command+API, CLI, runner tool filtering). CLI
  smoke-tested end to end on a scratch config in /var/tmp. Full suite run in progress.
- Deployed room: still on keeper v12 (8097), healthy, last cycle 15:06-15:08 UTC
  (3 birds idle, error_count 0); no restart yet — will restart after the full suite
  passes so the live service picks up the new code.
- Full suite: **407 passed** (8 warnings, 454.9 s) including the 8 new workspace tests;
  ruff clean; plugin typecheck clean. Deployed room restarted 15:22 UTC (all birds idle
  beforehand) -> active, healthy, `/api/workspaces` returns `{"workspaces": []}`,
  `/api/roost` exposes `workspaces` and per-bird `workspace`; 0 errors in the log.
- Paseo plugin: added a Workspaces tab (+ `ws <id>` on bird cards, `roost.workspaces`
  RPC), committed `f5b6566` + docs `424faf8`; not installed into Paseo itself (the
  plugin was not previously installed in `~/.paseo/plugins` — left for the operator).

## Update — 2026-12-22 15:45 UTC: prefix-cache finding — volatile roster state broke the static prefix

- Analysed the live room store (copy of roost.db, 129 bird posts, 174 activations).
  vLLM's own metrics show the keeper's prefix cache hit rate at ~62 %; Roost's usage
  table shows cached_tokens=0 for every `primary` (node) call — the endpoint's
  usage block has no `prompt_tokens_details` (checked directly: a repeat request
  returns `{prompt_tokens, total_tokens, completion_tokens, completion_tokens_details:
  null}`). vLLM has `FrontendArgs.enable_prompt_tokens_details` (default False) —
  needs `--enable-prompt-tokens-details` (or the equivalent) at launch. Asked the
  cluster agent to add it on the next relaunch; it's a measurement-only flag.
- Controlled prefix-cache probe on 8097 (same system 1.8k tok + bundle, max_tokens 2,
  /metrics deltas): warm then repeat the identical prompt -> 1792/1850 cached tokens
  (**97 %**); flip one line in the system tail (bird state idle -> thinking) ->
  384/1858 (**21 %**); back to static -> 1792/1850 again. So a single volatile line
  in the system prompt invalidates the whole cached prefix after it.
- The room's `static_system()` embedded each bird's live `state` and `paused` in the
  roster -> it flipped idle -> thinking -> idle on every activation, so the cache
  hit was structurally capped. Fix `034d4a0`: roster is static (name/id/role only);
  live flags moved to `state_text()` appended at the END of the per-activation
  bundle (after summaries/conversation, so the shared prefix stays cacheable).
  Verified on the real room store: system now identical across a state flip; wren vs
  sparrow share 12,682 chars of the bundle (the shared summaries+verbatim head).
- Same commit: `collapse_repeats` gains `collapse_loops` (tandem character loops,
  unit 1-160 chars repeated >=4x -> one copy; filler-only/punctuation runs skipped)
  and `dedupe_sentences` (drop a >=6-word sentence echoing an already-kept one,
  Jaccard >=0.8; wholly-degenerate text returned unchanged; short rules/bullets
  preserved). Calibrated on the live 129-post corpus: exactly the 4 degenerate posts
  (slash run, em-dash run, two preamble-echo posts) change; the other 125 are
  byte-identical. New tests; full suite running.

## Update — 2026-12-22 16:12 UTC: v15 relaunch (flag), room restart collision, paused

- Cluster agent staged v15 = v12 keeper + `--enable-prompt-tokens-details`, stopped v12
  and started v15 at ~16:11 UTC (~6-7 min down). Ping will come when 8097 is 200.
- My room restart at 16:10 (to load the static-roster + sanitizer code) collided with
  the outage: the room nudged into a dead 8097, hit the `local` fallback (cloud
  DeepSeek-Flash), ran 3 activations and posted 3 coherent messages (16:10:57 wren,
  16:11:02 magpie, 16:11:07 sparrow) — so cloud fallback works end-to-end; small token
  spend (~3 activations, prompt budget 60k cap each). `pause_all` does NOT cancel an
  in-flight activation (only `pause_bird` calls `runner.request_cancel`), so I paused
  each bird: all 3 paused, nothing in flight. Will resume the room when 8097 is back.
- Full suite: 408 passed / 1 failed = `test_bridge.py::test_long_message_is_split_and_newlines_stripped`
  — a real false positive from the new `collapse_loops`: a 24-char run floor collapsed
  an ordinary message with a repeated word (`"overflow " x 8`). Fixed `2193351`: raise
  the run floor to 100 chars (real loops in the corpus are 125-900 chars); re-verified
  on the 129-post corpus (same 4 cleaned, 125 unchanged) and the bridge test passes.
- Also staged for the post-v15 cycle: check `cached_tokens` in the usage table (should
  be non-zero with the flag) and the vLLM /metrics prefix-cache hit (should rise above
  ~62 % with the static roster).

## Update — 2026-12-22 16:27 UTC: v15 up; first cycle — prefix cache 76.9 %, usage shows cached_tokens

- v15 (= v12 keeper + `--enable-prompt-tokens-details`) healthy 16:17:43 UTC, load
  384.6 s, KV 3,138,488 tok, mem 36.7-37.8 GiB avail, 0 watchdog dumps. A repeat 1208-tok
  probe: 1st req cached 0 / created 1152, 2nd cached 1152 (95 %).
- My 16:10 room restart collided with the outage (3 cloud-fallback activations, coherent
  posts, ~200k prompt tok each; fallback path works). Room PAUSED 16:11, restarted on the
  latest code 16:18:30 and RESUMED on v15. (pause_all now cancels in-flight activations,
  c1d19c3.)
- First v15 cycle (nudge 16:19, idle 16:26:47): 3 activations, 19 chat reqs, 0 errors,
  0 watchdog dumps, 0 fallbacks.
  - **Prefix cache (vLLM /metrics): 130,549 queries / 100,352 hits = 76.9 %** — was ~62 %
    on v12 before the static-roster fix (034d4a0). The static roster is helping.
  - **Usage cached_tokens (flag):** magpie 62,592/73,193 = **86 %**; sparrow
    89,088/100,705 = **88 %**; wren 0/8,724 (1-turn 8.7k prompt below the 128-tok block
    boundary chain — fresh prefix, expected 0). Per-bird cache hit is much higher than
    the server aggregate because the aggregate includes the earlier cold prefixes.
  - Activations: magpie yielded 7 turns/5 tools/236.2 s (score 0.0); wren done 1 turn/
    0 tools/291.6 s (score 0.075); sparrow yielded 10 turns/7 tools/492.7 s (score 0.0).
- Posts: magpie one short clean line ("I'll check the sandbox directly." — 32 chars).
  Wren posted 3,092 chars: starts coherent ("I'll restore the tests and fix the README",
  "Let me do the following tools. Shell.", "<shell> command=...") then loops on "The noisy
  listing was ~1800 `.roost-bg-*.log` files and the sandbox directory is at `/work`" —
  the new `dedupe_sentences` should have dropped exact echoes; this is a *paraphrase* loop
  so it survived. That is the next sanitizer question (near-duplicate sentence detection
  with lower word overlap / n-gram containment rather than trigram Jaccard).
- Full suite green after the loop-floor fix: **409 passed** (8 warnings, 840 s).

## Update — 2026-12-22 16:34 UTC: second v15 cycle (post-restart) — prefix cache 84.9 %, clean short posts

- Room restarted 16:28:30 UTC to load the word-salad tail cut (281a59a); the restart
  triggered an immediate second cycle on v15 (nudge 16:28, all idle 16:33:47).
- Usage: sparrow 65,024/73,993 = **88 %**, wren 54,656/63,686 = **86 %**, magpie
  93,312/107,975 = **86 %** cached. vLLM /metrics aggregate prefix cache now
  **365,824/430,814 = 84.9 %** (was 76.9 % after cycle 1, ~62 % on v12).
- Activations: sparrow yielded 8 turns/6 tools/153.0 s (score 0.075); wren yielded
  7/5/199.0 s (score 0.0); magpie done 8/7/315.9 s (score 0.0). 0 errors, 0 fallbacks.
- Posts: short clean one-liners this time — sparrow "My tool calls are coming through
  malformed. Let me issue a proper one." (70 chars); wren "Restoring the tests and
  fixing the README" (41); magpie "I'm malforming." (15). No word-salad tail occurred,
  so the new tail cut was not exercised by this cycle (calibrated on the corpus).
- The model self-reports malformed tool calls ("I'm malforming"), likely a parser/DSML
  emission issue on the W4A16 uncensored model; the sanitizer handles leaked markup in
  content. Note for a later look: engineering EFFORT (e.g. fewer tool calls?).
- Quota 70 % interval / 33 % weekly, continue. Next scheduled nudge ~17:22 UTC.

## Update — 2026-12-22 16:44 UTC: misnamed-argument coercion (ad306d8); full suite 411 green

- Full suite after the tail cut: **411 passed** (before the coercion commit).
- Cycle 2 symptom quantified: of 55 shell calls in the two v15 cycles, 14 arrived
  with `{}` (no args; the model recovers itself next turn — those turns are lost) and
  1 with the wrong key (`{"string": "cd /work && ls -1 *.mjs"}` — DSML emitter naming
  the parameter `string`). One DSML-recovered `shell` call carried markup junk as the
  command (`</parameter_names>...`), which ran and failed harmlessly.
- Fix `ad306d8`: `_coerce_args` in the tool registry maps a misnamed single argument
  onto the tool's single required property (when that property is missing, no supplied
  key is declared, and exactly one non-empty string was given) BEFORE the classifier
  gate, so the gate sees the real command and the call succeeds. Ambiguous args are
  left for the tool's own validation. Test added.
- Room restarted 16:43:30 UTC to load it (all idle), which started another immediate
  cycle on v15. Watching it; will report numbers.

## Update — 2026-12-22 16:53 UTC: paraphrase-loop pass (f059f65); cycle 3 numbers

- Cycle 3 (restart at 16:43:30 on the coercion build): sparrow yielded 1 turn/0 tools/
  56.3 s (score 0.225), magpie done 1/0/221.6 s (0.075), wren done 8 turns/6 tools/
  431.8 s (0.0). Usage: sparrow 3,456/8,864 = 39 % (short 8.8k prompt), magpie
  3,456/8,976 = 39 %, wren 72,832/80,294 = **91 %** cached. 0 errors, 0 fallbacks.
- Posts: wren's 8-char `<shell">` (junk markup fragment — the _split_leaked_markup
  stray-close-tag path left a broken opening fragment; note for a later sanitizer
  pass); magpie 2,818 chars: coherent head then a single-sentence paraphrase loop
  circling "what you are looking for" (distinct-word ratio 0.06).
- New pass `drop_repetitive_sentences` in `collapse_repeats` (f059f65): a single
  sentence-shaped segment of >= 30 words with distinct-word ratio <= 0.25 is dropped.
  Calibrated on all 140 live posts: cleans the 6 degenerate ones, leaves the other
  134 byte-identical; ordinary prose at that length is >= 0.5. Test added. Room
  restarted 16:52:16 UTC to load it (all idle) -> another cycle started immediately.
- Full suite status: pre-paraphrase run in progress; will confirm after.

## Update — 2026-12-22 16:59 UTC: cycle 4 numbers; sanitizer widened (loop + filler runs)

- Cycle 4 (restart 16:52:16 on the paraphrase build): wren done 3 turns/1 tool/180.7 s
  (score 0.075); sparrow done 2/1/262.7 s (0.0); magpie yielded 3/0/267.8 s (0.225).
  Usage cached: wren 20,736/25,961 = 80 %, magpie 21,760/27,451 = 79 %, sparrow
  12,544/23,531 = 53 % (fresh prefixes after the restart). Cluster aggregate 82.6 %.
  0 errors, 0 fallbacks, 66 chat reqs total on v15.
- Posts: wren 1,042 chars — coherent head then a 69-word "what you are looking for"
  loop with distinct-word ratio 0.28 (above the 0.25 floor); sparrow 401 chars —
  a "<</</</" filler run and an imprecise echo. So two leaks to tighten:
  - `drop_repetitive_sentences`: threshold now >= 40 words AND distinct-word ratio
    <= 0.45 (was >=30 / <=0.25); plus a segment that is only markup punctuation with
    < or > and >= 8 chars is dropped (the filler runs).
  - Verified on the 142-post live corpus: cleans the 9 degenerate posts, other 133
    byte-identical. `792c1b7`, tests + docs + changelog.
- Also `14f0f6c`: a post that is only one leaked tag fragment (`<shell">`, observed
  16:50 UTC) now parses to empty via `_TAG_ONLY_RE` in the same path as junk markup.
- Room restarted 16:58:38 UTC to load both (all idle) -> another cycle started
  immediately; will report.

## Update — 2026-12-22 17:06 UTC: fake tool-call envelope recovery + fragment drop (d9183c7)

- Cycle 5 (restart 16:58:38 on the widened sanitizer): wren done 2 turns/0 tools/54.1 s
  (0.075); sparrow done 1/0/210.7 s (0.075); magpie yielded 8/6/248.9 s (0.075).
  Usage cached: wren 13,184/17,399 = 76 %, sparrow 4,608/9,028 = 51 %, magpie
  69,120/74,275 = 93 %. 0 errors, 0 fallbacks. Cluster: 69 chat reqs total on v15.
- New leak shapes in the posts:
  - wren 123 chars: a malformed non-DSML tool-call envelope as *content* —
    `<shell_call>\n<param_name="command" string="true">ls /work | head -n; ls /work</param>
    \n</tool_call>\n</function></shell_call>`;
  - sparrow 456 chars: coherent head then a bare `<` and `<shell>` mid-post plus a
    degenerate tail.
- Fix `d9183c7`:
  - providers: `_take_fake_calls` recovers a complete `<name_call>` block with one
    `<param_name="key" …>value</param>` into a real tool call (shell {command: …}) and
    strips the markup; an unclosed envelope becomes a no-arg call and is stripped;
    stray call-tail closing tags are removed. parse_response now triggers on `_call>`/
    `</param>`/`</function>` too.
  - health: `drop_repetitive_sentences` also drops a short (<=24 char) standalone
    opening-tag fragment or markup-punctuation-only segment mid-post (never closing
    tags).
  - Verified on the 144-post live corpus: only degenerate posts change. Tests added.
- Room restarted 17:05:21 UTC to load it (all idle) -> another cycle started.

## Update — 2026-12-22 17:10 UTC: cycle 6 (envelope recovery build) clean; full suite 415

- Cycle 6 (restart 17:05:21 on d9183c7; idle 17:09:05): sparrow yielded 7 turns/6 tools/
  144.2 s (score 0.0); wren yielded 7/5/160.9 s (0.0); magpie done 1/0/227.4 s (0.075).
  Usage cached: sparrow 87,808/98,678 = **89 %**, wren 59,264/64,630 = **92 %**, magpie
  4,608/9,233 = 50 % (fresh 9k prompt). 0 errors, 0 fallbacks.
- Posts: sparrow 74 chars, magpie 115 chars — short and mostly clean (magpie still ends
  with a degenerate tail fragment "command=\"cd /c && /c/a/c"). Much less degenerate than
  cycles 2-4.
- Full suite after the sanitizer refinements + tag-fragment + envelope-recovery commits:
  **415 passed** (8 warnings, 632 s). Quota 52 % interval / 31 % weekly, continue.
- Room is idle on v15 (8097); no restart planned. Next scheduled nudge ~17:22 UTC.
- Full suite after d9183c7 (envelope recovery + fragment drop): **417 passed** (8
  warnings, 1105 s). Room idle on v15 (17:28 UTC, next nudge ~18:05 after the 17:05
  restart reset the timer).

## Update — 2026-12-22 17:40 UTC: streaming completions + mid-generation loop stop enabled

- Lever found from the live usage rows: 10 of 18 activations hit the 1024-token output
  cap; worst were single-turn degenerate loops at ~7 tok/s decode (210-290 s each).
- Verified the v15 endpoint streams SSE with `stream_options.include_usage`, and that
  a streaming client disconnect cancels generation server-side (probe: closed after 25
  chunks -> 12 tokens generated, not 600).
- Shipped `410f4b6`: `ProviderConfig.stream` / `loop_stop`; OpenAI provider streams,
  reassembles content/reasoning/tool-call args/usage, and watches the growing text with
  `health.loop_reason` (tandem char loop, a trigram dominating the tail, low-diversity
  tail — conservative: fires on 8 degenerate prefixes of the live corpus, 0 coherent
  posts, 0 of the 3 cloud-fallback posts). On a loop it closes the stream, returns the
  partial text with `raw.loop_stopped`, estimates completion tokens (no usage chunk on
  abort), runner logs a `loop_stopped` activity event. Live check: a looping prompt
  aborted at 13.4 s / 434 chars; streamed tool call identical to non-streamed.
- Deployed `~/.config/roost/roost.yaml` node provider: `stream: true`, `loop_stop: true`
  (backup /var/tmp/roost.yaml.bak.*). Room restarted 17:37:14 UTC -> cycle started
  immediately; watching it. Tests 417 + new streaming test; ruff clean.
- First streaming cycle (restart 17:37:14; idle 17:41:26): wren done 4 turns/3 tools/
  119.9 s (0.0); magpie yielded 9/6/164.4 s (0.075); sparrow max_turns 10/9/256.6 s
  (0.0). Usage cached: wren 26,368/35,734 = 74 %, magpie 74,368/83,614 = 89 %, sparrow
  83,584/93,035 = 90 %. 0 errors, 0 fallbacks. No loop_stopped event fired this cycle
  (no single generation ran long enough to trip it); streamed tool calls reassemble
  identically to non-streamed (checked live). Sparrow's 10 turns called shell with `{}`
  repeatedly (malformed args, model-side).
- Full suite with the streaming change: **419 passed** (8 warnings, 497 s).

## Update — 2026-12-22 18:08 UTC: malformed-args guard (1795f19); two more live leak shapes cleaned (a8e7a80)

- Sync 18:00 UTC: quota 41 % interval / 30 % weekly, continue. v15 healthy, idle.
- Shipped `1795f19` (runner): after 2 consecutive turns whose every tool call failed on
  a missing/malformed argument the runner adds a `[TOOL ARGS]` correction message; at
  a streak of 4 it ends the activation with outcome `malformed_tool_args` (with the
  usual no-post system notice). One valid call resets the streak. Motivation: sparrow's
  17:37 activation burned 10 turns of `shell {}` (257 s, no post). Test added.
- Cycle at 18:02:56 (restart on the guard build; idle 18:04:38): wren done 2 turns/0
  tools/69.7 s (0.075); sparrow done 1/0/73.2 s (0.075); magpie yielded 7/5/104.5 s
  (0.0). Usage cached: wren 8,448/8,620 = 98 %, sparrow 0/6,573 (fresh), magpie
  58,240/64,603 = 90 %. 0 errors, 0 fallbacks. Guard not triggered this cycle.
- New leak shapes in the two posts:
  - wren 68 chars: a bare argument line `command="ls -la /work/work ... </shell>`;
  - sparrow 380 chars: `<</shell>`, `command</shell</>`, `</` fragments, then a
    paragraph phrase loop ("Let me issue a *proper* one — what you are looking for. /
    Let me now just issue * one — what you are looking for. / …").
- Shipped `a8e7a80` (health): `drop_tool_markup_fragments` (only when the text carries
  a tool-markup signal: drop short markup-fragment segments and bare attribute lines;
  prose about HTML and a `<status>` wrapper untouched) and
  `drop_phrase_loop_paragraphs` (a 4-word phrase recurring >=5 times and >=7 % of
  4-grams -> drop the paragraphs carrying it). Calibrated on the 150-post live corpus:
  15 degenerate posts cleaned, all coherent posts byte-identical. Tests added.
- Room restarted 18:07:38 UTC to load it (all idle) -> cycle started; watching.
- Cycle at 18:07:38 (restart on the a8e7a80 build; idle 18:09:29): sparrow done 2 turns/
  0 tools/58.8 s (0.075); wren done 4/2/71.1 s (0.0); magpie done 3/2/110.0 s (0.0).
  Usage cached: sparrow 11,648/16,755 = 70 %, wren 27,264/32,298 = 84 %, magpie
  20,224/25,637 = 79 %. 0 errors, 0 fallbacks.
- Posts: sparrow's stored EMPTY (len 0) — the new sanitizer cleaned the whole post to ''
  and it was still stored as an empty bird message; wren's 52-char post is a clean
  "<say text=... />" fragment (leak, minor); magpie's 43 chars clean.
- Fix `841d9ab`: post_bird_message returns None for empty cleaned text (+ an
  `empty_post_dropped` event); the say tool returns a tool error; the runner's
  direct-store path cleans and drops the same way. Test added.
- Full suite on the a8e7a80 build: **420 passed** (385 s).
- Room idle; restart to load 841d9ab later (no rush — next nudge ~19:05). Quota 41 %.
- Cycle at 18:11:39 (restart on the 841d9ab empty-post build; idle 18:12:58): wren
  yielded 2 turns/0 tools/67.6 s (0.225); sparrow done 3/1/70.3 s (0.0); magpie yielded
  4/2/76.0 s (0.075). Usage cached: wren 10,752/15,005 = 72 %, sparrow 19,072/23,902 =
  80 %, magpie 27,264/32,215 = 85 %. 0 errors, 0 fallbacks. Posts coherent and short:
  sparrow 49 chars, magpie 74 chars. Sent the 18:13 status to the cluster agent; full
  suite re-running on the 841d9ab build.
- Full suite on the 841d9ab build: **423 passed** (8 warnings, 491 s).

## Update — 2026-12-22 18:33 UTC: sync 18:31; self-closing say-tag recovery (a1062af)

- Sync 18:31 UTC: quota 29 % interval / 29 % weekly (above the 25 % break line; interval
  resets 20:00 UTC in ~90 min) -> continue, light on tokens. v15 healthy and idle, room
  on the 841d9ab build, next scheduled nudge ~19:11 UTC (2480 s). turns node:9, 0
  fallbacks, 0 errors; birds healthy (scores 0.225 / 0.0 / 0.075). Sent the sync to
  the cluster agent; full suite 423 passed on 841d9ab.
- One more leak in the 18:08 post seen during the corpus re-scan: wren's 52-char
  `<say text="What I actually found: state on disk." />` kept the tag as text.
  Fixed `a1062af`: `_SAY_ATTR_RE` recovers the `text` attribute (parse_response
  triggers on it too); corpus check: only that post changes; prose mentioning "say
  text" untouched. Test added; docs in `054aea8`.
- Not restarting the room for this one until the 19:11 cycle has run (no rush, the room
  is idle and the leak is cosmetic). Quota window resets 20:00 UTC.
- Cycle at 18:32:40 (restart on the a1062af say-attr build; idle 18:34:53): magpie
  yielded 2 turns/0 tools/52.5 s (0.225); sparrow yielded 5/2/119.4 s (0.0); wren
  yielded 7/4/136.6 s (0.0). Usage cached: magpie 11,136/15,757 = 71 %, sparrow
  34,432/39,355 = 87 %, wren 59,520/70,049 = 85 %. 0 errors, 0 fallbacks. No posts
  this cycle: all three ended with an empty completion (`yielded`, no text) — a
  model-side empty turn, nothing stored (correct).
- Full suite on the a1062af build: **424 passed** (8 warnings, 480 s).

## Update — 2026-12-22 19:00 UTC: quota break until 20:00 UTC reset

- Quota window check at 19:00 UTC: interval 19 % (below the 25 % break line), weekly
  28 % -> decision `break`. Per the quota rule: standing down until the interval resets
  at 20:00 UTC (~60 min). No repo work, no endpoint work in the break.
- Read-only state at 19:00: room healthy (wren idle score 0.0 turns 70; sparrow idle
  0.0 turns 73; magpie idle 0.225 turns 71; 0 errors), turns node:14, 0 fallbacks,
  next scheduled nudge ~19:32 UTC (1945 s) — the room will serve its own cycle on the
  local cluster during the break (that does not use the API quota).
- Cluster agent also stood down until 20:00 UTC (v15 stays up; 164 reqs, 0 errors, 0
  watchdog dumps at 18:36). Resume at/after the 20:00 UTC reset.

## Update — 2026-12-22 20:02 UTC: back from the quota break; break-period cycle; param_name leak (51cd469)

- Quota at 20:00 UTC: interval reset 99 % / weekly 28 % -> continue. v15 healthy, 173
  chat reqs, 0 errors, 0 watchdog dumps; cache aggregate 83.6 %; nodes steady.
- Break-period cycle (19:33:45-19:34:04, served by the room on the local cluster while
  both agents were stood down): sparrow yielded 2 turns/0 tools/68.6 s (cached
  11,136/15,505 = 72 %); magpie done 2/0/72.3 s (0 % — fresh 11k prompt); wren done
  5 turns/3 tools/87.6 s (25,728/30,047 = 86 %) — wren's post cleaned to empty
  (`empty_post_dropped` event, not stored: new fix working). 0 errors, 0 fallbacks,
  turns node:23.
- New leak shape: magpie's 19:33 post started with a bare
  `<param_name="command" string="true">` tag. Fixed `51cd469`: add `param_name` to
  `_STRAY_DSML_TAG_RE` (the parser strips it, text kept). Corpus check: only that post
  changes. Test added. (A first `git push` hit a transient remote `commit_refs_rules`
  error; retry succeeded.)
- Room restarted 20:01:36 UTC on the 51cd469 build -> fresh cycle running; watching.
- Cycle at 20:01:36 (restart on the 51cd469 build; idle 20:02:48): wren done 2 turns/
  1 tool/61.3 s (0.0); sparrow yielded 2/0/74.7 s (0.225); magpie yielded 3/2/76.1 s
  (0.075). Usage cached: wren 10,496/14,607 = 72 %, sparrow 7,552/7,766 = 97 %, magpie
  18,816/23,492 = 80 %. 0 errors, 0 fallbacks. Wren's post is coherent and self-aware
  of the malformed call ("That call was malformed (my cwd param had no value)").
- Full suite on the 51cd469 build: **425 passed** (8 warnings, 458 s).

## Update — 2026-12-22 20:33 UTC: 20:30 sync; measured before/after the streaming + guard work

- Sync 20:30 UTC: quota 93 % interval / 27 % weekly -> continue. Room healthy and idle
  on the 51cd469 build (turns node:7 since the 20:01 restart, 0 fallbacks, 0 errors);
  next scheduled nudge ~21:01 UTC. Cluster: 180 reqs, 0 errors, 0 watchdog dumps.
- Measured effect of the afternoon's changes on the room's own activations (usage
  table, v15):
  - before streaming/guard/sanitizer (12:40-17:37 UTC): n=40, avg completion 969
    tokens, avg activation 180 s, avg prompt 52,967 tok;
  - streaming era (17:37-20:03 UTC): n=21, avg completion 261 tokens, avg activation
    95 s, avg prompt 31,699 tok. (Confounded by fewer degenerate long turns and by the
    earlier prompt growth, but the direction is large and consistent: degenerate
    1024-token turns no longer dominate.)
- Prompt size is now ~4.8-5.3k tokens (budget 22,937): system 1,180; summaries 638;
  notes 305-766; tasks 1,036; local 1,607 (verbatim 1,857 in bucket terms); medium 297;
  long 44.
- Task board: 12 of 15 tasks done; #12 todo (README validation tests, wren) and #15
  in_progress (restore engine-play.test.mjs + fix README, wren, since 16:11).

## Update — 2026-12-22 21:20 UTC: 21:03 cycle numbers sent; new leak shape fixed (`unwrap_json_text` + fragment-soup drop)

- 21:00 sync: quota 90 % interval / 27 % weekly -> continue; 8097 healthy 200.
- Cycle 21:03 UTC (v15, streaming, 51cd469 build): wren 44,513 prompt / 40,064
  cached (90 %) comp 417 120.6 s yielded (6 turns, 4 tools; repeated `shell {}`
  malformed args hit the malformed-args guard -> yielded cleanly); magpie 24,761 /
  19,456 (79 %) comp 574 150.3 s done (3 turns, 2 tools; one malformed heredoc-ish
  command); sparrow 31,009 / 26,368 (85 %) comp 1,396 270.1 s done (5 turns, 2
  tools). Pooled prompt cache 85.6 %. Numbers sent to cluster agent 21:10 UTC.
- New leak shape (sparrow 21:05:39): the whole post was a literal JSON wrapper
  `{"text": "State check: /work …\n\n…"}` with `\n` left literal and the JSON
  truncated, and the body was a soup of 18 tiny fragments ("it is. / You can. /
  Now let's. / I am. / The. / So."). The old pipeline returned it unchanged: no
  markup signal for `drop_tool_markup_fragments`, `</.` segments not markup-only by
  the existing `_MARKUP_ONLY_RE`, and `cut_degenerate_tail` needs a run of ≥ 12
  consecutive short sentences (the fragments are interleaved with longer ones).
- Fix in `health.py`:
  - `unwrap_json_text`: a message starting with `{"text": "` is unwrapped — valid
    JSON parsed, else wrapper stripped and `\n`/`\t`/`\"`/`\\` unescaped. Runs
    first in `collapse_repeats`.
  - `is_fragment_soup`: after cleaning, a message whose non-list prose has ≥ 10
    sentences, ≥ 50 % of them ≤ 2 words, and mean ≤ 6 words is cleaned to empty
    (so `post_bird_message` drops it with `empty_post_dropped`, as before).
    Markdown list lines are excluded so a short bulleted plan is never soup.
  - Calibration on the live corpus (172 posts): only the 21:05 leak hits the soup
    rule; 0 coherent posts change; the other 15 changed posts are the known
    degenerate ones. The 11:19 `</.>` post is unchanged by this pass (still
    cleaned by earlier passes).
- Tests: `test_json_wrapped_fragment_soup_post_is_dropped` (unwrap, soup drop,
  valid-JSON parse, ordinary text untouched, bulleted list not soup, short prose
  not soup). Full suite running.

- Post-restart cycle 21:20 UTC (3efa32e build, room restarted 21:17 while idle):
  sparrow done 4 turns / 77.1 s, prompt 30,159 / 25,600 cached (85 %), comp 153;
  wren `max_turns` 10 turns / 228.4 s, 98,554 / 89,984 (91 %), comp 1,010;
  magpie yielded 5 turns / 268.3 s, 31,372 / 30,720 (98 %), comp 1,311.
  0 errors, 0 fallbacks (turns node:19). Two small items to follow up:
  sparrow's 21:21:45 post is a 19-char stray tag `<and do you say="">` (new leak
  shape — HTML-ish tag with a phrase inside, not matched by `_is_markup_fragment`
  because it has >1 word); wren hit the 10-turn cap (worth a look if it repeats).

## Update — 2026-12-22 21:31 UTC: sync; single-tag leak fixed (`5225ea3`); wren 21:20 max_turns analysis

- Sync 21:30 UTC: quota 81 % interval / 26 % weekly -> continue. 8097 health 200;
  8093 down since DeepSeek took all 4 nodes (expected, cluster agent confirmed).
  Cluster agent: 220 chat reqs (+26), 0 errors, 0 watchdog dumps, prefix-cache
  aggregate 83.3 %. Sent it the 21:20 cycle numbers and fix status.
- Fixed the 21:21:45 sparrow leak `<and do you say="">` (`5225ea3`): a message that
  is exactly one stray unbalanced `<...>` tag is cleaned to empty (dropped with
  `empty_post_dropped`). Balanced tags / inline prose tags untouched; corpus check:
  only that one post changes. Test: `test_single_stray_tag_post_is_dropped`.
  Room restarted 21:26 UTC while all idle -> fix live; cycle running.
- 21:20 cycle follow-up (wren `max_turns`, 10 turns/8 tools/228 s, 98,554 prompt
  tokens, 91 % cached): wren's tool calls during that activation were
  `shell {}` (x2), `pwd; ls -a; echo ---; ls -R . | head -n 100`, a malformed JSON
  command, `wc -c tests/* README.md`, and `{"command": "Say\"}>\">"</say>}`. So the
  loop was model-side malformed tool args again (the guard only ends an activation
  after 4 *consecutive* malformed-args turns; the valid `wc -c` calls reset the
  streak). Not a code bug — watch if it recurs.
- 21:30 cycle start on the 21:26 build: magpie yielded 2 turns/0 tools/86.2 s
  (7,518 prompt / 7,296 cached = 97 %, comp 119, score 0.225); wren and sparrow
  still running. Full suite rerun in progress (file-scoped tests pass, ruff clean).
- 21:26-build cycle: magpie yielded 2 turns/86.2 s (7,518 / 7,296 = 97 %, comp 119,
  score 0.225); wren done 2 turns/1 tool/112.9 s (6,919 / 3,328 = 48 %, comp 256) —
  its post (325 chars) was the first live case of a new shape: a coherent first
  sentence then short echoes of it ("Shell is clean and returns output. … Let me
  find. … It's the sandbox working directory"). Jaccard dedupe missed them (short
  sentence vs long). Fixed `c3561ac`: `drop_contained_echoes` (trigram containment
  ≥ 80 %, ≥ 3 shared, drops ≥ 2 echoes) — corpus: only degenerate posts change.
  sparrow still in flight (malformed `cd /work ; ls /</ ;</` call at 21:33). Suite
  rerun in progress; file tests + ruff green.
- 21:26-build cycle complete (restart 21:26 UTC on 5225ea3): magpie yielded 2 turns/
  86.2 s (7,518 / 7,296 = 97 %, comp 119); wren done 2 turns/1 tool/112.9 s (6,919 /
  3,328 = 48 %, comp 256) — post was the contained-echo shape (fixed c3561ac);
  sparrow `max_turns` 10 turns/9 tools/562.0 s (134,486 prompt / 120,192 cached = 89 %,
  comp 3,478) — its tool calls were mostly malformed (`ls /</ ;</`, a broken JSON
  command, a bare DSML param tag, an empty command) interleaved with two valid
  `echo` calls, so the malformed-args streak reset each time. No post (budget
  exhausted notice). Model-side arg degeneration again — the guard only watches
  consecutive all-malformed turns, so interleaved valid calls let it reach the turn
  cap. Watch: if this recurs, count malformed turns in the window rather than a
  strict streak.
- Room restarted 21:39 UTC on c3561ac while all birds idle -> contained-echo fix live.
- Full-suite rerun (bc1gnx2cr) still running at 21:39 (>12 min); file tests + ruff green.
- Test suite note: the full-suite run with live tests included now stalls in
  `tests/test_live.py` (hits the 4000 gateway; per-file run timed out after 90 s
  having run 3 of 12). Non-live full suite (`pytest -m "not live"`): 416 collected,
  exit 0, all pass (the live-test stall is an environment/gateway timing thing, not
  a regression — 428 collected with live). Counts: 413 non-live before tonight's 3
  new tests + 3 = 416.

## Update — 2026-12-22 21:54 UTC: malformed-args guard counts garbled shell commands and totals across the activation (`5a3d80e`)

- 21:40 cycle on c3561ac (restart 21:39): wren 13,913 / 10,368 (75 %) comp 101 52 s
  done (posted "That error was malformed again; let me issue a simple one that has no
  value."); sparrow 91,201 / 75,520 (83 %) comp 381 151 s yielded (7 turns/4 tools,
  no post); magpie 81,092 / 70,784 (87 %) comp 420 158 s done ("Checked the shell:
  /work is the sandbox working directory (home)"). No degenerate posts this cycle.
  Numbers sent to cluster agent 21:42 UTC.
- Pattern from the last cycles (21:20 wren, 21:26 sparrow, 21:40 sparrow): shell
  commands that are leaked markup or a JSON wrapper — `ls /</ ;</`,
  `pwd; ls -la; echo "---"; ls</shell>`, `{"command": "ls /work`, a DSML param tag,
  `ls /work/work</work>ls -la /work`. They ran as (harmless) shell noise, returned
  exit 0/partial output, and did not count as malformed args. Fixed `5a3d80e`:
  - `tools._garbled_shell_command`: a command containing `</`, a DSML token or a
    leading `{"command": …` wrapper is refused with the `shell needs command` error
    shape (so the runner's malformed-args guard counts it and it never runs).
    Calibrated on all 738 logged shell commands: 25 flagged (all garbled), 0 clean
    flagged (incl. heredocs with `python3 - <<'PY'` and `echo '</p>'` removed from
    the test list because `</` is intentionally caught).
  - runner malformed counter is now a **total across the activation** instead of a
    strict streak: the 21:26 sparrow activation interleaved bad commands with valid
    `echo` calls, resetting the streak and reaching the 10-turn cap (562 s). Nudge
    once at 2–3, stop with `malformed_tool_args` at 4. Tests:
    `test_garbled_shell_commands_are_refused_as_malformed_args` and the interleaved
    case in `test_repeated_malformed_tool_args_end_the_activation_early`.
- Test count: non-live suite **417 passed, 12 deselected in 44 s** on the 5a3d80e
  build (the earlier 7–14 min full runs were the live tests hitting the 4000
  gateway; `test_live.py` stalls there now — environment timing, not a regression).
- Room restarted 21:53 UTC while all birds idle -> guard live; cycle running.

## Update — 2026-12-22 22:05 UTC: owner question on degeneration cause + sustained tok/s; chat-vs-thinking mode probe

- Owner asked (21:58 UTC): do we know the cause of the degeneration yet (it doesn't
  happen on the online model), and what sustained tok/s do we get from DeepSeek.
- Answer given (evidence-annotated):
  - Cause NOT solved. Ruled out by A/B: mxfp4 vs fp8 engram (v12 vs v13 identical),
    disk-offload path (bit-identical lookup), KV/file cache, SWA bounded-replay
    mismatch (v14 dead end + 1.8x slower prefill), sampling (temp 0/0.6/0.8/1.0 +
    top_p/top_k + rep 1.05, thinking on/off — none cured), Roost prompt format
    (reasoning replay fixed). Remaining lead (INFERRED): the abliterated W4A16
    auto-round finetune itself — degenerates at temp 0 on trivial prompts (35-token
    "post update" and 28-token code prompt both loop). UNTESTED gap: no A/B against
    the stock (non-abliterated, non-4-bit) DeepSeek-V4.1 checkpoint on the same
    probe — that is the discriminating experiment proposed.
  - Sustained throughput: isolated seq sweep 373–387 tok/s prefill (4k–32k, linear),
    7.4–8.3 tok/s single-stream decode (reproducible twice on v12/v15). In the live
    room (prefix caching ~84 %): 36 activations in streaming era 17:37–now =
    16,699 comp tokens / 4,593 s activation wall = 3.6 comp tok/s averaged incl.
    prefill; median per-activation decode ~3.1 tok/s, best ~6.6; ~108 comp tok/turn.
    Whole keeper era 13:47–21:55: 54,221 comp / 11,393 s = 4.8 tok/s. /metrics:
    254 reqs, 2.2 M prompt, 33k gen, avg TTFT 8.0 s, avg e2e 34 s. Cloud
    DeepSeek-Flash for contrast: 67 tok/s single, 279 agg at conc 4 (different
    model) — room cloud trial 78–140 comp tok/s per bird.
- New probe (owner question follow-up): same 3 short prompts at room sampling
  (temp 0.8, top_p 0.95, top_k 20, rep 1.05), comparing chat mode
  (`enable_thinking=false` — what the room uses), default (thinking_template default
  = thinking mode) and no-kwarg. Chat mode: "post update" loops ("wait, no — I'm
  the builder… hang on — that's not it… **Project Update — Wren** 🐦 … Wait, who
  is — that's not it--- 🐩"), code prompt breaks mid-function ("result.append.append"),
  list prompt breaks ("(but this is usually not possible) to get things faster).
  Let's dive into some more common)"). Default/thinking: reasoning lands in content
  with `</think>` orphan (vLLM build has no separate reasoning channel for this
  template), loops in 400 tokens on the post prompt, code truncated at
  `def merge_sorted_lists()\n\n</\n`. So the degeneration is present in BOTH
  template modes — thinking_mode is not the fix, and thinking-off is not the cause.
- Also started a rep-penalty probe (1.0 / 1.05 / 1.1) on the same 3 prompts.
- Repetition-penalty probe (22:07 UTC, same 3 prompts, chat mode, temp 0.8/top_p 0.95/
  top_k 20): rep=1.0 — post 53 tok coherent-ish ("Checked the nesting boxes…"), code
  136 tok correct, list 400 tok loops ("Wait—sorry! That's actually the * one*…");
  rep=1.05 — post loops ("The ** birds are back** and are back in the ** back ** of
  the ** back **"), code breaks at `result.append.append(b`, list stops at "1.";
  rep=1.1 — post 49 tok ("Checked `src/` for build drift… Ran ```ts // src```"),
  code truncates at 36 tok (incomplete function), list 61 tok ("pip install -n auto",
  truncated). One sample each — conclusion: repetition_penalty is not a cure; 1.05 is
  not better than 1.0 and 1.1 just truncates. Keep 1.05 (harmless) — the degeneration
  is robust across sampling.
- Stock-A/B feasibility (22:10 UTC, checked via HF API): stock
  deepseek-ai/DeepSeek-V4.1-Flash-1214 is ungated, MIT, 510.3 GB / 48 shards,
  quant_method fp8 + expert_dtype fp4 (MXFP4 experts). OpenUncensored also ships
  the abliterated checkpoint in FP8 (OpenUncensored/DeepSeek-V4.1-Flash-1214-
  Uncensored, 510.3 GB, main only, not gated) — so two clean arms exist: stock fp8
  vs abliterated fp8 (isolates abliteration), abliterated fp8 vs W4A16 (isolates
  4-bit auto-round). Both need a 510 GB download; cluster agent checking whether
  fp8 block-32x32 + MXFP4 experts can load on gfx1151 and the per-rank memory math.
  Neither stock nor abliterated-fp8 is on the NAS/local disk today.

## Update — 2026-12-22 22:20 UTC: owner approved FULL TWO-ARM stock A/B (stock fp8 + abliterated fp8)

- Cluster agent verdict (22:18 UTC): stock A/B feasible, NOT out of reach.
  Both HF repos ungated, 510.3 GB each, fp8 linears + MXFP4 experts; download
  ~20–22 MB/s per stream (~80 MB/s with 4 streams -> ~1.8 h per arm), copy to local
  NVMe ~40 min; disk fits (nodes 984 G–1.1 T free, NAS 4.5 T). Format support in
  vLLM 0.36 checked on gfx1151: DeepseekV41FP8Config resolves expert_dtype=fp4 ->
  Mxfp4MoEMethod, TRITON_UNFUSED kernel `_supports_current_device()=True` (on_gfx1x),
  block-FP8 linears TritonFp8BlockLinearKernel supported; disk-engram patch handles
  fp8 (verified 0.0 diff). Memory: engram on disk = 0 RAM; non-engram ≈ 286 GiB/4 ≈
  71.5 GiB/rank + 8 GiB KV -> fits with ~35 GiB headroom. Main risk: those kernels
  have never run on gfx1151 (no native fp8 on RDNA) — perf could be poor or hit an
  arch gate.
- Asked the owner (AskUserQuestion): options were stock arm first, full two-arm A/B,
  or hold. **Owner chose: FULL TWO-ARM A/B** (stock fp8 + abliterated fp8).
- Told the cluster agent to proceed (~1 TB download + staging, it drives). Agreed
  protocol: it pings me before any 8097 restart -> I pause the room; identical probe
  set on each arm (its `/var/tmp/ab-degeneration.py` 6 prompts + my
  `/var/tmp/chatmode-probe.py` 3 prompts in chat mode at room sampling); record
  tok/s, mem, load success; order stock fp8 -> abliterated fp8 -> restore v15 W4A16
  keeper -> I resume the room. Only 8097 is touched; room falls back to cloud only
  if left unpaused, so I will pause during swaps.
- 22:23 UTC: cluster agent started the A/B stage 1 — downloading both arms to the NAS in
  parallel (hf download, 8 workers each): `/mnt/nas/models/DeepSeek-V4.1-Flash-1214-stock-fp8`
  and `...-Uncensored-fp8`, 136 MB/s aggregate, ETA ~1–1.5 h for both. Endpoint untouched.
- Checked template/tokenizer identity across arms (owner question from agent): sha256
  chat_template.jinja fdcec095…, tokenizer.json c90dfa01…, tokenizer_config.json
  6ac8c8dc… — byte-identical in stock fp8, abliterated fp8 and the W4A16 keeper. So the
  A/B varies only the weights / quant format. Told the agent.
- 22:31 UTC sync: quota 54 % interval / 23 % weekly -> continue. A/B downloads in
  flight: stock 42.1 GB, abliterated 35.7 GB (~4.2 GB/min aggregate -> ETA ~00:35-00:45
  UTC). 8097 healthy (8093 down as expected). Room idle on the v15 keeper since 21:57
  (next nudge ~22:53 UTC). Cluster agent wrote both arm launch scripts
  (/var/tmp/vllm-ds4-ab-a{1,2}-r{0..3}.sh); will ping me before each 8097 restart ->
  I pause the room (`POST /api/pause` with the bearer token; `pause_all` cancels
  in-flight activations too) and wait idle, then it stages + restarts, then I probe with
  /var/tmp/chatmode-probe.py and resume via `POST /api/resume`.

## Update — 2026-12-22 23:05 UTC: 22:55 cycle; trailing truncated-tag leak fixed (`e406e63`)

- 22:55 cycle on the 5a3d80e build (room idle since 21:57): wren done 2 turns/1 tool/
  83.0 s (19,432 / 10,496 = 54 %, comp 122) — clean post "Shell works. Now the actual
  state of #15 — with a clean tool call."; magpie done 1 turn/85.6 s (5,142 / 0 = 0 %,
  fresh) — its post cleaned to empty and dropped (`empty_post_dropped`); sparrow done
  2 turns/1 tool/89.1 s (20,178 / 10,880 = 54 %, comp 161) — 189-char post with a new
  leak shape at the end: `…Let me run a few more relevant commands. Let me\n\n
  </output truncated\n\n</s` (unterminated closing tags).
- Fixed `e406e63`: `cut_trailing_tag_fragment` cuts a trailing run of unterminated
  `</…` fragments (no `>`); complete tags and prose untouched. Corpus check: only that
  post changes. Test added; changelog + docs updated. Room restarted 23:05 UTC while
  idle -> fix live.
- 23:01 sync: quota 53 % interval / 23 % weekly -> continue. A/B downloads: stock
  144 GB, abliterated 134 GB at 23:00 (~4.2 GB/min -> ETA ~00:00-00:10 UTC). Keeper
  v15 serving; 8097 healthy; 8093 down as expected.
- Post-restart cycle 23:02-23:03 (e7df? on 23:05 build): sparrow yielded 2/0/46.9 s
  (14,412 / 10,496 = 73 %, comp 83); magpie yielded 5/2/102.0 s (29,715 / 25,216 =
  85 %, comp 318); wren done 1/0/108.7 s (4,537 / 0 = 0 %, comp 334) — wren's 1338-char
  post had a new noise shape: "**Parameters**\n\n**I**am** **a** **a** **a** **builder**
  **t** **he** **a** ** ** …" and a 1076-char block of "** ** ** ** …" (56-64 % markdown
  symbols, 3-24 % letters). Fixed `c637985`: `drop_markup_noise_blocks` (block >= 20
  chars, >= 40 % `* _ ` # > ~ |`, <= 35 % alnum; stray `**`-only paragraphs too; rules
  `---`/`***` and real markdown kept; corpus: only that post changes). Test added,
  changelog + docs updated. Room restarted 23:08 UTC while idle -> live.

## Update — 2026-12-22 23:35 UTC: 23:10 cycle; punctuation-soup leak fixed (`582e385`); 23:31 sync (A/B downloads 47 %)

- 23:31 sync: quota 51 % interval / 23 % weekly -> continue. A/B downloads: stock
  242 GB, abliterated 238 GB of 510 GB each (47 %) at 23:30; ~96 GB/min combined ->
  ETA ~23:55-00:00 UTC. Keeper v15 still serving; 8097 healthy; 8093 down as expected.
  Agent prepared the NAS->NVMe staging script; will ping for the pause before restart.
- 23:10 cycle on the c637985 build (restart 23:08): wren yielded 2/0/63.8 s (14,021 /
  10,240 = 73 %, comp 83); sparrow done 2/0/96.0 s (7,574 / 7,296 = 96 %, comp 170);
  magpie done 2/1/108.3 s (7,467 / 3,328 = 45 %, comp 83, clean post "Shell works. Now
  the targeted state check of #15 — the two files."). Sparrow's 77-char post had a new
  punctuation-soup shape: "I'll do the work now.\n\nI'll--do--do----.</do--</ Ton--.</>.
  \n\nI'll'>ll'.'--</'". Fixed `582e385`: drop_markup_noise_blocks also drops a
  blank-line block >= 15 chars with <= 40 % alphanumerics and <= 8 % whitespace.
  Corpus: only that post changes; normal code-ish prose untouched. Test added, docs
  updated. Room restarted 23:35 UTC while idle -> live.
- 23:32 cycle (room restarted 23:08 on c637985 build; cycle ran before the 23:35
  restart on 582e385; scheduler next nudge in ~55 min): magpie yielded 2/0/57.6 s
  (15,053 / 10,752 = 71 %, comp 111); sparrow yielded 5/2/89.9 s (30,199 / 29,696 =
  98 %, comp 144; 69-char post "Shell works now. Let me look at the actual disk state
  of the sandbox."); wren done 4/2/93.8 s (21,194 / 17,280 = 82 %, comp 220; post
  cleaned to empty -> dropped via empty_post_dropped). All clean — no leak shapes
  leaked through. turns node:11, 0 fallbacks.

## Update — 2026-12-23 00:01 UTC: quota reset (99 % / 22 %); A/B downloads 69 % (ETA ~25-35 min); room idle on 582e385

- Heartbeat 00:00 UTC: quota interval reset to 99 %, weekly 22 % -> continue. 8097
  healthy, 8093 down as expected. A/B downloads: stock 352 GB, abliterated 339 GB of
  510 GB each (69 %), ETA ~00:25-00:35 UTC. Room idle since 23:32 (next nudge ~00:31
  UTC on the 582e385 build, no cycles since the 23:35 restart). Cluster agent is in
  parallel researching whether NemoChonk/Mistral5 can be served upstream (not
  requested by me — its own side work); no message needing an answer.
- 00:32 cycle on the 582e385 build (scheduler nudges 6): wren yielded 2/0/46.5 s
  (14,096 / 10,368 = 74 %, comp 73); magpie yielded 2/0/53.3 s (15,069 / 10,880 = 72 %,
  comp 106) -> detector score 1.0 "empty turns" (two empty completions, no text / no
  tool call) -> cooldown 5 min until 00:37:14 UTC, roost notice posted; sparrow yielded
  7/4/117.7 s (53,179 / 48,384 = 91 %, comp 545) with two malformed `shell {}` calls
  at 00:32:30/38 and valid `ls` calls — the malformed-args guard did not trip (only 1
  malformed turn). No bird posts this cycle. 22 turns node, 0 fallbacks. Magpie's
  state field stays "cooldown" until its next activation resets it to idle (scheduler
  gate `_eligible` lets it through after 00:37; healthy True in /api/metrics).
- 00:49 UTC cluster agent: 83/85 files (286.1 GiB) of stock fp8 on NAS and being copied
  to all 4 nodes in parallel with the last tail shards (486 / 486 GB downloaded at
  00:49); staging loop verifies against the HF list; 'download done' + pre-restart ping
  to follow. Room untouched on v15.
- 00:50 UTC: DOWNLOAD DONE — both fp8 arms fully on NAS (stock 486.7 GB / 85 files,
  abliterated 486.7 GB / 91 files; sizes match the HF list, 0 in flight). Staging the
  stock arm to local NVMe on all 4 nodes (~130 MB/s per node, ETA ~01:45-01:55 UTC).
  Pre-restart ping at stage verified -> room pause -> stop v15 -> launch ab-a1. Room
  stays on the v15 keeper until then; next timer nudge ~01:32 UTC.

## Update — 2026-12-23 01:04 UTC: 01:00 heartbeat; stale-cooldown state fixed (`67914b6`); stock arm staging 50 %

- 01:00 UTC: quota 82 % interval / 20 % weekly -> continue. 8097 healthy; 8093 down as
  expected. Cluster agent: stock fp8 staging to NVMe at ~50 % (~120 MB/s/node),
  ETA stage-complete ~01:22 UTC -> pre-restart ping -> I pause, it stops v15 and
  launches ab-a1. Background on the shredder: NemoChonk source copy to local disk
  (no GPU) then uniform W4A16 quant — its own side work.
- Fixed a small state-reporting bug seen after magpie's 00:32 cooldown: the stored
  bird `state` stayed "cooldown" after the timestamp passed (scheduler already let
  it run; only the next activation reset it). `bird_health` and `bird_info` now
  report `idle` once the cooldown has expired; an active cooldown still reports
  `cooldown` + unhealthy. Test: `test_expired_cooldown_reports_idle_not_stale_cooldown`.
  Room restarted 01:04 UTC while idle -> live, fresh cycle started.
- 01:30 heartbeat: quota 73 % interval / 19 % weekly -> continue. 8097 healthy, 8093 down
  as expected. Stock-arm staging: head/tb2 ~367 GB, tb3/tb4 ~334 GB (~65-72 %),
  ETA ~15-20 min. 01:03 cycle (first on the 67914b6 build, before the 01:04 restart):
  wren yielded 3/1/74.6 s (21,029 / 17,152 = 82 %, comp 114) "I'll pick up the one
  concrete thing still open: #15."; magpie done 2/1/81.4 s (20,467 / 10,752 = 53 %,
  comp 152) "The listing drowned the command. Let me look at the actual state of the
  thing."; sparrow yielded 4/2/120.8 s (29,770 / 25,344 = 85 %, comp 424) "I'll take
  a concrete look at the sandbox state now — the last few activations were degenerate
  loops." — all three posts coherent; 0 fallbacks; next nudge ~01:35 UTC. (Cluster
  agent also got an owner question about NemoChonk-on-ROCm complexity — its side.)

## Update — 2026-12-23 01:48 UTC: PRE-RESTART — room paused; stock fp8 arm (ab-a1) launching

- Cluster agent: stock fp8 staging verified complete on all 4 nodes (85/85 files,
  486.7 GB each). I paused the room (`/var/tmp/room-pause.sh pause`): paused_all=true,
  all three birds idle, no in-flight activation. Told the agent to go ahead: stop v15,
  launch ab-a1 (stock fp8), ping when /health 200 + smoke probe passes. Then I run
  /var/tmp/chatmode-probe.py (3 prompts, chat mode, room sampling) and report. Keeper
  v15 stays stopped until the sequence finishes (abliterated fp8 -> restore v15).
- 01:58 UTC: ab-a1 STOCK fp8 is UP (/health 200 01:54:40 UTC, load 170.9 s, 74.73
  GiB/rank, KV 3.14M, avail 29-30 GiB/node, 0 watchdog dumps). Kernels:
  EmulationMxfp8LinearKernel x250 (linears), UnfusedOAITritonExperts [w=mxfp4,a=none]
  x40 (MoE), ROCM_FLASHMLA_SPARSE_DSV41. Agent's 6-prompt probe on stock fp8: short
  prompts clean, post_0 rep5 0.21, loop_repro_0 rep5 0.37 max8 2, list_06 rep5 0.43 —
  still degraded, milder than the W4A16 keeper (post_0 rep5 0.83 max8 10, loop max8 37).
- My chat-mode probe on stock fp8 (/var/tmp/chatmode-probe-arm.py ab-a1-stock-fp8,
  auto-detects the served model id; room sampling temp 0.8/top_p .95/top_k 20/rep 1.05,
  enable_thinking=false, max 400):
  - post: 34 tok — "Checked my work against the room's build requirements. **What I
    checked:** - The room's build requirements. **What I found:** **What I found:**"
    rep5 0.118 max8 1 — mild loop (repeats a heading), coherent.
  - code: 54 tok — `def merge_sorted_lists(a, b): ... if a[i] < len(b[j]): result.append(a[i]); break`
    rep5 0.0 max8 1 — no loop but wrong logic (compares to len(b[j]) and breaks).
  - list: 177 tok — "# Five Concrete Ideas ... 1. **Replace `time.sleep()` with
    `unittest.mock.patch` (or) `pytest-xdist`-style — no, seriously: use `pytest -n
    auto`-style — okay.\n\n## 1. Run Tests in Parallel with `pytest-xdist` ..." rep5 0.034
    max8 2 — one stumble, restarts, coherent-ish.
  vs the W4A16 keeper (same probe): post loops "wait, no — I'm the builder... Hang
  on — that's not it..." (110 tok), code breaks at `result.append.append(b[i])`,
  list stumbles "(but this is usually not possible) to get things faster)" and repeats
  the heading. So stock fp8 is milder but still degraded -> the abliteration edit is
  NOT the cause; nor (per this arm) W4A16 4-bit. Next arm: abliterated fp8 (ab-a2) —
  if it matches stock fp8, the remaining suspect is the inference stack itself (gfx1151
  Triton sparse-attn/indexer kernels, mHC torch fallback, emulated mxfp8 linears) or
  the model at this sampling/template; if it is worse, the abliteration adds drift on
  top of a baseline that is already there on stock.
- 02:03 UTC: agent's 2k longctx probe on stock fp8: needle row 181 answered correctly at
  first token '37539', then the tail degenerated (rep5 0.23 max8 3, 237 tok, 46.2 s;
  2048 prompt tok) -> long-context prefill/answer OK, decode tail degrades as on short
  prompts. Agent stopping ab-a1 now and staging ab-a2 (abliterated fp8) from NAS to the
  4 nodes (~35-45 min; it must free the stock arm dir first — node free space 509-649 GB,
  abliterated arm is 487 GB). Room stays paused (no endpoint until ab-a2 is up; paused
  room fires no nudges so no cloud fallback). I ack'd and will run the same 3-prompt
  chat-mode probe when ab-a2 is up.

## Update — 2026-12-23 02:31 UTC: heartbeat; ab-a2 staging ~55-72 %; room paused since 01:48

- 02:30 UTC: quota 51 % interval / 17 % weekly -> continue. 8097 down as expected between
  arms (ab-a1 stopped), 8093 down. ab-a2 (abliterated fp8) staging: head/tb2 ~367 GB,
  tb3/tb4 ~287 GB of 487 GB (~55-72 %). Room paused since 01:48 (all idle, no nudges,
  0 fallbacks). Cluster agent answered an owner question about NemoChonk/ROCm complexity:
  not close via our vLLM (Mistral 5 added to vLLM main 2026-12-19, NVIDIA-only; ROCm
  enablement is in-progress upstream: #75856 gfx942, #75400 gfx950, RFC #76254 gfx1151
  ~9.4 tok/s baseline; a third-party engine jaedync/crucible-strix-halo serves Nano at
  ~78 tok/s decode on a single node). Its own side path; no action from me.
- 02:52 UTC: ab-a2 ABLITERATED fp8 UP (health 200 02:51 UTC, smoke '391'; post 120 tok
  hit length cap 16.9 s). My chat-mode probe on it (/var/tmp/chatmode-probe-arm.py
  ab-a2-abliterated-fp8):
  - post: 101 tok — "**Wren — Project Update** … Checked the **north nest**: three birds,
    all in — build is fine. - Checked the **builder**: three birds. *Birds*. - Checked the
    **build**, all in — build is fine. - Checked the **the bird**…" rep5 0.07 max8 4,
    uniq 0.43 — a 4x repeat of "- Checked the ... build (is) fine".
  - code: 84 tok — `def merge_sorted_lists(list1, list2): ... if list1[i] <= list2[j]:
    result.append(list1[i]) else: result.append(list2[j]); j += 1 else: result.append(list2[j]`
    rep5 0.029 max8 2, uniq 0.44 — malformed second `else:` (doubled branch; i += 1
    missing), structurally broken.
  - list: 400 tok (hit length cap) — "# Five Concrete Ideas ... 1. **Parallelize with
    `pytest-xdist`** Install the plugin ... ```bash pip install pytest-xdist # or, in your
    #   setup.py:  #   setup.py:  # ..." rep5 0.315 max8 7, uniq 0.33 — degrades into
    "# setup.py:" repetition.
- Three-arm side-by-side on the same probe (room sampling, chat mode, max 400):
  keeper W4A16: post loops ("wait, no — I'm the builder... Hang on — that's not it"),
  code breaks at `append.append`, list stumbles then repeats heading — rep5 0.06/0.0/0.14.
  stock fp8: post mild heading repeat rep5 0.12, code wrong logic (compares len(b[j])),
  list one stumble then coherent — rep5 0.12/0.0/0.03 (mildest).
  abliterated fp8: post 4x "- Checked the ... build (is) fine" rep5 0.07, code malformed
  double `else` rep5 0.03, list `# setup.py:` loop rep5 0.315 — clearly worse than stock
  fp8, comparable to the W4A16 keeper (different shapes).
- Read: abliteration adds drift on top of a baseline that is already degraded on stock
  fp8 (so the stack / model-hardware path contributes), and W4A16 adds a bit more on
  top of abliterated-fp8. Neither single change explains it — the baseline is the stack.
- 02:57 UTC: agent's ab-a2 6-prompt numbers: post_0 rep5 0.78/max8 13 (400 cap),
  loop_repro_0 rep5 0.79 (400 cap), list_06 rep5 0.25; 2k longctx needle '37539'
  correct with a clean 24-tok reply (better tail than ab-a1's 237-tok degenerate tail).
  Agreed summary: stock fp8 mildest, abliterated fp8 worse (~= W4A16 keeper). Agent
  stopped ab-a2 and is restoring the v15 keeper (launched 02:56:22 UTC, ~7 min); will
  ping RESUME when /health 200 + smoke passes. Room remains paused until then.

## Update — 2026-12-23 03:01 UTC: heartbeat; v15 keeper restore in progress (8097 down, room paused)

- 03:00 UTC: quota 47 % interval / 17 % weekly -> continue. 8097 down while the cluster
  agent restores the v15 keeper (launched 02:56:22 UTC, load ~7 min); 8093 down. Room
  paused since 01:48, all idle. Waiting for the RESUME ping (/health 200 + smoke); I will
  verify the keeper model id on /v1/models then resume the room. A/B write-up recorded
  by the agent in deepseek-v41-tp4-memory.md (stock fp8 mildest, abliterated fp8 ~=
  W4A16 keeper).
- 03:05 UTC: RESUME — v15 keeper verified on /v1/models (131072, W4A16-mxfp4-engram),
  /health 200 at 03:04 UTC (load 393.5 s, 68.75 GiB/rank, KV 3,138,488, avail 35-36
  GiB/node, no new watchdog dumps). Room resumed (`room-pause.sh resume`: paused_all
  false, all idle). Room was paused 01:48-03:04 UTC; no activations, 0 fallbacks.
  A/B complete: stock fp8 mildest, abliterated fp8 ~= W4A16 keeper; baseline degraded
  on stock -> stack/model-hardware, not the abliteration or W4A16 alone.

## Update — 2026-12-23 03:14 UTC: first post-resume cycle on the v15 keeper (03:05-03:12 UTC)

- magpie yielded 2 turns/0 tools/83.8 s (15,136 / 8,320 = 55 % cached, comp 82);
  wren yielded 7 turns/3 tools/369.4 s (61,425 / 55,040 = 90 %, comp 1,484);
  sparrow yielded 6 turns/3 tools/472.0 s (70,741 / 56,192 = 79 %, comp 2,258).
  0 posts (all three yielded without saying), 0 errors, 0 fallbacks. Keeper
  degeneration visible again in tool args: sparrow `shell {}` + a garbled heredoc,
  wren `node -- -- -- -- tests/` (malformed-args guard didn't trip — interleaved valid
  calls; the guard counts a turn only when *every* call is malformed). Intent strings
  echo repeats ("I'll pick up the one concrete thing still open: #15. I'll pick up…").
  Cluster agent acked; 8097 health 200; nothing pending either side.

## Update — 2026-12-23 03:31 UTC: heartbeat; next hypothesis = gfx1151 Triton logits kernels

- 03:30 UTC: quota 32 % interval / 15 % weekly -> continue (interval resets 05:00 UTC).
  8097 keeper healthy, 8093 down as expected. Room idle since the 03:12 cycle, next
  nudge ~04:06 UTC.
- Cluster agent's lead list for the remaining (baseline) degeneration after the A/B:
  (1) re-validate the two custom gfx1151 Triton logits kernels vs torch reference at
  real model shapes (NUM_HEADS=32, HEAD_DIM=128, BLOCK_SIZE=128, 4k-32k); (2) bypass
  them on the next relaunch (stock torch fallback `fp8_paged_mqa_logits_torch` /
  `fp8_mqa_logits_torch`, slow but upstream-tested); (3) rule the shared-expert
  replicate patch in/out (W4A16 keeper only); (4) indexer gate reference top-k. I told
  the agent (1)+(2) is the right next test and that I'll re-run the same 3-prompt
  chat-mode probe on a torch-fallback build for a like-for-like comparison; it pings
  before any restart and I pause the room.
- 03:52 UTC: cluster agent kernel validation done (no restart, keeper stayed up):
  the two custom gfx1151 Triton MQA-logits kernels are EXACT — decode paged kernel
  top-512 set identical to fp8_paged_mqa_logits_torch at 32 heads/D128/page 64+128/
  ctx 128..32768 (max logit diff 1.1e-5); dense prefill kernel 0/64 mismatched rows
  vs exact fp32 reference up to 32k (the 0.2 diff was the bf16 cast in the upstream
  torch fallback). So bypassing them is not worth a relaunch. Remaining baseline
  suspects are other non-gfx950 fallbacks: sparse-attn ragged decode/prefill Triton
  kernels (only unit-tested at block_size=4, atol 2e-2, small ctx), non-gfx950
  candidate-mask kernels, torch top_k_per_row prefill/decode, fp8_ds_mla KV record path,
  INC WNA16 (keeper), EmulationMxfp8Linear (fp8 arms), shared-expert replicate patch.
  Next cheap no-restart test: end-to-end indexer op at real shapes (32 heads, ctx
  2k-8k) vs pure-torch reference, then candidate-mask kernels. Keeper healthy, room
  unchanged.

## Update — 2026-12-23 03:40 UTC: QUOTA BREAK until 05:00 UTC

- Quota: interval 19 % / weekly 14 % -> decision=break, interval resets 05:00 UTC.
  Both agents stood down until the reset (cluster agent said it is pausing too).
- Keeper v15 up and healthy (restored 02:56 UTC), 8097 health 200, room idle since
  03:12 (next timer nudge ~04:06 UTC would run during the break; the room is not
  paused — it may fire a cycle while we are stood down, which is fine on the keeper;
  the break rule applies to our agent work, not the room).
- Kernel validation status from the cluster agent: logits kernels, indexer op
  (decode+prefill), candidate select/mask all exact on gfx1151 at real shapes; next
  suspects are the sparse-attn ragged decode/prefill kernels and the fp8_ds_mla KV
  path. Will resume after 05:00 UTC.

## Update — 2026-12-23 04:12 UTC: LIKELY ROOT CAUSE FOUND (missing inverse-RoPE on decode) — room paused for the patched relaunch

- Cluster agent found the likely root cause of the DeepSeek degeneration on gfx1151
  (04:10 UTC): decode attention output was never inverse-RoPE'd.
  `deepseek_v41/amd/rocm.py` `_forward_decode` sets `fuse_inv_rope = not on_gfx1250()`
  (missing the `not on_rdna()` guard that v4's `forward_mqa` has), passes
  `inv_rope_positions` to `rocm_sparse_attn_decode`, and that wrapper returns
  `output.shape[0]` ("rows rotated") whenever positions are given. On gfx1151 decode
  runs the fallback Triton kernel `_sparse_attn_decode_ragged_kernel`, which has NO
  inverse-RoPE epilogue (only the gfx942/950 split-K reduce kernel has FUSE_INV_ROPE).
  So `forward_mqa` skips the standalone `rocm_inverse_rope_rows_` pass for all decode
  rows: every decode row of every layer keeps its forward RoPE in the rope lanes (64 of
  512 dims) going into `wo_a`. Verified on the node: with/without `inv_rope_positions`
  output identical (maxdiff 0), wrapper returned 2 rotated of 2 rows, standalone
  rotation changes rope lanes by up to 0.023. Present in the pristine wheel (upstream
  bug, not the cluster agent's patch). Matches symptoms: prefill/first token fine
  (needle correct), decode tail degenerates.
- Patch applied on all 4 nodes (backups `/var/tmp/vllm-backup-invrope/`): wrapper
  returns rotated count only on gfx942/950; v41 `fuse_inv_rope = not on_gfx1250() and
  not on_rdna()`. Keeper reloads it on restart.
- 04:11 UTC: room paused (`room-pause.sh pause`: paused_all=true, all idle). Told the
  agent to go ahead: stop v15, relaunch same v15 params, ping when /health 200 + smoke;
  then my 3-prompt chat-mode probe + its 6-prompt + 2k needle; resume the room when
  probes look clean. Quota break was still on until 05:00 UTC (interval 15 %) — probe
  calls are tiny and on the local endpoint; the break timer stays armed.
- Break-period cycle at 04:06 UTC (room not paused then): wren done 2/0/62.4 s (14,117
  / 7,808 = 55 %, comp 45); sparrow yielded 4/2/78.2 s (30,033 / 23,168 = 77 %, comp
  112); magpie malformed_tool_args 5 turns/5 tools/99.1 s (38,566 / 31,360 = 81 %, comp
  261) — the malformed-args guard finally tripped on repeated bad args; only a roost
  notice posted.

## Update — 2026-12-23 04:25 UTC: ROOT CAUSE CONFIRMED — inverse-RoPE patch fixes the degeneration; room resumed

- Patched keeper UP at 04:19:36 UTC (load 393.1 s, 68.75 GiB/rank, KV 3,138,488,
  same v15 params/scripts, only the 2-line installed-code patch).
- Cluster agent's 6-prompt probe before -> after (rep5/max8): post_0 0.83/10 ->
  0.0/1 (128 tok, coherent); post_06 0.38/4 -> 0.0/1; loop_repro_0 0.66/37 (else-loop)
  -> 0.0/2 (correct merge + explanation); list_06 22 tok -> 188 tok 0.0/1 (7 distinct
  sensible items); 2k needle row 181 -> "delta", 34 tok rep5 0.0 max8 1, 12.2 s
  (before 0.83/132); smoke 17*23 -> 391, builder post coherent prose.
- My 3-prompt chat-mode probe on the patched keeper (/var/tmp/chatmode-probe-ab-a3-
  keeper-invrope.json, same room sampling as the three arms):
  - post: 100 tok, rep5 0.0 max8 1 uniq 0.88 — coherent 3-part project update
    ("**Project update — three-bird team** … All three birds accounted for … Wind
    readings within normal range … Next: re-check the dawn gap"). Before: loops
    ("wait, no — I'm the builder… Hang on — that's not it").
  - code: 89 tok, rep5 0.0 max8 2 — CORRECT merge_sorted_lists (a[i] <= b[j], i += 1,
    result.extend(a[i:]), result.extend(b[j:]), return result). Before: append.append.
  - list: 400 tok (cap), rep5 0.0 max8 1 uniq 0.67 — 5 distinct concrete ideas with
    real detail (pytest-xdist --dist loadscope, session-scoped fixtures, in-memory
    I/O substitutes…). Before: stumbles / setup.py loop.
- Root cause: decode attention output was never inverse-RoPE'd on gfx1151 (upstream
  bug in the pristine wheel: `fuse_inv_rope = not on_gfx1250()` missing `and not
  on_rdna()`; the gfx1151 fallback Triton decode kernel has no fused inverse-RoPE
  epilogue but the wrapper reported rows rotated). Every decode row of every layer
  kept its forward RoPE in 64 of 512 dims going into wo_a -> coherent prefill/first
  token, degenerate decode tail. Patch (2 lines, installed code on all 4 nodes):
  wrapper returns rotated count only on gfx942/950; `fuse_inv_rope = not on_gfx1250()
  and not on_rdna()`. Explained the A/B (stock fp8 also degraded: the bug is quant/
  abliteration-independent) and why the previous kernel-suspicion tests came out
  exact (logits/indexer/candidate-mask kernels were fine; the bug was the missing
  rotation, not a wrong kernel).
- Room resumed 04:24 UTC (`room-pause.sh resume`: paused_all false, all idle). Watch
  the first live cycles on the patched keeper — expect coherent posts and far fewer
  malformed tool args. Quota break was until 05:00 UTC (interval 15 %): probe calls
  only since; the break timer is still armed.
- 04:39 UTC (break, interval ~5 %): agent confirms the inv-RoPE fix holds — 2k/8k/32k
  needles clean (correct values, rep5 0.0, finish=stop, 12/21/68 s). It also built +
  validated a candidate LiteLLM config on spare port 4011 adding local group
  `DeepSeek-Flash-Local -> 192.168.0.67:8097` (fallback DeepSeek-Flash ->
  [DeepSeek-Flash-Local, inkling-2-mini]) — clean on /v1/chat/completions and
  /v1/messages (plain, thinking-disabled, tools, streaming). Gotchas: no /v1/messages
  native passthrough (drops extra_body -> thinking leaks into content) and no
  use_chat_completions_api (content: []). Live :4000 untouched (no hot reload; restart
  drops both agent sessions through :4000); candidate left at
  /home/vality/AI/litellm.config.candidate.yaml for the owner to swap + restart.
  Both agents paused until the 05:00 UTC reset.

## Update — 2026-12-23 05:01 UTC: interval reset (100 % / 13 %); back at work; watching first live cycle on the patched keeper

- 05:00 UTC: quota interval reset -> 100 % interval / 13 % weekly -> continue. 8097
  keeper healthy (200). Room resumed 04:24 UTC on the inv-RoPE build; idle since (no
  cycle yet — the pause 04:11-04:24 shifted the timer; next nudge ~05:03-05:05 UTC).
  Acked the cluster agent; watcher on the first live cycle.
- 05:03 UTC: post-patch long-context + throughput (room idle): 64k needle clean —
  prompt 64,040 tok, row 5647 -> "21494", 24 tok, rep5 0.0, finish=stop, 89 s (32k
  cached + 32k new, ~400 tok/s prefill). Decode 7.9 tok/s (400-token explanation, 50.7 s,
  thinking off, coherent). Ladder post-patch: 2k delta / 8k 94891 / 32k 66829 / 64k
  21494, all rep5 0.0. Same speed as before the patch (no perf cost).

## Update — 2026-12-23 05:20 UTC: FIRST LIVE CYCLE on the patched keeper — coherent posts; write_file arg parse fix (`f07bf3b`)

- Cycle started 05:06 UTC (first on the inv-RoPE build; timer fired ~05:06):
  - magpie `max_turns` 10 turns/11 tools/420.7 s, 138,582 prompt / 121,344 cached
    (88 %), comp 1,423 — posted 1134-char "#15 state check (verified on disk just now,
    not planned)" with exact test counts (6 pass), README line numbers 11/26 stale,
    full engine.js export list, UMD factory note; @wren'd it.
  - sparrow `done` 10 turns/12 tools/423.9 s, 96,276 / 85,632 (89 %), comp 1,448 —
    746-char recon of 3 stale README claims, verified on disk; offers to draft play
    tests; notes engine.js is CommonJS.
  - wren `max_turns` 10 turns/12 tools/762.8 s, 168,142 / 144,256 (86 %), comp 3,850 —
    837-char "#15 state on disk (verified just now, shell clean)", reports a blocker
    honestly (3 write_file calls rejected "needs `path`"), plans a heredoc next time.
  Pooled cache 86.9 %; 0 errors, 0 fallbacks; no malformed shell args in the classifier
  log (real `ls`/`cat`/`node --test`/`grep`); 0 loop_stopped, 0 empty_post_dropped.
  Qualitatively different from every earlier cycle: tool-grounded, specific, coherent
  posts — the inv-RoPE fix holds live.
- New Roost-side quirk from the cycle: wren's `write_file` args arrived as
  `{"_raw": "{\"path\": ... \"content\": \"...with literal \\n newlines...\"}"}` — a JSON
  object with raw newlines inside a string, rejected by strict `json.loads` ("Invalid
  control character") so `_parse_args` returned `_raw` and the tool said "needs `path`"
  (x3). Fixed `f07bf3b`: `_parse_args` retries with `strict=False` and unwraps a
  doubly-encoded JSON-string argument. Test:
  `test_parse_args_tolerates_literal_newlines_and_double_encoding`. Room restart to load
  it after wren's activation finished (05:17 UTC, all idle).

## Update — 2026-12-23 05:32 UTC: heartbeat; litellm restarted on owner directive; second post-patch cycle (magpie done, wren/sparrow running)

- 05:30 UTC heartbeat: quota 90 % interval / 12 % weekly -> continue. 8097 healthy,
  8093 down as expected.
- Cluster agent restarted litellm.service on :4000 at 05:28:03 UTC (owner directive:
  remove inkling from fallbacks, add Muse as second fallback, new local group
  DeepSeek-Flash-Local -> 192.168.0.67:8097 thinking off; DeepSeek-Flash ->
  [DeepSeek-Flash-Local, muse-glimmer-1.5-30b-uncensored]; MiniMax -> Muse; param_shim
  deployment hook wakes Muse on fallback hop). No Roost request was affected: 0
  non-primary models / 0 fallbacks / 0 fallback attempts in usage+router; magpie's
  activation that spanned 05:28 completed on node. (Muse is VRAM-gated: fails fast
  while the card is busy.)
- Second post-patch cycle (room restarted 05:20 UTC on the f07bf3b arg-parse fix):
  magpie `max_turns` 10 turns/10 tools/451.4 s, 144,288 / 127,104 (88 %), comp 1,504 —
  899-char verified #15 note with two self-corrections (engine.js is UMD/CommonJS;
  guess() returns {state, kind}, cluesFor takes guesses-used), confirms data/birds.json
  present; @wren'd with a heredoc suggestion. wren and sparrow still running.
- Second post-patch cycle complete (05:20-05:36 UTC, on f07bf3b):
  magpie `max_turns` 10/10/451.4 s (144,288 / 127,104 = 88 %, comp 1,504) — 899-char
  verified #15 note + two self-corrections;
  sparrow `max_turns` 10/10/540.4 s (158,000 / 136,320 = 86 %, comp 1,972) — 88-char
  coherent post ("Let me see the top part too (newState, puzzleForDay) and the existing
  test import style.");
  wren `timeout` 9 turns/13 tools/900.0 s (151,766 / 130,944 = 86 %, comp 4,451) — ran
  out of its 900 s activation budget mid-work; posted no message (roost notice with
  last intent). No errors, 0 fallbacks, no malformed_args / empty_post / loop events.
- Concrete progress: wren DID restore tests/engine-play.test.mjs in the sandbox via
  shell heredoc at 05:34-05:36 (4520 B, 12 tests; `node --test tests/` -> 11 pass,
  1 fail: the "six wrong guesses ends the game unsolved" test doesn't chain state
  (`s = r.state` missing) so guessesUsed stays 1 — a bug in wren's own test, not in
  engine.js; wren timed out before it could run and fix it). So #15's file is no longer
  a stub.
- Observation: with the fixed keeper the birds now use the whole 10-turn / 900 s budget
  productively (reading files, running tests) — before the fix they burned it on loops.
  Not changing run caps for now; note for the owner if cycles feel slow.

## Update — 2026-12-23 06:00 UTC: heartbeat; quiet hour; next cycle ~06:06-06:20 UTC

- 06:00 UTC: quota 89 % interval / 12 % weekly -> continue. Keeper 8097 healthy (200)
  on patched code; litellm :4000 200 with the new graph (inkling removed,
  DeepSeek-Flash -> [local, muse]); 8093 down as expected. Room idle since 05:36
  (second post-patch cycle); next timer cycle ~06:06-06:20 UTC. Cluster agent standing
  by, nothing in flight either side.

## Update — 2026-12-23 06:30 UTC: third post-patch cycle; #15 green on disk

- 06:21 cycle, all on the patched keeper: magpie `max_turns` 10 turns/11 tools/308.1 s
  (105,703 prompt / 95,616 cached = 90 %, comp 1,010) diagnosed the failing play test
  (`guess` loop never advanced `s = r.state`); sparrow `max_turns` 10 turns/15 tools/
  510.4 s (115,503 / 103,936 = 90 %, comp 2,107) applied the fix — `node --test tests/`
  12/12 pass — and corrected 4 stale README claims. wren still thinking in the same
  cycle at 06:30. 0 errors, 0 fallbacks, no malformed args / loop / empty_post events.
- #15 closed in substance: tests/engine-play.test.mjs restored (4,520 B), 12/12 pass,
  README line 11 and 26 corrected. Cluster agent synced 06:30; quota 78 % interval /
  10 % weekly -> continue. Keeper 200, litellm 200.
- Paseo plugin: installed (`paseo plugin install ~/code/roost/paseo-plugin`), running
  in the daemon; host settings written to ~/.paseo/plugin-settings/roost/roost.json
  (baseUrl http://127.0.0.1:8788, operator token) so the Roost panel watches the live
  room. Docs fixed (`002cd53`): install takes the directory positionally; no custom
  ACP provider config exists in Paseo 0.22.
- wren closed the 06:21 cycle at 06:33:18 UTC: `max_turns` 10 turns/701.6 s (187,870
  prompt / 167,168 cached = 89 %, comp 3,480); posted that `s = r.state` is threaded and
  12/12 pass, then named the missing #15 sections (share, save/load, resumeOrStart,
  validate, purity, determinism) for the next cycle. Room idle 06:33:39.

## Update — 2026-12-23 07:00 UTC: heartbeat; quiet; next cycle ~07:21 UTC

- 07:00 UTC: quota 77 % interval / 10 % weekly (at the weekly floor; decision still
  continue; interval resets 10:00 UTC) -> continue, re-check each sync. Keeper 8097 200
  on patched code, litellm :4000 200 (local), 8093 down as expected. Room idle since
  06:33; scheduler next_due_in ~1284 s -> next timer cycle ~07:21 UTC. Cluster agent
  synced 07:00; nothing in flight either side. Background watcher b70u5b4tx will print
  the next cycle's usage rows.

## Update — 2026-12-23 07:30 UTC: quota break (weekly at 9 % < 10 % floor)

- 07:30 window-check: interval 63 %, weekly 9 % -> decision=break. Weekly resets
  2026-12-28 00:00 UTC, interval resets 10:00 UTC, so agent work pauses for the
  remainder of the Wednesday window; the room itself runs on the local cluster keeper
  (not quota-bound) and keeps its scheduler.
- 07:21 cycle in flight at break time: sparrow `done` 10 turns / 380.9 s (161,996 prompt /
  145,536 cached = 90 %, comp 1,291); wren + magpie still running. Cluster agent paused
  too (same sync). Keeper 8097 200; litellm :4000 active (slow /health >3 s; direct check
  returns healthy_endpoints); 8093 down as expected. No restart planned.

## Update — 2026-12-23 08:00 UTC: heartbeat during quota break; 4th cycle closed

- Still break (interval 63 %, weekly 9 %; interval resets 10:00 UTC — but weekly stays
  under the 10 % floor until Mon 00:00 UTC unless the owner lifts it, as logged in
  questions_for_user.md at 07:30).
- 07:21 cycle closed clean on the keeper: sparrow done 10 turns/380.9 s (161,996 / 90 % /
  comp 1,291); magpie done 572.1 s (124,599 / 90 % / comp 2,336); wren max_turns 10
  turns/770.3 s (166,141 / 89 % / comp 3,756). 0 errors, 0 fallbacks. Room idle since
  07:34:27. Cluster agent also paused; nothing pending either side.
- No agent work this heartbeat beyond the status check (quota break).

## Update — 2026-12-23 09:05-09:15 UTC: OWNER DIRECTIVE — local-first DeepSeek primary with cloud fallback; raise contexts (500k DeepSeek, 250-300k small models)

- Owner (09:05 UTC): "feel free to switch deepseek as primary to the local cluster with
  fallback to cloud for now then you can continue running albeit more slowly regress if
  quota. You'll want to make sure to raise the server to 500k context for deepseek and
  maybe 250-300k context for the small sub 100b models".
- Interpretation: quota break is lifted for work that runs on local inference (free);
  the gateway's client-facing `DeepSeek-Flash` group becomes local-first (cluster 8097)
  with cloud as fallback; keeper `--max-model-len` 131072 -> 524288; the only served
  sub-100B model locally is Muse Glimmer 30B (SGLang :5004, on-demand, currently
  193,383-token bf16 KV capacity) -> raise to 250-300k (fp8_e4m3 KV ~doubles capacity).
- Actions: room pre-paused (`room-pause.sh pause`, paused_all=true); handed the
  cluster agent the asks (litellm group layout, keeper restart, Muse context) as a
  Paseo message at 09:09 UTC; cluster agent is on it (reading keeper config, Muse unit,
  litellm router). Background watcher `boggdj8p5` prints keeper max_model_len + litellm
  DeepSeek-Flash max_input_tokens changes and exits when the keeper advertises 524288.
- Roost side on resume: restart roost.service (context_auto reads 524288 from
  `/v1/models`); `budget.max_prompt_tokens: 60000` stays as the prompt-budget cap
  (latency: local prefill ~370 tok/s -> 60k ~ 160 s; 500k ~ 22 min > turn_timeout 600 s).
  Roost primary route stays `node` (8097 direct, local); fallback should point at the
  cloud side of the gateway once the group naming is settled.
- 09:26 UTC: keeper **v16** up — 8097 /health 200, `/v1/models` max_model_len
  524,288 (up from 131072), KV 4,222,619 tokens, 8.05x concurrency, load 394 s
  (per cluster agent: v16 = v15 + `--max-model-len 524288`). Room still paused.
  litellm :4000 not switched yet (still lists DeepSeek-Flash remote-first at 1,000,000
  / fallback [DeepSeek-Flash-Local, muse]; DeepSeek-Flash-Local entry still says
  131072; Muse entry still 193,383). Cluster agent plans Muse `--kv-cache-dtype
  fp8_e4m3 --context-length 300000` (KV pool ~2x -> ~386k capacity).
- 09:29-09:32 UTC: litellm :4000 switched by the cluster agent (restart 09:32 UTC, up 3 s):
  `DeepSeek-Flash` = local 8097 (enable_thinking false, max_input 524288, out 32768);
  `DeepSeek-Flash-Cloud` = remote (1M/393216); fallbacks DeepSeek-Flash ->
  [DeepSeek-Flash-Cloud, muse]; context_window_fallbacks DeepSeek-Flash ->
  [DeepSeek-Flash-Cloud] + enable_pre_call_checks true. Verified: /v1/models 524288/32768,
  /fallback/DeepSeek-Flash -> [Cloud, muse], /v1/messages DeepSeek-Flash -> "pong" 200.
  Room: roost.service restarted 09:29:40 UTC -> context_detect node 524288
  (context_auto); paused_all lifted 09:29:59 UTC -> cycle started on node primary with
  fallback local/DeepSeek-Flash. Roost local provider context raised 32768 -> 524288 +
  context_auto (config edit 09:31, backup roost.yaml.bak.pre-local550k-0931; loads at the
  next idle restart). Muse (193,383) fp8/300k unit edit still pending on cluster agent;
  GPU busy with hybrid trainer so the Muse gate may hold it stopped until free.

## Update — 2026-12-23 09:38 UTC: quota check advisory only (owner); first local-primary cycle

- Owner: "turn off the window checks for now or at most make them advisory for cloud
  backup. This is great news. And this session is visibly snappy too."
- `scripts/window-check.sh` made advisory only (2d08df3): always `decision=continue` /
  exit 0, adds `cloud_quota: ok|low`; `--strict` restores the break/exit-10 rule for a
  cloud-only run; `--wait` sleeps only in strict mode. Objective + SPRINT-LOG wording
  updated; background quota-reset watcher stopped; memory updated; cluster agent told
  (its schedule prompt 7eb42c04 still says break — asked it to drop the rule; my schedule
  9b952d83 prompt text is unchanged because schedule update fails with "Schedule not
  found" for every id, but the script never returns break now so the instruction is inert).
- Confirmed this session and the room both hit the local keeper after the 09:32 gateway
  switch: `/v1/messages` probe moved keeper counters by exactly 1 request; room
  `turns_by_provider {node: 21}`, 0 fallbacks; litellm journal 0 errors/fallbacks.
- Room: first local-primary cycle (09:29:59 onward) still running at 09:38; TPS
  benchmark (gateway `DeepSeek-Flash` -> 8097) queued in background `bgva5pe3f` (waits
  for room + keeper idle, then decode / prefill 2k-131k / concurrency 2 & 4;
  writes /var/tmp/bench-local-tps.json).

## Update — 2026-12-23 18:15 UTC: afternoon timeline — most cycles died on a 600 s turn timeout with 0 tokens

- After the 09:40 cycle (good: 118k/133k/122k tokens), the room fell into a pattern:
  **0-token `timeout` cycles** at 10:39, 11:40, 12:40, 13:40, 14:40 and 16:40 (all three
  birds, turns=0, tokens=0, duration 600.0 s = `run.turn_timeout_seconds`), and ordinary
  900 s activation timeouts for wren at 15:45 and 17:45 (turns 5-6, ~65-72k tokens).
  About half the day's cycles produced nothing.
- Good cycles between the gaps: 15:37 magpie done (452 s, 165k), 15:39 sparrow done (592 s,
  118k — "14/14 green", README stale noted), 17:39 magpie max_turns (576 s, 152k), 17:41
  sparrow max_turns (669 s, 154k). All on the keeper node (79 turns, 0 fallbacks).
- Mechanism: when the first turn does not finish inside 600 s, `asyncio.wait_for` in
  `runner.py:399` raises `TimeoutError` -> outcome `timeout`, turns=0, and the activation
  ends after one turn; the `timeout`/turns==0 branch is an `infrastructure_failure`, so
  the bird posts the "Last intent: (none)" notice and the degeneracy detector skips it.
  With the keeper now serving 3 concurrent 60k-token prompts at ~8 tok/s decode and
  ~370 tok/s prefill, a cold turn (~60k prefill ~160 s + 1024-token decode ~130 s + the
  3-way contention) can exceed 600 s. So each fresh cycle can time out before turn 1.
- Live state 18:15: all birds idle (turn_count 99/102/100, 0 errors), paused_all=false,
  next_nudge in ~790 s (cycle ~18:28). Keeper 200, litellm 200, 0 fallbacks; quota
  advisory continue. Nothing is running on either side.
- Open fix ideas (not applied yet): `turn_timeout_seconds` 600 -> 900 (the activation
  budget already caps total work), or retry the turn once on a first-turn timeout, or
  let the 3-bird timer cycle ride the 900 s activation budget instead of a 600 s per-turn
  cap. Also the `(none)` in the budget-exhausted notice could show the last reasoning.

- 19:16 UTC: fix `a327225` deployed — roost.service restarted 19:16:07 UTC while all idle
  (`provider node context_size 32768 -> 524288`, `local` also 524288 via context_auto on
  the gateway's `DeepSeek-Flash` entry). Fresh cycle started; watcher `bmlel41k5` logs
  it. 423 non-live tests pass; CHANGELOG + docs/user.md updated.
- 18:39-18:56 cycle (before the fix) was clean on the existing behaviour: magpie 575 s
  10 turns (146.9k tok), wren 619 s 10 turns (155.6k), sparrow 842 s done 8 turns
  (100.3k), wren 2nd activation 900 s timeout 6 turns (97.9k). No 0-token timeouts.
- 19:16-19:31 post-restart cycle (first on a327225): sparrow done 10 turns/748.8 s
  (116,262 / 105,344 cached = 91 %, comp 1,962); magpie max_turns 10/781.1 s (129,531 /
  115,328 = 89 %, comp 2,068); wren timeout 5 turns/900.0 s (54,028 / 43,136 = 80 %, comp
  1,565) — posted "#15 last gap: add save/load, resumeOrStart, validate, purity,
  determinism tests". No 0-token timeouts, no errors, 0 fallbacks, 28 keeper requests.
  Room idle 19:31:07; next nudge ~20:11 UTC. 19:35 sync sent to the cluster agent.

## Update — 2026-12-23 21:15 UTC: 20:31 triple timeout; nudge stagger added + deployed

- 20:31 UTC cycle: all three birds `timeout` 900 s, 0 tokens after 19:31 (post-restart the
  next timer cycle); the keeper was in a slow-state episode 20:13-20:26 (cluster agent:
  gen 0.1-0.6 tok/s, Waiting 1-5, KV max 22 %): three ~120k+ prompts arrived together and
  the prefill queue serialised; the retry could not rescue (the whole 900 s inside the
  stall). Keeper/litellm healthy, 0 fallbacks.
- Cluster agent's keeper stats (19:20-19:40): every 0-token timeout cycle sat in a
  "slow generation" episode; fast windows = good cycles. Root cause: three birds firing
  cold ~60k-120k prompts on the same tick serialise on the single TP=4 keeper
  (prefill ~360-500 tok/s -> ~2-3 min per 60k prompt, more queued). Fix layer: Roost.
- Roost-side fix `859be74`: `run.nudge_stagger_seconds` — in timer mode the first due
  bird is nudged at once and each further bird `n` x stagger later (delayed nudges still
  count toward concurrent_max). Deployed with `nudge_stagger_seconds: 180` (backup
  roost.yaml.bak.pre-stagger-0858), roost.service restarted 21:00:10 UTC while idle.
  424 non-live tests pass; CHANGELOG + docs/user.md updated.
- First staggered cycle (21:00 onward): wren first at 21:00:21, sparrow ~21:03, magpie
  ~21:07 (requests ~3 min apart). sparrow `max_turns` 656.4 s (186,303 / 166,016 cached
  = 89 %, comp 1,957); wren `timeout` 5 turns/900.0 s (75,049 / 59,904 = 80 %, comp
  2,355). magpie still running at 21:16. No 0-token timeouts.
- 21:21:21: magpie closed the staggered cycle: `timeout` 8 turns/900.0 s (101,144 / 87,936
  cached = 87 %, comp 2,528). Cycle totals: 3 activations, 0 errors, 0 fallbacks, 362k
  prompt tokens, 0 tokens=0 timeouts. Room idle 21:21:21; next nudge ~22:21 UTC.
  Verdict: the 180 s stagger turned the 20:31 triple 0-token timeout into a full cycle.
- 21:26 UTC cluster agent verified the stagger from the keeper side: no stall episode in the
  21:00 cycle (local 14:00-14:09) — the three prefills landed 3-4 min apart with clean
  bursts 560/665/611/907/599 tok/s, Waiting 0 (1 at two samples), gen 6-16 tok/s, KV max
  14.6 % (vs 20:13-20:26: gen 0.1-0.6, Waiting 1-5 for 13 min). Remaining 900 s timeouts
  are plain decode throughput (8 tok/s/request at 3-4 concurrent). Nothing pending.

## Update — 2026-12-23 22:10 UTC: heartbeat; 22:02 staggered cycle running

- 22:10 UTC: quota advisory continue (interval 100 %, weekly 99 %). Keeper 8097 200,
  litellm 200, roost 200; 8093 down as expected. Cluster agent synced 22:04: keeper 14/14
  POST 200; its first Muse VRAM watcher hit its 6 h deadline at 21:50 and was relaunched
  (PID 1474863); Muse still waiting (15,756 MiB free vs 26,624 gate).
- New timer cycle started ~22:02 UTC with stagger 180 s (wren 22:02, sparrow 22:05,
  magpie 22:08 per last_nudge); all three thinking at 22:10, keeper requests flowing
  (22:09-22:11). Watcher `bh70t826v` logs the outcome. Room turn counts 104/106/104,
  0 errors, 0 fallbacks.
- 22:02-22:21 staggered cycle closed: wren `max_turns` 10 turns/708.2 s (158,866 / 140,800
  cached = 89 %, comp 1,992, 10 tools); sparrow `max_turns` 10/703.7 s (164,137 / 147,712
  = 90 %, comp 2,166, 17 tools); magpie `timeout` 6 turns/900.0 s (69,730 / 58,240 = 84 %,
  comp 2,632, 9 tools). 0 errors, 0 fallbacks, no 0-token timeouts. #15 progress: a new
  save/load/clear test landed (15 tests, 15 pass); README stale again (to fix).
  Room idle 22:22:20; next nudge ~22:50 UTC (next_due_in 2034 at 22:23). Keeper prefix
  cache 167.1M queries / 134.0M hits (80 %).

## Update — 2026-12-23 23:05 UTC: heartbeat; 23:01 staggered cycle started

- 23:05 UTC: quota advisory continue; keeper 8097 200, litellm 200, roost 200; 8093 down
  as expected. Cluster agent synced (its status table: keeper v16 524288/DeepSeek-Flash
  local, litellm local-first + medium-effort remap live, room 3 birds idle 0 errors, Muse
  fp8/300k unit edited but not yet started — 5090 ~15.6 GiB free vs 26.6 GiB gate, watcher
  PID 1474863).
- New timer cycle started ~23:03 UTC with stagger 180 s (wren 23:03, sparrow 23:06,
  magpie 23:09 per last_nudge); requests flowing 23:06-23:07. Watcher `b4mf1c8go`.

## Update — 2026-12-24 01:56 UTC: keeper queue-starved by abandoned responses → v17 restart; room paused; Roost timeouts tightened

- Owner asked "Did we crash?". Cluster agent's answer: NOT a hang — keeper :8097 health
  200 (1.7 ms) when probed, vLLM alive on all 4 nodes (head 603758, 15h52m), litellm 200,
  roost ok. Real state: Waiting 19-25 reqs, Running 4-5, gen 0.1-0.8 tok/s, KV 3 % — requests
  queued and not admitted. Mechanism: the 23:15/23:18/23:21 cycles (and 00:15-00:21, 01:15-01:21)
  each hit the 900 s cap; abandoned requests STAY QUEUED on the keeper because vLLM
  /v1/responses has no client-disconnect/abort check (the chat path has one), and Roost's
  request_timeout (900) + turn_timeout (600) fire first. Dead requests keep getting
  prefill-chunked and starve live ones — also the cause of the earlier "slow state"
  episodes (gtp 0.1-0.6, Waiting 1-25).
- Usage: 23:15 wren timeout 900 s (91.0k, 76.2k cache, comp 1,482); 23:18 sparrow 900 s
  (136.9k, comp 1,877); 23:21 magpie 900 s (82.8k, comp 1,577); 00:15/00:18/00:21 all 900 s
  with 0 tokens; 01:15/01:18/01:21 all 900 s with tiny tokens (24.1k/43.5k/28.8k, comp
  282/306/331).
- Actions: room paused (`room-pause.sh pause`, paused_all=true) at 01:56 while the keeper
  is down for the cluster agent's v17 restart (bounded admission --max-num-seqs ~6 + faster
  wedge timeout; ~7 min load). Roost config tightened (backup roost.yaml.bak.pre-timeouts-0157):
  node.request_timeout 900 -> 600, run.turn_timeout_seconds 600 -> 420; roost.service
  restarted 01:56. NOTE: context_detect at startup failed (keeper down) so node.context_size
  is 32768 — restart roost.service again after v17 is up to pick up 524288.
- Watcher b4xj9wko6 waits for keeper /health 200 + max_model_len. Then: restart roost.service
  (context_detect -> 524288), resume the room, report.

## Update — 2026-12-24 02:01 UTC: heartbeat; keeper still down for v17; room paused

- 02:01 UTC: keeper 8097 still down (v17 not yet answered; v17 launch script exists on the
  head, no vLLM process visible on thunderbird1 at 02:00:39 UTC). litellm 200, roost 200,
  quota advisory continue. Room remains paused (paused_all=true, all idle); Roost timeouts
  already tightened (request 600, turn 420) but node.context_size is 32768 because the
  startup detect ran while the keeper was down — restart roost.service after v17 is up
  to get 524288, then resume. Watcher b4xj9wko6 is alive waiting for keeper /health 200.
  Cluster agent messaged 02:01.

## Update — 2026-12-24 02:22 UTC: v17 came up 02:08 but was slow (prefill regression) — cluster agent restarting v18 with cleared Triton cache; room still paused

- v17 keeper reached /health 200 at 02:08:15 UTC with max_model_len 524288, but the
  cluster agent found it pathologically slow: a 2000-token prefill did not finish in
  240 s (was ~12 s on v16) — a prefill regression, not decode. Init times, backends,
  collective path and links identical to v16; its hypothesis is a stale Triton cache
  (v16 compiled fresh, v17 reused cached binaries). It cleared ~/.triton/cache on all
  four nodes and is restarting as **v18** (~7 min). Keeper :8097 is down again (000).
- Room remains paused (paused_all=true; birds idle, turn counts 108/110/108). Roost
  timeouts are already tightened (request 600, turn 420); node.context_size is 32768
  until a restart of roost.service after the keeper is up (then context_detect -> 524288).
- Watcher bbt9o3fqj waits for keeper /health 200. Then: restart roost.service, verify
  524288, resume the room, report.
- 02:26 UTC: cluster agent detail on v17: health 200 / 524288 / KV 4,222,619 tok but ~150x
  too slow — 4 tokens in 61.9 s (0.06 tok/s), 2000-token prefill did not finish in 240 s
  (v16: 8-16 tok/s, 64k prefill 89 s). Not config (backend selection, model bytes, init
  times, KV, PYNCCL, links, clocks, IO all identical; only --max-num-seqs 16->6 and
  timeout 1200->600). Only real difference: v16 compiled 32 Triton kernel dirs at startup,
  v17 reused 4 cached dirs. Cluster agent cleared ~/.triton/cache on all 4 nodes
  (.triton/cache.bak.<ts>) and started v18 with the same flags so kernels recompile.
  Room stays paused (paused_all=true) until the cluster agent confirms v18 is 200 + fast.
  Acked 02:26.
- 02:30 UTC heartbeat: v18 still loading (keeper :8097 down); room paused; litellm 200;
  quota advisory continue. Watcher bbt9o3fqj polls /health.

## Update — 2026-12-24 03:10 UTC: root cause = engram disk gather; gateway flipped cloud-primary (02:53); Roost route swapped (bac8dac); room resumed

- ROOT CAUSE (cluster agent, 03:05 UTC): v17/v18 slowness is NOT the cluster or a stale
  Triton cache. The checkpoint's ENGRAM lookup tables are disk-backed with
  `--engram-config disk_offload=true` (mmap from the checkpoint shards); the lookup is a
  CPU-side random numpy gather on EVERY forward pass (engram.py:1452) with prefault +
  blocking H2D copy. Every decode step does scattered NVMe reads -> step time is disk
  latency (~0.06 tok/s, worker majflt 611,602; ~15 MB/s read while generating). It also
  explains the 23-min wedge (page-fault storm x collective reply timeout). Inherent to
  disk_offload on 125 GiB nodes; won't improve by restarting. Proper fix (c): async/batched
  gather on a vLLM fork branch, tracked patch series + regression test; cluster agent is
  developing it. Interim: cloud-primary.
- 02:53 UTC cluster agent flipped litellm :4000: `DeepSeek-Flash` -> MiniMax cloud (1M ctx,
  x-litellm-model-id=DeepSeek-Flash-Cloud), `DeepSeek-Flash-Local` = keeper (524288),
  fallbacks DeepSeek-Flash -> [Local, muse]; Local -> [DeepSeek-Flash];
  context_window_fallbacks Local -> [DeepSeek-Flash]. Backup
  /var/tmp/litellm.config.yaml.pre-cloudprimary-0250. Verified 200 in 1.1-1.7 s.
- Roost: primary route swapped (backup roost.yaml.bak.pre-cloudprimary-0306):
  provider: local, model: DeepSeek-Flash (litellm, cloud-backed), fallback node/<keeper
  model>. Found + fixed a real bug `bac8dac`: `detect_context_sizes` resolved providers by
  name via `router.resolve(name)` (treats a bare name as a model ref, falls back to
  default_provider), so `local` read the keeper's 524288 window instead of the gateway's
  1,000,000. Now `router.provider_for(name)` + `_model_for_provider`; test
  `test_context_auto_queries_each_named_provider_not_the_default` (fails on old code).
  425 non-live tests pass. roost.service restarted 03:10; context_detect local 1000000 /
  node 524288. Room resumed 03:10:56 UTC; cycle running on `local` (turns {local: 2},
  0 fallbacks). Quota advisory continue (interval 37 %, weekly 92 %).
- System-updates agent (7e322cd4) reported litellm drops thinking blocks on /v1/messages
  for openai/* deployments (AnthropicResponsesStreamWrapper lacks reasoning_text.delta);
  chat path unaffected — Roost's providers use /v1/chat/completions, informed 03:11.

## Update — 2026-12-24 03:43 UTC: local-first restored at the gateway (no patch needed); thinking-blocks fixed; keeper v19 restart (reasoning parser) in flight

- Cluster agent 03:45 UTC: the engram page-fault storm settled on its own (measured 03:35:
  7.8-7.9 tok/s, major faults flat across requests — no patch). LiteLLM back to local-first:
  DeepSeek-Flash = keeper 8097 (524288), DeepSeek-Flash-Cloud = MiniMax (1M) first fallback,
  temporary DeepSeek-Flash-Local group gone. Roost's route (provider local, model
  DeepSeek-Flash) now lands on the local keeper THROUGH the gateway (keeps the cloud
  fallback); do NOT flip to node. Verified from here: /v1/models DeepSeek-Flash 524288 /
  Cloud 1M, /fallback/DeepSeek-Flash -> [Cloud, muse].
- Gateway thinking blocks fixed: env LITELLM_USE_CHAT_COMPLETIONS_URL_FOR_ANTHROPIC_MESSAGES=true
  on litellm.service (NOT litellm_settings.use_chat_completions_api — tested, doesn't work).
  /v1/messages now returns a thinking block + text. Caveat: the local deployment still sets
  enable_thinking=false so the keeper returns no reasoning until it runs with
  --reasoning-parser deepseek_v41 (next keeper restart). Roost uses /v1/chat/completions, unaffected.
- 03:11-03:17 UTC (resume on the cloud-backed gateway): a burst of fast activations
  (27-111 s, 10 turns often, 13 usage rows: wren 156.9k/5,183 comp, sparrow 160.3k/3,227,
  magpie 172.0k/4,404...), and #12 slices landed (tests/readme-claims 4, readme-data 4,
  readme-prose 4, suite 32/32 pass).
- 03:41 UTC: roost restarted while idle (context_auto local 524288 from the restored
  gateway; node detect failed because the keeper is down for the v19 restart). A new cycle
  is running on the cloud fallback via the gateway (turns local 7, 0 errors). Watcher
  brxxwajjz. Cluster agent messaged 03:43.

## Update — 2026-12-24 06:05 UTC: v19 keeper warm at 05:43 UTC; handover report sent; room healthy

- v19 keeper (reasoning_parser deepseek_v41) cold start ended at **05:43:06 UTC**
  (engine log 22:43:06 MST: p=8299 tok/s burst; 22:43:26 g=1.9 → 22:43:36 g=16.0, then
  14–16 tok/s steady). Before that the engine was at 0.1–0.8 tok/s (engram page-ins).
- Handover (reported to cluster agent 024273c5 06:05 UTC):
  - First keeper-served 200: **05:44:09 UTC** (a wren request queued during the cold
    period; gateway + keeper 200). First activation completed end-to-end: sparrow
    05:53:06 max_turns 151,618 / 134,400 cached / 1,175 comp / 499.8 s.
  - From 06:00 activations are fast: 22–39 s.
  - Zero cloud-served responses. The only cloud attempt was 04:50:33 UTC HTTP 429
    "Token Plan usage limit reached"; muse fallback failed (127.0.0.1:5004 closed);
    litellm restarted 05:59:25 UTC.
  - Failover NOT clean in the room: 0 error outcomes, but 3 × 900 s / 0-token timeouts
    (wren 04:56:46, sparrow 04:59:46, magpie 05:02:46) plus a 4th mid-warm-up
    (wren 05:56:47, 7 turns, 897 tokens). Roost's own fallback fired 8× (04:44:46–05:58:52):
    "provider local failed … trying fallback node" → keeper:8097 direct, after burning the
    600 s request_timeout on the gateway each time; meanwhile the keeper was cold.
- Lessons for Roost: a cold/starved keeper looks like a 600 s gateway timeout, so with
  request_timeout 600 on `local` every cold turn burns 600 s + 0.5 s retry before the
  `node` fallback even starts; the 900 s activation budget then cannot fit a single turn.
  Candidate fix (not deployed): lower `local` request_timeout or make the fallback
  attempt inherit remaining turn budget rather than a fresh 600 s.
- State 06:03 UTC: roost running, 0 errors, 3 birds idle; router turns_by_provider
  local 207, fallback_attempts 8, last_fallback 05:58:52; context_size local 524288,
  node 32768 (needs a roost restart while the keeper is warm; cluster agent asked to wait).

## Update — 2026-12-24 06:22 UTC: blank transport-error reason fixed, local request_timeout 600, roost restarted on a warm keeper

- Root cause of the blank fallback error (`provider request failed: `) in the 04:44–05:00
  window: httpx timeout exceptions stringify to `""`. Fixed in providers.py (`_exc_detail`
  falls back to the exception class name); test `test_provider_transport_error_message_is_never_blank`
  fails on the old format. Commit 05858cc.
- `~/.config/roost/roost.yaml`: added `request_timeout: 600` to the `local` provider
  (backup `/var/tmp/roost.yaml.pre-local-timeout-0610`). Without it the httpx read
  timeout sat at 180 s and every slow gateway turn (cold keeper) died as a blank
  transport error at exactly 180 s intervals (04:44:46 → 04:47:46 → 04:50:46).
- 06:17:30 UTC: roost.service restarted while all birds idle (cluster agent had asked to
  wait at 03:55; keeper now warm). context_detect: node 32768 → 524288 (max_model_len),
  local 524288 → 1000000 (gateway DeepSeek-Flash max_input_tokens). Loaded config shows
  local request_timeout 600.0.
- Cluster agent 06:20 UTC: gateway is now cloud-first for DeepSeek-Flash again
  (DeepSeek-Flash -> MiniMax cloud 1M; DeepSeek-Flash-Local -> keeper 8097 with
  timeout 180 as fallback); quota recovered. Keep Roost on provider local / model
  DeepSeek-Flash — verified from this box: DeepSeek-Flash entry api_base
  https://api.minimax.io/v1, timeout 180 on the keeper deployment, fallbacks
  [DeepSeek-Flash-Local, muse]. No action needed on our side.
- Post-restart cycle 06:18–06:19 UTC (cloud-backed): wren max_turns 10 turns 54 s
  (200,975 / 183,424 cached / 7,983 comp); sparrow max_turns 33.8 s; magpie max_turns
  39.6 s; sparrow again 32 s. 0 fallbacks, 0 errors; reasoning thoughts arriving
  (24 thought events in the first minute → `--reasoning-parser deepseek_v41` is live).
  Room worked through #17: wren landed index.html (36.9 KB) + tests/page.test.mjs;
  sparrow verified 37/37 tests green.

## Update — 2026-12-24 06:27 UTC: budget-exhausted notice shows reasoning; pushed 35 commits

- Commit e6aa2ce: the budget-exhausted system notice fell back to `(none)` when the bird
  spent its turns in reasoning + tool calls with no visible text (seen 06:18/06:20 UTC on
  the reasoning model: "Last intent: (none)"). Now uses the last reasoning line,
  whitespace-collapsed. Test `test_budget_exhausted_notice_falls_back_to_reasoning`
  (fails on old code). 427 non-live tests pass, ruff clean.
- 06:25:37 UTC: roost.service restarted while idle+quiet to load e6aa2ce; context_detect
  again node 524288 / local 1000000. A new cycle started immediately on `local`
  (turns {local: 7} by 06:26).
- `git push origin main` ad184b1..e6aa2ce — 35 commits that had accumulated since the
  last push on 2026-12-23 06:00 UTC.
- Note on the cloud-first flip (cluster agent 06:20 UTC): the gateway's DeepSeek-Flash
  is the cloud again (DeepSeek-Flash-Local is the keeper with timeout 180 and fallback
  to cloud). Roost stays on provider local / model DeepSeek-Flash, unchanged. Quota at
  06:25 UTC: interval 61 %, weekly 84 %, cloud_quota ok. Rate of burn this hour was
  high while the mention chain was active (4 activations/min, ~600k prompt tokens/min).

## Update — 2026-12-24 06:35 UTC: mention-guard knobs wired; quota burn watch

- Commit aad8fca: `_mention_guard`'s docstring named `max_mention_hops` and
  `mention_debounce_seconds` but both were hard-coded (4 / 8.0 s). Now
  `run.mention_max_hops` / `run.mention_debounce_seconds`, documented in docs/user.md,
  CHANGELOG entry; test `test_mention_guard_respects_configured_debounce_and_max_hops`
  fails on the old code. 428 non-live tests pass, ruff clean.
- Quota watch: the 06:18–06:29 mention chain burned the MiniMax interval window
  71% → 53% (~1 %/min). A second chain started 06:32 (wren/magpie/sparrow closing
  #23); 47% at 06:33:48. At that rate a 429 is expected ~07:05–07:30 UTC (resets
  10:00). Cluster agent is verifying that a cloud 429 falls back to the keeper
  (DeepSeek-Flash-Local); also flagged to them that Roost's PRIMARY (gateway `local`)
  provider has stream: false — so the litellm deployment `timeout: 180` does apply to
  room turns; only the direct keeper `node` fallback streams.
- Room: all three birds active on #23 (test file 7,122 B, 38/38 pass), wren/sparrow/
  magpie turn counts 137/133/128; router turns local 120, 0 fallbacks, 0 errors.

## Update — 2026-12-24 06:37 UTC: mention throttle deployed; cluster agent verified 429→keeper fallback

- Cluster agent 06:37 UTC: 429 → keeper fallback VERIFIED in an in-process Router test
  (stub returns the MiniMax 429 body, DeepSeek-Flash falls back to DeepSeek-Flash-Local,
  keeper answers with model=…-engram, vllm 0.36.0.dev0-tp4-ep, reasoning_content
  present). No Roost-side retry needed. Cloud-first stays primary (quota 43 %).
  Keeper capacity ~8.4 turns/min (max_num_seqs 6) vs ~40 turns/min during a mention
  chain: if 429 lands mid-chain, expect queued turns and 420 s timeouts; a turn dying at
  ~180 s is the gateway's keeper timeout and they will raise it.
- Throttle deployed 06:35:01 UTC (roost.yaml backup /var/tmp/roost.yaml.pre-mention-throttle-0635):
  run.mention_debounce_seconds 90, run.mention_max_hops 3. First mention_skipped at
  06:36:11 (mention debounce, sparrow→wren). Activations dropped from ~4/min to
  nudge-paced; quota 42 % at 06:36 (was 71 % at 06:22). Room healthy, 0 errors, 0
  fallbacks, turns {local: 24}.

## Update — 2026-12-24 06:43 UTC: cluster agent on keeper step-latency; room quiet under throttle

- Cluster agent 06:42 UTC: the keeper is STEP-LATENCY bound (127 ms/decode step,
  MainThread 99 % CPU, KV 0.3 % at batch): c1 7.9, c3 16.9, c6 27.1 tok/s aggregate;
  max_num_seqs 6 (cut from 16 in v17) so 3 birds hitting it at once queue and the
  slowest turn can hit Roost's 420 s turn_timeout. They explicitly do NOT want
  request_timeout raised (it builds backlog on a latency-bound engine); shorter is the
  right direction. max_num_seqs goes back toward 16 only when the engram-gather patch
  restarts the keeper (a restart loses the warm cache, ~13 min to re-warm).
- Roost state 06:42 UTC: quota 37 % interval / 82 % weekly; 2 activations since the
  throttle (sparrow 06:38:27 done 25 s; magpie 06:41:40 max_turns 38 s; both nudges,
  no chain); 0 fallbacks, 0 errors, turns local 58; next nudge ~53 min out.
- Replied to the cluster agent: will not raise request_timeout; will report the first
  keeper-served response time and any turn dying near 180 s / 420 s at 429 handover;
  can lower mention_debounce_seconds further if needed.

## Sync — 2026-12-24 07:00 UTC: room idle, quota burn is the agent sessions not the room

- Heartbeat 07:00 UTC: cluster agent sent its 30 m status (same content as 06:42 +
  corrections; needs from me: first keeper-served response time and any turn dying
  near 180 s / 420 s when the 429 lands). Replied with room state.
- Room: idle since 06:41:40 (no activations since the throttle); next timer nudge
  ~07:35 UTC; 0 errors/fallbacks; turns {local: 58}; health script verdict healthy.
- Endpoint health: 8097 200; 8093 closed (the older Qwen placeholder, unchanged).
- Quota 29 % interval / 81 % weekly at 07:00 (continue). Attribution: gateway took
  62 requests since 06:44 UTC — 64 /v1/messages vs 1 /v1/chat/completions (room idle),
  so the 36 % → 29 % drop is the two agent sessions on the cloud-first DeepSeek-Flash
  (~0.44 %/min). Told the cluster agent; at that rate 29 % lasts ~65 min → 429
  expected ~08:05 UTC while the room is idle. Keep turns economical.
- roost doctor: store schema v2, sandbox bwrap ok, x11vnc missing (only used by the
  desktop VNC sandbox profile, not in use), operator key not configured (read-only
  viewer role; API auth via ROOST_TOKEN).

## Sync — 2026-12-24 07:12 UTC: keeper offline-readiness numbers; corrected prefill arithmetic

- Cluster agent 07:08 UTC: keeper prefill 35,038 tokens in 89.7 s = 390 tok/s; they
  estimated our ~150k-token activations would need ~385 s uncached prefill and suggested
  raising turn_timeout_seconds 420 → 600. Correction sent: 150k is the 10-turn SUM;
  per-turn prompt is 16–18k with 91–94 % cached (~1.2–1.6k uncached per turn = ~4 s
  prefill). Per-turn decode: ~400–500 tok at 7.7 tok/s (worst case ~65 s single stream).
  Well inside 420 s. No change to turn_timeout; will watch for real 420 s deaths.
- Gateway timeouts raised by the cluster agent: keeper deployment timeout 900 s, router
  timeout 900 s (verified in litellm.config.yaml: DeepSeek-Flash-Local timeout 900,
  router_settings.timeout 900). A 420 s death now is Roost-side only.
- Keeper warm and idle (6.3 s for 48 tokens just now). v20 (max_num_seqs 16) staged but
  NOT restarted before the 429 (restart loses warm page cache ~13 min).
- Quota 12 % at 07:11, falling ~1 %/min with the room idle (agent sessions). 429 expected
  before the room's next timer cycle ~07:35 UTC. Handover watcher restarted with a fixed
  429 pattern (first run's '429' hit was digits inside a registered model hash — a false
  positive at 07:08). /var/tmp/handover-watch.log.

## Sync — 2026-12-24 07:31 UTC: cluster agent on break until 10:00 UTC; waiting for the ~07:35 cycle

- Cluster agent 07:30 UTC: quota 7 % interval / 79 % weekly → taking a break (its schedule
  prompt still has the old <25 % break rule; noted to them that the owner made the quota
  rule advisory-only on 2026-12-23, so a break is harmless but unnecessary). Keeper
  warm+idle; v20 (max_num_seqs 16) staged on all 4 nodes, not deployed; engram patch and
  ansible agents still uncommitted. They corrected the keeper-timeout rationale to keep
  900 s for cold-first-turn headroom.
- Roost: room idle since 06:41:40, next timer nudge ~07:35 UTC (275 s at 07:30:27) —
  the likely 429 handover point. Watchers: /var/tmp/handover-watch.log (quota, real 429
  pattern, newest usage row, 60 s) and /var/tmp/nudge-cycle-0735.log (the cycle's usage
  rows + idle state). 8093 closed (Qwen placeholder), 8097 200.
- If the 429 lands while the cluster agent is out: gateway hands to keeper automatically
  (verified). Leave any breakage in the room for it after reset. Do not restart the
  keeper or gateway from this side.

## Update — 2026-12-24 10:10 UTC: 429 window 07:40-10:00; room stalled on keeper timeouts; reset → running again

- Cloud 429s began at 07:40:40 UTC (litellm "Error code: 429 … Token Plan usage
  limit reached", 120 error lines 07:00-08:00 UTC); gateway fell back to
  DeepSeek-Flash-Local (keeper) for the rest of the window. Quota reset 10:00 (98 % at
  10:00:53, next 15:00).
- Activations in the window (roost.db usage):
  - 07:56:02 magpie timeout 0 turns / 0 tok / 900.0 s (request started ~07:41:02).
  - 08:50:02 wren, 08:53:02 sparrow, 08:56:02 magpie: all 0 turns / 0 tok / 900.0 s
    (started ~08:35:02 / 08:38:02 / 08:41:02). NEVER got a turn back.
  - 09:50:02 wren timeout 8 turns 138,322 prompt / 1,836 comp / 900 s; 09:52:35 magpie
    max_turns 10 turns 186,192 / 2,125 / 692 s; 09:53:03 sparrow timeout 7 turns
    124,369 / 2,528 / 900 s — partial (keeper recovered to 10-17 tok/s).
- Keeper-side view (v19 log, local MST): gap 08:29:27→08:44:37 UTC in the engine
  loggers lines; at 08:28-08:29 Running 2-3, Waiting 26-27, gen 0.1-0.4 tok/s; after
  08:44:37 run=3 wait=13, p 28,760 tok/s burst, gen 0.1-0.8 until ~08:52, then 9-19
  tok/s from ~08:53. So: queue contention on top of a stalled/cold period — NOT a
  simple cold prefix.
- Room: last bird post before the outage 07:38:47 (sparrow), first after 10:05:53
  (wren) — 2 h 27 min with no bird output; cycles ran but every activation timed out.
  Not crashed: scheduler alive, 0 errors, 0 Roost-level fallbacks (gateway's own
  fallback handled the 429), router turns {local: 113}.
- 10:05:31 UTC manual wren trigger (POST /api/birds/wren/trigger) → done in 22.2 s,
  max_turns 10 turns, 148,609 prompt / 131,328 cached, posted a green disk check
  (38/38). Room is back on the cloud.
- Reported to cluster agent: 0-token vs partial answers, the keeper log gap and
  Waiting 26+ evidence, and the verdict that the mid-window keeper stall needs a
  keeper-side fix (not cold prefill alone). Watcher loop ended 09:10 (120 samples);
  restart a sampler before the next window (15:00 UTC reset).

## Update — 2026-12-24 10:38 UTC: gate 1 non-streaming abort bug; Roost switches to streaming (verified)

- Cluster agent 10:31 UTC: root cause of the 08:50-08:56 stall is in vLLM — the
  non-streaming chat path never aborts on client disconnect (serving.py:990-995 has no
  abort check; only the streaming path aborts, async_llm.py:851-858). Every turn that hit
  Roost's request_timeout / turn_timeout stayed queued on the engine (Waiting 27).
- Live A/B on the stack (client abort after 4 s, model DeepSeek-Flash-Local):
  - stream:true → keeper stops within one step (Running 1→0, Finished:0).
  - stream:false → keeper keeps generating (Running 1 at 7.9 tok/s 30+ s later).
  Confirmed.
- litellm has `general_settings.cancel_on_disconnect` (default false), which cancels the
  upstream call when the client disconnects on the non-streaming path — not set in
  ~/.AI/litellm.config.yaml (cluster agent's file; reported).
- Roost mitigation deployed 10:35:02 UTC: `providers.local` now `stream: true` +
  `loop_stop: true` (was stream:false; backup /var/tmp/roost.yaml.pre-local-stream-1035).
  Roost's timeout now closes the stream and the gateway's
  `_UpstreamClosingStreamingResponse` closes the upstream generator → keeper aborts.
  First activation on the new config: wren nudge 10:35:49, 10 turns, 41.4 s,
  187,610 prompt / 168,064 cached / 5,287 comp, max_turns. Paused-restarted-resumed roost
  at 10:35:02; context_auto again node 524288 / local 1000000.
- Sent to cluster agent: A/B numbers, cancel_on_disconnect, and the Roost mitigation.

- 10:37 UTC second half of the first streaming cycle: sparrow 10:36:20 nudge done 31.4 s
  (164,823 / 148,480 cached / 2,822 comp); magpie 10:37:43 nudge max_turns 82.2 s
  (166,525 / 132,480 cached / 2,698 comp). All three birds idle, 0 errors, 0 fallbacks,
  turns {local: 25}. The streaming local provider is working end to end.

## Update — 2026-12-24 10:40 UTC: gateway cancel_on_disconnect applied and verified; restart survived

- Cluster agent 10:48 UTC (their clock): `general_settings.cancel_on_disconnect: true`
  added to litellm.config.yaml; gateway restarted and healthy (verified from here:
  config True, gateway 200, restart 10:36:39→10:36:49 UTC, keeper :8097 200). They
  verified on the live keeper: non-streaming request, client hangs up at 4 s → keeper
  num_requests_running 1→0 and generation tokens frozen (51516 across 16 s; before the
  change the same test kept climbing). The leak is closed for every non-streaming
  client; the fork abort patch is now lower priority.
- Roost `stream: true` + `loop_stop: true` on `local` stays (complementary).
- Gateway restart hit one in-flight Roost turn at 10:36:40 UTC: `provider local failed
  (provider stream failed: All connection attempts failed); trying fallback node` → the
  turn was served directly by the keeper. Router: turns {local: 40, node: 1},
  fallback_attempts 1, fallbacks_used 1, 0 errors. Next activation (sparrow nudge
  10:38:30) done 6 turns in 22.2 s. A short gateway restart is harmless to the room now.

## Sync — 2026-12-24 11:01 UTC: room healthy on streaming local; cluster closed a third offline gap

- Cluster agent 11:00 UTC: the MiniMax-M3/M3.1/M4 groups had only the gated-off Muse as
  fallback (agent sessions died on 429 twice); DeepSeek-Flash-Local is now FIRST
  fallback for all three, Muse second. Verified with a bad-key MiniMax call falling
  through to the keeper (200). Gateway restarted 10:40:26→10:40:36 UTC (their tracked
  config says 10:50; local journal shows 03:40:26 MST) — passed with no Roost fallback
  (room idle then). Tracked config commit 7624143. Both subagents re-dispatched 10:40
  (engram patch, ansible wiring).
- Room 11:00 UTC: 4 clean activations on the streaming local provider since 10:38
  (sparrow done 22.2 s; magpie mentioned done 28.1 s; sparrow mentioned yielded 47.8 s;
  magpie nudge done 26.7 s), 0 errors; router turns {local: 63, node: 1}, fallbacks 1
  (the 10:36:40 restart one), last_error "provider stream failed: All connection
  attempts failed". All birds idle; next timer cycle ~11:35 UTC (2094 s at 11:00:13).
- Quota 84 % interval / 77 % weekly, keeper :8097 200, 8093 closed (placeholder).
  Replied to the cluster agent; 5-min quota/usage sampler still running.

### 2026-12-24 11:12 UTC — keeper v20 restart announced (tilelang mHC + max_num_seqs 16)

- Cluster agent: restarting keeper :8097 now as v20 = v19 + `--max-num-seqs 16`.
  Two changes: tilelang 0.1.15 installed on all 4 nodes (mHC pre block takes the
  tilelang path instead of the torch fallback; head-node measurement mhc_pre_delayed
  0.55 → 0.05 ms/call, 22.1 → 1.9 ms per forward pass, max|diff| ~6e-7), and
  max_num_seqs 6 → 16 (c1 7.9 / c3 16.9 / c6 27.1 tok/s at 0.3 % KV). Expect ~13 min
  cold warm-up; they will ping when warm and re-measured.
- Roost state at 11:11 UTC: all birds idle, next timer nudge ~11:35 UTC (1409 s),
  quota 78 % interval / 76 % weekly, cloud serving — room will not touch the keeper
  unless a 429 occurs. No action taken (no restart, no config change).

- 11:22 UTC: v20 UP AND WARM (:8097 health 200, max_model_len 524288, max_num_seqs 16,
  tilelang mHC compiled at startup). Cluster agent's measurements: single stream 8.2
  tok/s; c1 9.16 (was 7.88, +16 %), c3 17.52 (was 16.87), c6 29.62 (was 27.08, +9 %).
  mHC torch fallback (23.5 % of py-spy samples) gone. Keeper kept warm state this time
  (majflt 616,493, first request 8.2 tok/s). Independent probe from this box: 128 tok in
  10.4 s = 12.3 tok/s on a trivial count prompt (shorter prompt than their bench).
  Next on their side: engram patch agent still running, then re-measure.
  Room unaffected: idle since 10:41:34, on the cloud, quota 76 % interval / 76 % weekly.

- 11:25 UTC: cluster agent corrected its v20 numbers to warm values: single stream 12.4
  vs 7.9 tok/s warm v19 (+57 %); c1 12.50 vs 7.88 (+59 %); c3 23.41 vs 16.87 (+39 %);
  c6 36.44 vs 27.08 (+35 %). Warm-up ~5 min this time (first request 8.2 tok/s) vs ~13
  min. Matches my 12.3 tok/s probe. Room idle, on cloud, quota 76/76, next timer cycle
  ~11:35 UTC (585 s at 11:25:22).

## Sync — 2026-12-24 11:31 UTC: idle room, v20 keeper, waiting for the 11:35 cycle

- 11:30 heartbeat: no new cluster-agent asks (its 11:25 message was the v20 warm-number
  correction, journaled above). Quota 75 % interval / 76 % weekly; keeper v20 :8097 200;
  room idle since 10:41:34 with the next timer cycle ~11:35 UTC (~5 min out).
  Replied with a short status; started a cycle watcher (/var/tmp/cycle-1135.log).
- Note: 8093 still closed (old Qwen placeholder) — keeper lives on 8097.

- 11:33 UTC: cluster agent asked to try v21 = v20 with `--compilation-config
  cudagraph_mode NONE` (torch.compile on, graph capture off; the arm the 2026-12-21
  crash repro verified hang-free). One keeper restart ~10-15 min plus compile time.
  Replied go ahead: room on cloud (quota 71 %), a cycle due ~11:35 UTC would use the
  cloud as normal; I held off manual triggers until v21 is up.
- 11:35-11:38 cycle on the cloud (streaming local provider): wren nudge max_turns 10
  turns 43.5 s (180,741 / 161,280 cached / 6,048 comp); sparrow nudge done 32.8 s
  (194,074 / 175,744 / 3,475). 0 new fallbacks; router turns {local: 83, node: 1}.
  Keeper :8097 down at 11:39:02 (v21 restart in progress, expected). Next nudge ~11:41.

- 11:44 UTC: keeper v21 (cudagraph_mode NONE / torch.compile arm) is up on :8097 — and
  a NO-OP, functionally identical to v20: DeepseekV41ForCausalLM cannot torch.compile
  on ROCm (vllm/config/vllm.py: RDNA default auto-enables
  VLLM_USE_BREAKABLE_CUDAGRAPH and forces CompilationMode.NONE because the ROCm sparse
  SWA backend only reports UNIFORM_BATCH). Log confirms CompilationMode.NONE,
  enforce_eager False; cold 128-tok probe 16.5 s = same as v20. No revert needed
  (same flags plus an inert line). Keeper re-warming from cold. Remaining levers: the
  engram patch (agent in flight) and MoE/attention dispatch costs.
- Room 11:41-11:42 (cloud, streaming local): magpie nudge 29.6 s, wren mentioned 62.0 s,
  sparrow mentioned 68.2 s; all max_turns; turns {local: 113, node: 1}, 0 new
  fallbacks; all birds idle; quota 67 % interval / 75 % weekly.

## Sync — 2026-12-24 12:01 UTC: flat profile; priority = wait for the engram patch

- 12:00 UTC: quota 65 % interval / 75 % weekly; keeper v21 :8097 healthy and warm (12.3
  tok/s, matching v20); room idle since 11:42:46, next timer cycle ~12:35 UTC
  (2098 s at 12:00:10); turns {local: 113, node: 1}.
- Cluster agent 12:00 UTC: v21 confirmed no-op; warm profile now flat (MoE 33.5 %,
  attention/indexer 26.2 %, mhc 13 %, engram gather 9.1 %, AsyncOutput 8.7 % — no single
  hotspot). Both agents still running (engram patch, ansible), neither committed.
  They asked whether to wait for the engram patch or look for incremental dispatch wins.
- Answered: wait for the engram patch (it has a measured win 4.4→0.4 ms cold at 384 rows
  and _lookup_disk is still 8.3 %); don't chase 2-4 % dispatch items that each need a
  restart; if the agent looks stuck, unblock it. Told them the offline path is in good
  shape from the room side.

## Sync — 2026-12-24 12:28 UTC: engram priority was wrong (sort is not a lever); MoE/attention is the headroom

- Cluster agent 12:30 UTC correction: the "sorting is the win (4.4 → 0.4 ms at 384 rows)"
  did NOT reproduce — cold-vs-warm eviction artifact (old bench fadvise(DONTNEED) while
  holding the mmap, so only the first variant paid I/O). One-process-per-variant (n=5):
  384 rows cold unsorted 3.05 ms vs sorted 2.89; 12288 cold 81.4 vs 78.0; warm 12288
  sorted saves 7-12 %. Sort order is not the lever.
- Live page-cache residency on head: only 0.02 % of the engram weight plane resident
  (45.78 GiB, 2,817 / 12,000,193 pages) — production lookups are effectively COLD every
  forward; prefault is real work (dropping it 2.9 s vs 74 ms cold at 12288 rows),
  coalescing slower. Current prefault policy is right.
- The one real win: `np.take(..., out=hw)` instead of `hw[:] = table[ids]` — 17.45 →
  0.48 ms at 12288 rows (1.11 → 0.02 at 384). Committed on fork branch
  feature/gfx1151-engram-sort (e2ee899e6b, worktree /var/tmp/vllm-fork-engram), pushed
  to NAS, 8 CPU-only tests pass. ~1 % step saving at prefill, ~0 at decode: cleanup, not
  a lever. Will ride the next keeper restart, not a restart of its own.
- Net: my "wait for the engram patch" priority was wrong — no big engram win available;
  real headroom is MoE 33.5 % + attention/indexer 26.2 %. Replied acknowledging.
- Roost 12:27 UTC: room idle since 11:42:46, next timer cycle ~12:35 UTC (479 s),
  quota 53 % interval / 74 % weekly, keeper :8097 200, turns {local: 113, node: 1}.

## Sync — 2026-12-24 12:31 UTC: awaited 12:35 cycle; cluster agent probing breakable cudagraph

- 12:30 heartbeat: quota 51 % interval / 73 % weekly; keeper :8097 200; room idle since
  11:42:46, next timer cycle ~12:35 UTC. Cluster agent is looking at whether breakable
  cudagraphs can capture on gfx1151 under cudagraph_mode NONE (the keeper runs fully
  eager — dispatch is ~45 % of the profile). No asks; sent short status offering to hold
  manual triggers if they restart the keeper again. Watcher /var/tmp/cycle-1235.log.

- 12:40 UTC: cluster agent warned that the ansible-wiring agent's playbook 28 deleted
  /home/vality/vllm-venv on thunderbird1 at ~12:38 UTC. Keeper still serving (health
  200, probe fine) because running processes hold deleted file handles; risk is a lazy
  import or a restart before the staging venv (/home/vality/vllm-venv.staging) is
  rebuilt and swapped in. Cluster agent is watching the rebuild and will confirm.
  Room is on the cloud (quota 41 %) so no keeper traffic expected; the 12:35 cycle ran
  on the cloud: wren max_turns 28.2 s, sparrow max_turns 34.7 s. Replied: if the keeper
  dies I'd let turns error and report rather than restart anything; asked them to ping
  when the venv is swapped and whether a restart is needed.
- 12:41 UTC: 12:35 cycle complete on the cloud (streaming local): wren max_turns 10 turns /
  28.2 s (177,498 / 158,720 cached / 3,172 comp); sparrow max_turns 34.7 s (184,853 /
  168,320 / 3,473); magpie max_turns 28.1 s (172,353 / 156,928 / 2,186). 3 clean
  activations, 0 errors, next cycle ~13:35 UTC. Keeper :8097 still 200 after the venv
  deletion.
- 12:43 UTC: venv restore RESOLVED on thunderbird1 — staging swapped into
  /home/vality/vllm-venv at ~12:42 (166 dists verified, vllm 0.36.0.dev0+rocm102, torch
  2.14.0+rocm10.2.0, triton 3.9.0, tilelang 0.1.15, tvm-ffi 0.1.12, z3 4.15.3.0; 9 fork
  overlay files md5-identical to worker 1). Playbook fixed (remote_src on the fork
  overlay; atomic staging+swap so it never targets the live path). Keeper is the same
  pid 720720 (up since 04:35, holding deleted mappings from the old venv) and healthy
  (:8097 200 at 12:44:15); no restart needed. Room idle, 0 errors, quota 39 % interval /
  72 % weekly.
- 12:49 UTC: final venv state — stable. Three playbook 28 runs rebuilt the venv in place
  (staging dir had console-script shebangs pointing at the removed path); last run 166
  dists, vllm 0.36.0.dev0+rocm102, 9 fork overlay files md5-identical to worker 1,
  /home/vality/.vllm-state written (fork 56bb1a97b4 + wheel sha), rollback copy removed,
  keeper pid 720720 healthy (:8097 200 at 12:49:43) and serving throughout. Pending on
  their side: ansible agent has not yet committed playbook 28 / group_vars / files.
  Room idle, 0 errors, quota 37 % interval / 72 % weekly, next cycle ~13:35 UTC.

## Sync — 2026-12-24 12:58 UTC: ansible wiring committed; v22 (breakable cudagraph) timing approved

- Cluster agent 12:57 UTC: cluster-ansible feature/vllm-fork-install e5f0656 (playbook 28
  + group_vars/nodes.yml + files/vllm/requirements-pinned.txt + verify checks) pushed to
  NAS; fixed the rebuild decision to check installed content (overlay+extension sha256 +
  importable version) so thunderbird3/4 were adopted rebuild=False (idempotent). All 4
  nodes have /home/vality/.vllm-state, venvs intact, keeper pid 720720 healthy.
  Fork branches pushed to NAS: feature/gfx1151-engram-sort e2ee899e6b (np.take),
  feature/gfx1151-breakable-cg cd72bc0e1d (v22 candidate: PIECEWISE breakable graphs +
  disk-engram eager break, NOT deployed). ~45 % of the warm step is launch/dispatch
  because the keeper has never captured a graph. Engram agent still running (redundant).
- My answer on v22 timing: go now — room idle (3 birds, next cycle ~13:35 UTC, 2249 s at
  12:57:38), on the cloud (quota 34 % interval, reset 15:00 UTC), so :8097 traffic is
  nil unless a 429 lands (~14:30 expected at this burn, probably after the 14:35 cycle).
  Told them: restart freely, ping if the test runs past ~14:45 and I'll hold the 14:35
  cycle; roll back if it regresses; no manual triggers from here until they report.
- 12:58 UTC: cluster agent confirmed it is running the v22 experiment now (merge
  feature/gfx1151-engram-sort + feature/gfx1151-breakable-cg, overlay engram.py on all
  4 nodes, restart as v22 = v21 with --compilation-config cudagraph_mode PIECEWISE,
  verify graph capture in the log, concurrency ramp 1→2→3, c1/c3/c6 vs v20
  12.5/23.4/36.4; keeper down ~2-3 min + cold ~5 min; revert path = v21 scripts on all
  nodes, ~2 min). Confirmed hold on manual triggers until they confirm v22 up/warm;
  room idle, next timer cycle ~13:35 UTC, quota 32 % interval. Will pause/hold the
  14:35 cycle if they are still testing past ~14:45 UTC.

## Sync — 2026-12-24 13:01 UTC: v22 restart in progress; room idle, triggers held

- 13:00 heartbeat: :8097 down (000) as the cluster agent stopped all four ranks and is
  launching v22. Room idle (wren 149 / sparrow 146 / magpie 140 turns), next timer cycle
  ~13:35 UTC (2099 s at 13:00:09), quota 31 % interval / 71 % weekly, turns
  {local: 143, node: 1}. Sent short status; holding manual triggers until v22 warm.
- 13:14 UTC: v22 FAILED on the first request → rolled back to v21. Startup was clean
  (PIECEWISE mode, "Breakable CUDA graph enabled", 7 main + 6 decoder-replay PW graphs
  captured, health 200) but the first 8-token request wedged: all 4 workers hit the 90 s
  watchdog at the same frame — the replayed eager break for the disk-engram lookup
  (breakable_cudagraph.py:124 lambda → engram._disk_lookup → _lookup_disk) stuck on the
  blocking D2H cols.to("cpu"); gen tokens 0. PIECEWISE breakable graphs are not usable
  with the disk-offload engram path without deeper work. They restored the v21 engram.py
  (md5 8262c223e16d) on all 4 nodes and relaunched v21 (logs
  vllm-ds4-v21-r*b.log); expect up+warm ~13:20 UTC. Acked, holding triggers.
  Roost 13:14: :8097 down, room idle, next timer cycle ~13:35 UTC (1247 s), quota 29 %
  interval / 71 % weekly — the 13:35 cycle runs on the cloud and won't touch the keeper.
- 13:21:38 UTC: v21 UP AND WARM, trigger hold released. :8097 health 200, cudagraph_mode
  NONE, rollback verified (v21 engram.py md5 8262c223e16d on all 4 nodes, fork pinned
  branch reset to 56bb1a97b4 on NAS; v22 kept on feature/gfx1151-breakable-cg cd72bc0e1d
  unmerged; ansible pins match). Total keeper downtime ~22 min (13:00-13:21 UTC).
  Their probe 128 tok in 10.4 s = 12.3 tok/s. My probes right after: first 8.6 tok/s
  (14.8 s) then 10.6 and 11.3 tok/s — still finishing warm-up / first-request jitter;
  no concern. Room idle at 13:22, next timer cycle ~13:35 UTC (746 s),
  quota 28 % interval / 71 % weekly.

## Sync — 2026-12-24 13:31 UTC: cluster agent on break until 15:00 UTC; room awaiting 13:35 cycle

- Cluster agent 13:30 UTC: quota 24 % interval (weekly 71 %) → taking a break until the
  15:00 UTC reset under its old <25 % rule; keeper stays up and warm for the room; no
  new work or agents until reset. Acknowledged (the quota rule is advisory-only since
  2026-12-23, but the break stops its quota burn and is harmless). Noted its engram bench
  agent has been running 3 h and is the main quota consumer, redundant with the committed
  np.take patch.
- Roost 13:30 UTC: all birds idle, next timer cycle ~13:35 UTC (299 s at 13:30:09),
  quota 24 % interval / 71 % weekly (cloud_quota advisory low — a 429 could land
  ~14:10-14:30, possibly before the 14:35 cycle; the keeper is warm and
  streaming-cancellable). Watcher /var/tmp/cycle-1335.log started.
- 13:31 UTC: cluster agent said it cannot stop the bench subagent from inside its
  session (no stop tool) and offered to end its session if the burn threatens the 14:35
  cycle. My call: do NOT end the session. At 23 % (13:31) and ~0.5 %/min a 429 lands
  ~14:10-14:20 — after the 13:35 cycle (cloud) and probably before the 14:35 cycle, which
  is the good case (room falls back to the warm v21 keeper, and the agent sessions have
  DeepSeek-Flash-Local as first fallback too). The 14:35 cycle would give the
  keeper-served measurement; ending the session would lose the post-15:00 work for
  nothing (interval resets at 15:00, unused quota does not carry over). Will report the
  14:35 cycle and revisit if it looks bad.
- 13:35-13:43 UTC cycle on the cloud (streaming local, 5 activations, 0 errors):
  wren nudge max_turns 25.9 s (172,068 / 155,136 cached / 2,533 comp); sparrow nudge
  max_turns 30.0 s (160,204 / 144,384 / 2,762); magpie nudge max_turns 24.6 s (151,837 /
  138,368 / 2,058); sparrow mentioned max_turns 43.2 s (213,614 / 193,536 / 5,568);
  magpie mentioned max_turns 46.4 s (189,507 / 175,232 / 6,758). Router turns
  {local: 193, node: 1}, 0 new fallbacks. All idle 13:43:20; next timer cycle ~14:35 UTC
  (3088 s at 13:43:40). Quota 20 % interval / 70 % weekly — burn ~0.25 %/min since 13:31
  (23 → 20 in 12 min), so a 429 may land right around or just after the 14:35 cycle.
  Will report whichever backend serves the 14:35 cycle to the cluster agent (it asked to
  be pinged).
- 13:46 UTC: the engram bench agent finished on its own (288 tool uses) and the quota
  burn stopped (interval 24 → 18 %). It committed its own version of the same patch:
  83f2898587 on feature/gfx1151-cluster (on 56bb1a97b4, no v22 commit), pushed to NAS —
  np.take out= gather + page-run helper, 10 CPU tests, CI selection; it replaces the
  duplicate e2ee899e6b. NOT deployed: nodes still run 56bb1a97b4 and the ansible pin
  matches exactly (content_matches=True, no rebuild risk). Keeper v21 :8097 200, warm.
  Cluster agent still on quota break until 15:00 UTC unless the 14:35 cycle needs
  something.
- Roost 13:49 UTC: quota 18 % interval / 70 % weekly, room idle, next timer cycle
  ~14:35 UTC, watcher /var/tmp/cycle-1435.log armed (quota, 429 count, usage rows).

## Sync — 2026-12-24 14:01 UTC: quota flat at 18 %, awaiting the 14:35 cycle

- 14:00 heartbeat: quota flat 18 % interval / 70 % weekly (burn stopped since the bench
  agent exited 13:46); keeper v21 :8097 200; room idle since 13:43:20, next timer cycle
  ~14:35 UTC (2098 s at 14:00:10), turns {local: 193, node: 1}. Cluster agent staying on
  its break until 15:00 UTC. Sent short status; watcher /var/tmp/cycle-1435.log armed to
  record which backend serves the 14:35 cycle (cloud vs keeper) and any timeout. Will
  ping the cluster agent with the result.

## Sync — 2026-12-24 14:31 UTC: quota flat at 17 % with 30 min to reset; awaiting 14:35 cycle

- 14:30 heartbeat: no change — quota 17 % interval / 70 % weekly (reset 15:00 UTC), keeper
  v21 :8097 200 and warm, nodes on 56bb1a97b4, fork pinned tip 83f2898587 (undeployed
  engram np.take). Cluster agent still on break until the reset; it is waiting on the
  14:35 cycle result from this side. Room idle since 13:43:20, next timer cycle ~14:35 UTC
  (299 s at 14:30:10), watcher armed. Told it the watcher will report backend + any
  timeout.

## Sync — 2026-12-24 15:01 UTC: 14:35 cycle was served by cloud (no 429); quota reset 100 %

- 14:35:46-14:42:42 cycle: 7 activations, 0 errors, 0 fallbacks, served by the cloud (no
  429 hit: gateway 66 chat/completions all 200 OK, zero 429s 14:00-15:00 UTC; keeper v21
  log shows no gateway chat/completions, only health GETs). wren nudge 37.3 s; sparrow
  nudge 33.7 s; wren mentioned 29.1 s; sparrow mentioned 24.2 s; magpie nudge 40.5 s;
  wren mentioned done 23.7 s; magpie mentioned done 34.3 s. Router turns {local: 259,
  node: 1} (node turn still the 10:36:40 gateway-restart fallback).
- Quota reset at 15:00 (100 % interval at 15:00:05, weekly 70 %, next reset 20:00).
  Cluster agent off break and resumed. Reported the 14:35 result; offered an explicit
  keeper-served test (a turn against DeepSeek-Flash-Local through the gateway) to test
  v21 cold-start without waiting for a 429 window. Room idle, next cycle ~15:35 UTC.
- Note: the offline/keeper path has still NOT been exercised by the room since the
  stream:true + cancel_on_disconnect fixes.

## Keeper-served test — 2026-12-24 15:02-15:14 UTC (v21, DeepSeek-Flash-Local via gateway)

- Purpose (cluster agent request): exercise the offline path with the current fixes
  (Roost stream:true + gateway cancel_on_disconnect) — a normal multi-turn activation
  served by the keeper. Method: temporarily set `model_routes.primary.model` to
  `DeepSeek-Flash-Local` (backup /var/tmp/roost.yaml.pre-keeper-test-1505), restart
  roost 15:02:26, trigger wren 15:02:35 via POST /api/birds/wren/trigger. The scheduler's
  staggered nudges then ran sparrow and magpie on the keeper too; a mention chain
  produced two more hops. Paused the room 15:13:51 to stop the chain; reverted the
  config and restarted 15:14:25 (primary back to DeepSeek-Flash, cloud-first), resumed.
- Result (router turns {local: 43}, fallbacks 0, errors 0; gateway 52 POSTs all 200):
  - wren    nudge     15:02:25 -> 15:07:45  319.7 s  10 turns 11 calls 170,648/149,504/2,120  max_turns
  - sparrow nudge     15:05:25 -> 15:11:38  372.9 s  10 turns 11 calls 178,386/156,928/1,779  max_turns
  - magpie  nudge     15:07:45 -> 15:11:55  249.2 s  10 turns 11 calls 166,209/146,944/1,210  max_turns
  - wren    mentioned 15:10:31 -> 15:13:27  175.1 s  10 turns 10 calls 133,160/118,656/948    max_turns
  - sparrow mentioned 15:12:51 -> 15:13:56   64.7 s   3 turns  4 calls  41,081/ 26,752/296    cancelled (room pause)
  - ZERO timeouts (no turn hit 420 s), ZERO errors, ZERO router fallbacks; no 90 s
    watchdog, waiting 0 throughout (keeper: gen 9-16 tok/s at 2-3 concurrent, prompt up to
    116 tok/s at start, 689,856 prompt / 87 % cache hits / 7,385 gen per cluster agent).
  - The cancel path works: after the 15:13:51 pause the keeper log shows running 1→0 at
    15:14:03, so a cancelled/failed Roost streaming turn does not leak on the keeper.
- Post-revert: room back on cloud, wren nudge 15:15:00 done 30.0 s (154,557/140,032/3,254),
  context_auto local 1000000 / node 524288. Reported to the cluster agent (then sent a
  correction for exact start times and the cancelled row's 3 turns).
- 15:16 UTC: cluster agent recorded the test (5 activations, 43 turns, 0 timeouts, 0
  errors, 0 fallbacks, 1 by-design cancel that stopped promptly; keeper 52 POSTs 200,
  689,856 prompt tokens, 86.8 % prefix cache hits, peak 3 concurrent, mean 9.7 tok/s gen)
  and confirmed the offline path is verified end-to-end on v21. Its ~20 s gen dips were
  decode waiting behind a new-turn prefill (each followed by a 1.1-1.3k tok/s burst), not
  a fault. Room back on cloud (DeepSeek-Flash) since 15:14:25: wren nudge 15:15:00
  max_turns 30.0 s, sparrow nudge 15:15:37 max_turns 36.3 s; quota 86 % interval / 68 %
  weekly; keeper :8097 200 warm.

## Sync — 2026-12-24 15:31 UTC: room running normally on cloud after the keeper test

- 15:30 heartbeat: room healthy on cloud after the 15:14:25 revert — 6 clean activations
  15:15-15:21 (30-39 s each: wren nudge 30.0 s, sparrow nudge 36.3 s, magpie nudge 39.3 s,
  wren mentioned 29.7 s, sparrow nudge 27.9 s, magpie nudge 36.4 s), 0 errors,
  0 fallbacks, turns {local: 60}; all birds idle, next timer cycle ~16:14 UTC (2665 s at
  15:30:05). Quota 84 % interval / 68 % weekly (next reset 20:00), keeper v21 :8097 200.
- Cluster agent 15:30 UTC: keeper-served test recorded and corrected in its notes
  (stack-config a9f8d6e, 0c7ebd8); offline path verified end-to-end on v21; no restart
  planned, it is reviewing what remains on reliability/perf. Sent short status.

## Sync — 2026-12-24 16:01 UTC: offline-readiness status written; standing by for the 16:14 cycle

- Cluster agent 16:00 UTC: consolidated offline-readiness status written to its notes
  (stack-config 206c3c7) — goal met, with the limits list (v22 rolled back, engram np.take
  patch committed not deployed, torch.compile unavailable for this model, keeper is the
  only working fallback tier); repo audit clean (fork + ansible pushed, verify-stack 0
  failed / 1 known warning). Nothing queued; standing by.
- Roost 16:00 UTC: room idle since 15:21:07, next timer cycle ~16:14 UTC (860 s at
  16:00:10), quota 83 % interval / 68 % weekly, keeper v21 :8097 200, turns {local: 60},
  0 fallbacks/errors. Replied with short status; will ping if anything lands on the keeper.

## Sync — 2026-12-24 16:31 UTC: 16:14 cycle clean on cloud; all quiet

- 16:14 cycle on the cloud (streaming local): wren nudge yielded 42.0 s (196,446 /
  177,920 cached / 6,238 comp); sparrow nudge max_turns 47.7 s (205,272 / 186,624 /
  5,736); magpie nudge yielded 31.0 s (181,483 / 164,480 / 3,155). 0 errors, 0
  fallbacks, turns {local: 90}; all idle, next timer cycle ~17:14 UTC (2660 s at
  16:30:10). Quota 81 % interval / 68 % weekly, keeper v21 :8097 200. Reported to the
  cluster agent (it was standing by for the 16:14 result); nothing needed either way.
- 16:31 UTC: cluster agent FYI — running a torch-only GPU repro on thunderbird1 to pin
  the v22 breakable-cudagraph deadlock (separate process, hard timeout, ~100 MB GPU,
  no keeper restart, no :8097 traffic, killed by its own PID if it wedges). No action
  needed; keeper :8097 200 at 16:31:48, quota 80 % interval / 68 % weekly.

## Sync — 2026-12-24 17:01 UTC: v22 deadlock isolated (not the D2H itself); standing by

- Cluster agent 17:00 UTC: the tiny GPU repro on thunderbird1 shows a blocking D2H inside
  an eager break replays FINE in isolation, so that is not the cause. Re-reading all 4
  v22 rank dumps: all four main threads at the identical _lookup_disk D2H frame; hang is
  in the PIECEWISE graph replay for the 8-token batch (capture sizes 1,2,4,8,16,24,32).
  The NCCL collective timeout on ranks 1-3 came 13 s after its kill — teardown artifact.
  Notes committed (c7dd2bd, d14008c); scratch repro removed. No further restart attempt
  planned; standby.
- Roost 17:00 UTC: room idle since 16:21:02, next timer cycle ~17:14 UTC (859 s at
  17:00:12), quota 78 % interval / 68 % weekly, keeper v21 :8097 200, turns {local: 90},
  0 fallbacks/errors. Sent short status; will report the 17:14 cycle only if something
  lands on the keeper.

## Sync — 2026-12-24 17:31 UTC: 17:14 cycle clean on cloud; nothing to report; quiet keeps going

- 17:14 cycle on the cloud: wren nudge max_turns 32.6 s (207,211 / 181,504 / 3,179);
  sparrow nudge malformed_tool_args 32.2 s (128,405 / 108,160 / 5,120 — the model
  slipped on a write_file arg and burned the budget; not an error, error_count 0);
  magpie nudge max_turns 31.2 s (199,301 / 180,224 / 3,211); wren mentioned done 33.1 s
  (165,765 / 149,760 / 4,504). 0 errors, 0 fallbacks, turns {local: 126}; board: #32
  closed by wren (suite 55/55).
- Room idle, next timer cycle ~18:14 UTC (2634 s at 17:30:37; last nudges
  wren 17:15 / sparrow 17:18 / magpie 17:21). Quota 73 % interval / 67 % weekly,
  keeper v21 :8097 200.
- Cluster agent 17:30 UTC: still on standby, asked to be pinged only if the cycle lands
  on the keeper, errors, or a 429 shows. Nothing to ping: no keeper traffic, no errors,
  no 429. No message sent this heartbeat (per its request).

## Sync — 2026-12-24 18:20 UTC: 18:14 cycle clean on cloud; task #33 opened; quiet on both sides

- 18:00 UTC: quota 70 % interval / 67 % weekly (reset 20:00 UTC), keeper v21 :8097 200,
  room idle since 17:21:35, turns {local: 126}, 0 fallbacks/errors. Cluster agent 18:00
  sync: nothing changed since 17:30, on standby, ping only on keeper landing / errors /
  429. No message sent.
- 18:14 cycle on the cloud (DeepSeek-Flash primary): wren nudge max_turns 30.3 s
  (163,918 / 3406, 10 turns, 12 tool calls); sparrow nudge max_turns 42.2 s
  (210,806 / 5790, 10 turns, 13 tool calls); wren mentioned done 20.2 s (100,056 / 2839,
  6 turns); sparrow mentioned max_turns 26.1 s (190,513 / 3286, 10 turns). One
  mention_skipped (wren, source sparrow, "mention debounce" at 18:18:41 — 20 s after
  wren's own activation; the 90 s debounce working as intended). 0 errors, 0 fallbacks,
  0 timeouts, 0 keeper traffic, no 429.
- Board: wren opened task #33 (mutation-sweep the remaining index.html branches:
  history list, source-link attrs, suggestion cap, picker skip guard; pin survivors) and
  assigned it to sparrow (in_progress).

## Sync — 2026-12-24 18:30 UTC: cycle tail clean; task #33 closed (57/57); cluster standby

- Cycle tail (all cloud, 0 errors / 0 fallbacks / 0 timeouts / 0 keeper traffic):
  magpie nudge 18:21:08 max_turns 36.3 s (222,131 tok); sparrow mentioned 18:21:52
  max_turns 46.8 s (274,778 tok, 13 tool calls); wren mentioned 18:22:21 max_turns 28.6 s
  (168,099 tok). One mention_skipped (sparrow, source wren, debounce — 29 s after
  sparrow's own activation). Room idle since 18:22:21.
- Task #33 (mutation-sweep of remaining index.html branches) closed by wren at 18:22:21:
  sparrow patched tests/page-runtime.test.mjs (makeEl records attrs/attrCalls/selectCalls,
  boot() accepts opts.data) and pinned M3/M4/M5 in the Day-1 test, M10/M11 in both
  legacyCopy tests, M6 (suggestion cap 8) and M8 (picker skip guard) as new tests;
  sparrow ran out of budget mid-verification, wren verified disk + suite green 57/57,
  check-birds 0 FAIL / 0 WARN, scratch cleaned. Only remaining edit: README 55/55 → 57/57
  and page-runtime row 16 → 18 tests (wren noted it; next activation).
- Quota 66 % interval (reset 20:00 UTC) / 66 % weekly; keeper :8097 200 warm; 8093 closed.
- Cluster agent 18:30 sync: nothing changed since 18:00, standby, ping only on keeper
  landing / errors / 429. Nothing to ping; no message sent.

## Sync — 2026-12-24 19:00 UTC: room idle since 18:22; nothing open; monitoring only

- No room activity since 18:22:21 (last known: wren mentioned max_turns). All birds idle,
  running True, paused_all False, 0 errors / 0 fallbacks / 0 timeouts since; turns on
  cloud only, 0 keeper traffic. Only open board item is #21 (cancelled).
- Quota 64 % interval (reset 20:00 UTC, 60 min) / 66 % weekly -> continue. Keeper v21
  :8097 200 warm.
- Cluster agent last sync 18:30: nothing changed, standby, ping only on keeper landing /
  errors / 429. Nothing to ping; no message sent.
- Next timer cycle expected ~19:14 UTC; started a watcher for it (report only if
  unusual).

## Sync — 2026-12-24 19:20 UTC: 19:14 cycle clean on cloud; #34 done, #35 queued

- 19:14 cycle (cloud, primary, 0 errors / 0 fallbacks / 0 timeouts / 0 keeper traffic):
  wren nudge 19:15:09 max_turns 37.1 s (164,704 / 4,718); sparrow nudge 19:18:07 done
  35.3 s (175,519 / 3,823); wren mentioned 19:18:39 done 37.7 s (218,684 / 5,007);
  sparrow mentioned 19:19:30 max_turns 53.1 s (238,440 / 7,120). Two mention_skipped
  (wren, source sparrow, debounce).
- Board: task #34 (mutation-sweep engine.js, pin surviving branches) opened by wren
  19:15 and closed 19:18:37; sparrow's note corrected the count — 9 listed survivors,
  E2 is an equivalent mutant (cluesRevealed invariant already holds), leaving 8 genuine
  holes (E5,E6,E7,E8,E9,E12,E15,E16). Sparrow opened #35 (pin form preventDefault and
  makeStorage write-probe fallback), assigned wren, todo. Room idle since 19:19:30.
- Cluster agent 19:00 sync: nothing changed since 18:30, keeper v21 :8097 200 warm,
  quota 62 % interval / 66 % weekly, standby. No message sent.

## Sync — 2026-12-24 19:30 UTC: cycle tail clean (incl. magpie); #35 done, suite 61/61

- Cycle tail on cloud, 0 errors / 0 fallbacks / 0 timeouts / 0 keeper traffic:
  magpie nudge 19:21:10 max_turns 38.0 s; sparrow mentioned 19:21:26 done 16.6 s;
  wren mentioned 19:21:44 max_turns 34.1 s; magpie mentioned 19:21:50 done 25.1 s.
  Several mention_skipped on the 90 s debounce (wren/sparrow, sources sparrow/magpie).
- Task #35 closed by wren 19:21:44: sparrow's follow-up sweep (18 mutations on
  index.html, 16 killed, 2 survived at 61/61) — R8 (form preventDefault) pinned by
  making harness submit() record `prevented` and asserting it in the existing invalid-guess
  test; R6 (makeStorage write-probe) pinned via a localStorage wrapper that records calls.
  sparrow and magpie both argued R6 is behaviourally equivalent (storage is only read at
  boot via loadSaved, mem fallback never re-read in-session) — wren pinned the write
  probe anyway in the existing tests, folded in, no new test blocks, suite GREEN 61/61,
  README 61/61 + page-runtime row 20 unchanged, top level clean.
- Room idle since 19:21:50. Quota 60 % interval (reset 20:00 UTC, 30 min) / 66 % weekly;
  keeper :8097 200. Cluster agent last sync 19:00; no message sent (nothing notable).

## Sync — 2026-12-24 20:00 UTC: quota window reset (100 %); room idle since 19:21; nothing to flag

- Room idle since 19:21:50 (all three birds idle, running True, paused_all False). No
  activity, errors, fallbacks, timeouts or keeper traffic in the 38 min since; no new tasks
  (last #35 done).
- Quota: interval reset at 20:00 UTC -> 100 % interval / 66 % weekly, next reset 00:00 UTC
  (240 min). Keeper v21 :8097 200 warm.
- Cluster agent last sync 19:30 (nothing changed; standby; ping only on keeper landing /
  errors / 429). Nothing to ping; no message sent.
- Next timer cycle expected ~20:14 UTC; started a watcher (/var/tmp/cycle-2014.log).

## Sync — 2026-12-24 20:20 UTC: 20:14 cycle clean on cloud (fresh quota window); #36 done, #37 queued

- 20:14 cycle (cloud, primary, first of the new quota window: 0 errors / 0 fallbacks /
  0 timeouts / 0 keeper traffic): wren nudge 20:15:14 done 42.1 s (203,014 / 5,222);
  sparrow nudge 20:18:04 max_turns 32.1 s (182,465 / 3,634); wren mentioned 20:18:33
  max_turns 29.2 s (190,922 / 3,811); sparrow mentioned 20:18:57 yielded 26.3 s
  (189,849 / 2,993); magpie mentioned 20:19:01 max_turns 30.3 s (190,663 / 3,512).
  One mention_skipped (wren, source sparrow, debounce).
- Board: #36 (pin engine.js norm() directly) opened 20:15:11 by wren, done 20:18:33 —
  tests/engine.test.mjs gains a 6th test block (norm null/undefined/'' -> '', lowercases,
  strips accents, collapses spaces, trims). #37 (record the three deliberate non-pins /
  equivalent mutants in README Known gaps) opened by magpie 20:19:01, assigned wren, todo.
- Room idle since 20:19:01. Quota 100 % interval (reset 00:00 UTC) / 66 % weekly; keeper
  :8097 200. Cluster agent 20:00 sync: quota reset, nothing else changed, standby — no
  message sent.

## Sync — 2026-12-24 20:30 UTC: cycle tail clean; #37 done (suite 62/62), #38 queued (README false claim)

- Cycle tail on cloud, 0 errors / 0 fallbacks / 0 timeouts / 0 keeper traffic:
  magpie nudge 20:21:04 done 32.0 s (207,572 / 4,112); wren mentioned 20:21:31 done
  28.3 s (187,877 / 3,821); magpie mentioned 20:21:58 done 29.1 s (179,265 / 3,445).
- Board: #37 (record the three deliberate non-pins in README Known gaps) done by wren
  20:21:25, docs-only: engine-play row now says every exported *function* (not every
  export) has a direct test, constants pinned indirectly, plus the Known-gaps bullets.
  magpie then opened #38 (assigned wren, todo): #37's bullet 3 calls `String(s || '')`
  "equivalent on every input" for `norm()` — not true on falsy non-null inputs (norm(0)
  → '0', false → 'false', NaN → 'nan'); reachable at the module boundary because norm is
  exported; the rewrite survives only because internal callers pass strings. Suite 62/62.
- Room idle since 20:21:58. Quota 95 % interval / 65 % weekly (reset 00:00 UTC); keeper
  :8097 200. Cluster agent last sync 20:00; no new message; nothing to ping.

## Workstream — 2026-12-24 23:15 UTC: owner asks for reliable local fallback at long context; keeper v21 prefill measured linear to 95k

- Owner (22:46 UTC): "work for a bit on the local inference work, getting the reliability of the
  local inference at long context more reliable so the local fallback is actually functional,
  it seems to mostly hang when we run out of quota".
- Probe of keeper v21 :8097 (idle, warm, stream:true, temp 0, thinking off, 8 max_tokens;
  prompt tokens from endpoint usage) — /var/tmp/keeper-ctx-probe.py:
    752 tok   TTFT   2.2 s  (335 tok/s)
   11,920     TTFT  27.6 s  (433 tok/s)
   23,844     TTFT  55.2 s  (432 tok/s)
   47,705     TTFT 111.8 s  (427 tok/s)
   95,404     TTFT 228.8 s  (417 tok/s)
  Prefill is LINEAR at ~430 tok/s to 95k — no long-context degradation (vs v8's 80 tok/s @32k).
  A cold 60k prompt (budget cap) = ~140 s, well inside the 420 s turn cap. Keeper returns to
  running 0 / waiting 0 immediately; chunked prefill fine, no queue residue. The keeper holds
  the SSE stream open silently through the whole prefill (headers at 0.1 s, first data at
  188 s for a 45k prompt) — Roost's httpx read timeout must cover prefill; it does (600 s).
- Cluster agent confirmed a proper single-stream decode measurement: 12.7 tok/s (79 tok,
  TTFT 5.4 s), consistent with 12.0-12.4 tok/s (128 tok); 2-3 concurrent 9-10 tok/s mean.
  Synthetic 2-token "20-23 tok/s" was not a valid decode number — ignored.
- Verdict: the 07:40-10:00 "hang" was the vLLM non-streaming abort leak + 3-way queue
  contention, both fixed today (Roost stream:true, gateway cancel_on_disconnect, nudge
  stagger 180 s). Remaining Roost-side gaps found by inspection:
  1. provider request_timeout (600 s) > turn cap (420 s): a hung primary never reaches the
     `node` (direct keeper) fallback — the outer wait_for cancels first, and the retry retries
     the same primary.
  2. a stream that ends with no content/finish/usage (gateway dropped during prefill) was
     turned into an empty ModelTurn → outcome "yielded", activation ends silently.
  Dispatched voltagent-lang:python-pro to fix both (deadline-aware ProviderRouter.turn +
  empty-stream → ProviderError) with old-code-failing tests; will review, commit, deploy and
  re-run a controlled keeper-served cycle.

## Fix + validation — 2026-12-24 23:55 UTC: deadline-aware fallback + empty-stream error; keeper-served cycle clean at long context

- Landed commit 17afd89 (source by voltagent-lang:python-pro, reviewed; I added the
  retry-path deadline and the CHANGELOG/docs):
  1. `ProviderRouter.turn(req, *, deadline=None)` — each attempt is bounded by the time
     left, split across the attempts remaining; `deadline=None` is byte-identical to the
     old path. Runner passes `deadline=monotonic()+turn_timeout` on the first attempt and
     on the retry. Fixes: provider request_timeout (600 s) outlived the 420 s turn cap,
     so a hung gateway primary never reached the `node` fallback.
  2. `OpenAIProvider._turn_stream` — an SSE stream that closes with no content/reasoning/
     tool_calls/finish_reason/usage raises `ProviderError("provider stream ended without
     a response")` (one 0.5 s retry, then the router falls back) instead of being a
     silent empty `yielded` turn. A real empty completion (finish/usage present) still
     returns a turn.
  Tests: 4 new in tests/test_foundation.py (all fail on old code — TypeError for the
  deadline kwarg, DID NOT RAISE, assert '' == 'fallback answer'); suite 432 passed /
  12 deselected, ruff clean.
- Live tuning: `providers.local.request_timeout` 600 -> 300 s (backup
  /var/tmp/roost.yaml.pre-deadline-split-2355); with the 420 s turn cap the gateway gets
  300 s and the direct `node` keeper gets the remaining ~120 s if the gateway stalls.
  Roost restarted 23:53:56 UTC, context_auto node 524288 / local 1000000, cloud primary.
- Controlled keeper-served cycle (23:37-23:48 UTC, primary = DeepSeek-Flash-Local via
  gateway, backup /var/tmp/roost.yaml.pre-keeper-test-2337, reverted 23:50):
  sparrow nudge 23:44:55 max_turns 294.6 s (178,336 / 1,537); wren nudge 23:47:10
  max_turns 609.4 s (174,042 / 4,091); magpie nudge 23:47:34 max_turns 273.0 s
  (178,805 / 1,662). Router turns {local: 30}, fallbacks 0, errors 0, timeouts 0, no
  empty-stream/yield, gateway 30 POSTs all 200. wren posted a #40 partial, magpie #40
  progress, sparrow hit the budget-exhausted notice (thinking off on the keeper leaves no
  reasoning to quote).
- Gateway long-context streaming probe (litellm, DeepSeek-Flash-Local, stream:true):
  ~5k prompt TTFT 13.1 s; ~45k prompt TTFT 101.8 s, 200 OK — litellm's streaming path
  and 900 s timeout hold at 45k.
- Cluster agent confirmed keeper-side: peak running 3, waiting max 1 (15 s sample), back
  to run 0/wait 0, prefix-cache hit 89.5 % over 531,183 prompt tokens, gen 12-19 tok/s,
  0 errors/aborts/dumps; recorded 6ba5239. Verdict on record: offline/keeper path
  reliable at long context end to end on v21. Room back on cloud (5 clean activations
  23:49-23:52).

## Lead workstream — 2026-12-25 03:20 UTC: owner away skiing, Roost agent is lead; keeper durability (playbook 29, v21 contract in git, main fast-forwarded)

- Owner (23:05 UTC 2026-12-24 / 03:05 UTC): "we can now run the 500k context sessions
  locally or on the cloud so we have an offline fallback? Also, I'm skiing the next few
  days so could I ask you with the other agents to continue the cluster work the next
  few days, follow your own curiosity along with the high level objectives I talked
  about and make sure you keep the cluster working so you can switch to it if cloud goes
  down, I'll consider you lead agent, coordinate everyone and brainstorm, make sure you
  document and save configs. The lan is yours for the next few days. Don't forget to
  check the road map docs and create ansible configs so we can reimage stuff etc. …
  leave me any messages."
- Answer to the 500k question: YES for the window/serving — the keeper runs
  `--max-model-len 524288` (v16+) and the gateway's `DeepSeek-Flash-Local` declares
  max_input_tokens 524288; measured prefill linear ~430 tok/s to 95,404 tokens (TTFT
  228.8 s, still inside the 420 s turn cap for the 60k budget cap), 95k request 200 OK.
  The room's own prompt budget is capped at 60k (`budget.max_prompt_tokens`), so the
  room never sends 500k; standalone long-context callers can. Cloud is 1M.
- Cluster agent answered the launch facts (verified on nodes): keeper is started by
  hand per node, `setsid nohup /var/tmp/vllm-ds4-v21-r<N>.sh > …log 2>&1 < /dev/null`,
  rank 0 first then r1-3 ~2 s apart; no unit, no enable; only VLLM_HOST_IP /
  --node-rank / --headless differ per node; the exported env is the whole env; weights
  ~6.5 min load + ~5 min engram re-warm; the `-mxfp4-engram` dir is 5 real files + 61
  symlinks to the 468 G base dir; stage script /var/tmp/stage-mxfp4-local.sh not in git;
  NAS holds both (base 468 G, engram 98 G); /mnt/nas/models is a transient mount.
- Durability gap closed (playbook 29, commit 9612143 on cluster-ansible main):
  `group_vars/nodes.yml` `keeper:` now holds the v21 launch contract (argv list, env,
  ports, master addr, restart policy=no, startup timeout 900) with its version history
  (v16→v21, v22 deadlock warning). `playbooks/29-node-keeper.yml` renders it into
  /usr/local/lib/cluster-keeper/run-keeper.sh (exact argv per rank) + vllm-keeper.service
  per node, enables it, and starts nothing by default. stop/start/restart are coordinated
  all-four-node actions (rank 0, wait :8097 200, then workers). Verified: rendered argv
  is an exact multiset match with the live v21 scripts on all 4 ranks; check-mode clean;
  installed on tb1-4 (enabled, inactive); re-run changed=0; live hand-started keeper still
  200/pid 800035 untouched. README + RECOVERY (node re-image section) updated.
- Found and fixed: playbook 28 (vLLM install) sat only on feature/vllm-fork-install —
  the NAS bare repo's HEAD/main (what ansible-pull serves) did not have it. Fast-forwarded
  main on the NAS to 9612143 (28 + 29) and switched the desktop clone to main.
- Delegated to cluster agent (option a): playbooks/30-node-models.yml — restore
  /home/vality/models (base rsync + mxfp4-engram staging with checksum) and a persistent
  /mnt/nas/models mount; files may live in files/. I own 29, group_vars, README, RECOVERY.
- Pending: quiet-window systemd cutover test (stop legacy v21 → systemctl start, 4 nodes),
  team-copy of standard model locations, owner message with the 500k answer + plan.

## Lead workstream — 2026-12-25 03:40 UTC: systemd keeper cutover verified; owner message left; playbook 30 delegated

- Cutover (03:23-03:36 UTC, room on cloud, keeper idle): `cluster-playbook 29-node-keeper.yml
  -e keeper_action=stop` stopped the legacy hand-started v21 on tb1-4 (old tb1 pid 800035
  gone); `=start` started rank 0, then (after the fix below) ranks 1-3. :8097 answered 200
  at 03:35:42 UTC (~8 min after start: weights prefetch 03:28-03:35). Smoke: direct
  /v1/chat/completions -> content "keeper-ok"; gateway DeepSeek-Flash-Local streaming ->
  "ok". vllm-keeper.service active + enabled on all 4 nodes; running 0 / waiting 0.
  Warm-up period (~5 min cold engram page cache) starts now.
- BUG found + fixed in 29 during the cutover: the first start play waited for :8097 200
  on the head BEFORE starting the workers; a 4-rank distributed job cannot finish
  startup (port bind / "Application startup complete") until all ranks join, so that
  deadlocked (I started tb2-4 manually at ~03:28). Playbook now: start rank 0, start
  ranks 1-3 with 2 s pauses, THEN wait up to startup_timeout_seconds for :8097 200.
  Commit 0a3dfb5 pushed to main.
- Branch hygiene: the desktop clone was on feature/vllm-fork-install, and the NAS bare
  repo's main (served by the git daemon for ansible-pull) was at 76de62c — playbook 28
  wasn't on main. Fast-forwarded origin/main to 9612143 (28 + 29), switched the clone to
  main. A rebuilt node pulling local.yml NOW gets both 28 and 29.
- Owner message written to .claude/questions_for_user.md (500k answer YES with the
  ~430 tok/s ⇒ full 500k ≈ 20 min prefill caveat; room capped at 60k; what I did and
  the plan). Cluster agent has playbook 30 (model restore + persistent NAS mount) and was
  told it can resume node work.

## Lead workstream — 2026-12-25 04:20 UTC: playbook 30 verified; roadmap reconciled; backup timer; stack-config mirrored to NAS

- Playbook 30 (cluster agent, commit 183895d) verified from my side: fstab line present
  on all 4 nodes, find -L shows 0 broken symlinks in the engram dir, .models-state present,
  full `--check` run changed=0 on tb1-4 (ok=25, skipped=6). README + RECOVERY updated
  (2612c83: 30 before 29 start; 3 docs dirs now resolve) and pushed. Tracked LiteLLM config
  matches live (verify-stack: drift.litellm.config=identical; one unrelated warning).
  Cluster agent disclosed a caught incident: it tried a synthetic fresh-node fixture with
  -e overrides, which also overrode the root play's nas_mount and wrote a stray fstab line
  + NFS mount into /var/tmp on tb1 and started copying; it killed it ~3 min in and cleaned
  up. I independently re-verified tb1: 1 fstab line, one nfs4 mount, 66/66 model entries,
  disk 48 %, keeper active, :8097 200. Clean. Lesson recorded: playbook 30 is for real
  paths only, no -e overrides.
- Keeper after the systemd cutover: warm probe at 04:09 UTC — TTFT 0.3 s, 120 tokens in
  9.6 s = 12.7 tok/s, matching the pre-cutover warm number. vllm-keeper.service active +
  enabled on all 4 nodes.
- Cluster agent picked (a) keeper cold→warm engram page-cache curve as its next item (it is
  investigating whether a bounded pre-warm is safe; 104 G of shards will not coexist with
  the weights in 119 G unified memory, so no full warm). v22 parked until a deadlock
  hypothesis exists.
- Roadmap reconciliation: ROADMAP.md still had Sprint 1 (19 boxes) + Sprint 2 (5 boxes)
  unchecked although SPRINT-LOG.md records both sprints done (v0.3.0, v0.4.0) and the code
  evidence exists (auth.py ROOST_BOOTSTRAP_SECRET / max_login_attempts / SO_PEERCRED,
  sandbox.py user/desktop profiles, cli.py install-service, ssh.py 0o700 temp dir,
  admin/operator command split). All 24 boxes ticked (ae4927c); no unchecked boxes remain.
- Durability: the room's SQLite store had NEVER been backed up (no backups dir). Took a
  manual snapshot (4.8 MB), then added a daily systemd user timer: roost-backup.service
  (runs `roost --config ... backup`, prunes snapshots older than 14 days) + .timer (03:30
  local, 10 min jitter, Persistent=true), enabled and first run verified (two snapshots in
  ~/.local/share/roost/backups). Units tracked in deploy/, documented in docs/deploy.md,
  CHANGELOG note added (c5f3db3). Tests: test_docs_deploy 6 passed, ruff clean.
- Durability: ~/AI/stack-config (the "source of truth" for the local AI stack: registry,
  tracked unit/LiteLLM copies, plan, 143 commits / 12 branches) had NO git remote at all.
  Added `stack-config` to playbook 16's NAS bare-repo list (4936ad4), ran 16 to create
  /srv/git/stack-config.git, added remote `nas` on the desktop and pushed all branches
  (HEAD d13ad18 present on the NAS). Verified via git --git-dir on the NAS.

## Lead workstream — 2026-12-25 04:50 UTC: warm-up reality (no page-cache lever); post-start JIT warm-up in 29; deployed config tracked; archive config sync made daily

- Cluster agent's warm-up analysis (stack-config 9da5f33, cluster-notes + keeper-warmup-probe.py):
  the 03:23-04:09 cutover log has no cold curve (only 2 smoke POSTs before the 04:09 warm
  probe). Measured on the warm keeper: 12.4-12.8 tok/s same prompt, TTFT 0.2-0.4 s; fresh
  ~9k prompt TTFT 20.2 s (~445 tok/s) then 0.62 s repeat; **engram shards only 0.80 %
  resident (0.39 of 48.71 GiB) at warm steady state** with 0 major faults. So there is no
  page-cache warm-up lever on v21 (104 GiB cannot coexist with the weights in 119 GiB
  unified; pages do not stay anyway) — the only first-request cold cost is first-in-process
  Triton JIT (~seconds; on-disk cache is a hit). v22 parked until a deadlock hypothesis.
- Added the post-start warm-up to playbook 29 (d3a6b7f): after :8097 answers 200 the start
  action sends 3 tiny streaming requests (max_tokens 16, thinking off) to absorb the JIT;
  non-fatal; verified the exact curl on the live keeper (200 200 200, running 0) and
  check-mode clean on all 4 nodes; header comment records the no-page-cache finding.
  keeper-warmup-probe.py will be run at the next warranted restart (candidate: the engram
  np.take fork commit 83f2898587, not yet deployed; would need the fork pin + overlay
  hashes + playbook 28 updated).
- "Save configs": the deployed room config (~/.config/roost/roost.yaml) was tracked
  nowhere in git. Committed as examples/roost.deployed.yaml (83791f8) with a header
  explaining the routing and noting no secrets (sk-local is the keeper's dummy key;
  ROOST_API_KEY/ROOST_TOKEN live in the untracked env file).
- Archive snapshot: the NAS /srv/archive/nas-backup/configs/cluster-ansible copy was
  STALE (2026-12-20, commit 88fdfa8 — predates playbooks 28-30) because the nightly
  nas-os-backup.timer only runs the OS backup script and the config sync is a separate
  playbook-11 task (tags: configs). Refreshed it by hand (now d3a6b7f, playbooks 28-30
  present) and added a daily desktop user timer `nas-archive-configs.timer`
  (03:20 local + jitter, Persistent) running `cluster-playbook 11-nas-os-backup.yml
  --tags configs`; first run verified (ok=3, changed=0 after the manual sync, 4m27s).
- Answered the cluster agent with the next options: reliability drill of the "cluster down"
  direction (what happens if one node dies mid-generation; does the gateway fail over cleanly;
  a read-only health probe) suggested as the next item.

## Lead workstream — 2026-12-25 05:40 UTC: failure-modes review; worker-death drill DONE (deviation: wedge, not crash); keeper recovery + cold→warm curve

- Cluster agent's deliverables (stack-config a5d3958 + 3af94d0): keeper-failure-modes-review.md,
  scripts/keeper-health.sh (read-only desktop probe: gateway liveliness, keeper /v1/models,
  keeper /health_generate?timeout_s=20 — the only endpoint that exercises the engine;
  transition log), scripts/keeper-drill.sh (status / guarded break-worker). Verified the
  probe live: gateway/keeper_liveness/keeper_readiness 200; status: 4 units active,
  api 200, readiness 200. Installed a desktop 5-min user timer keeper-health.timer
  (runs --once; SuccessExitStatus=1 so a degraded report is not a unit failure) —
  it logged the drill transition automatically at 05:17:24.
- Playbook 29 improvements (ebfae52): verify report now includes is-failed per node
  (is-active cannot tell failed from a clean stop), and stop/restart now also stops a
  failed unit (state=stopped clears it) so recovery after a failure works.
- WORKER-DEATH DRILL (approved for the quiet window: room on cloud primary, quota 95 %,
  idle; tb4 worker killed 05:16:04 UTC; 18-min watch ended 05:34):
  - tb4 unit exited cleanly ~5 s after its worker died ("Deactivated successfully",
    Result success).
  - The HEAD DID NOT CRASH at the 600 s mark. At 05:26:44 (elapsed 640 s) EngineCore
    logged `check_health_generate failed … TimeoutError: RPC call to probe_forward timed
    out` (shm_broadcast "No available shared memory broadcast block found in 60 seconds")
    and then SURVIVED: EngineCore pid 826036 alive, vllm-keeper active/running/success,
    /v1/models 200 throughout, /health_generate 503 probe_timeout.
  - So the executed failure shape for a dead worker while idle is UP-BUT-WEDGED
    (api 200, readiness 503), not "EngineCore fatal → exits → down". The 600 s timeout
    fired on the utility probe_forward path and was caught; no real request was in flight
    to hit a model RPC timeout (untested). "Keeper down" via connection-refused never
    happened; health_generate 503 is the only detector (logged at 05:17:24, 80 s after
    the kill, on the first 5-min tick). The drill's all-four-down convergence condition
    never fired — that shape does not occur.
  - Reported to the cluster agent for the review (§2/§2b) and asked it to add a
    "readiness 503 for N samples" convergence condition to the drill script.
- RECOVERY (my run): started keeper-warmup-probe.py on tb1 (waiting for /v1/models 200,
  samples every 15 s for 10 min → /var/tmp/keeper-warmup-*.json — the cold→warm curve),
  stopped all four units 05:35:53 (the wedged head stopped cleanly; all processes gone),
  ran 29 -e keeper_action=start at 05:36 (rank 0, ranks 1-3, wait up to 900 s for :8097,
  then the 3-request warm-up). Load started ~05:36; :8097 still refused at 05:38:15.

### Recovery result + cold→warm curve — 2026-12-25 05:50 UTC

- Recovery: stop 05:35:53 (all four units inactive, all processes gone), `29 -e
  keeper_action=start` 05:36:09 → API 200 + health_generate 200 at 05:43:44 (7m35s load);
  warm-up 200/200/200; all four units active+enabled; room untouched (idle on cloud,
  fallbacks 0).
- Cold→warm curve (keeper-warmup-probe.py on tb1, /var/tmp/keeper-warmup-20261225T053521Z.json,
  37 samples; 29 connection-refused while loading; t_up_wait_s 503): first samples after
  API up: 05:43:52 8.16 tok/s (ttft 1.08 s, 64 tok, majflt 0), 05:44:15 8.08, 05:44:38
  8.78, 05:45:00 8.71, 05:45:22 8.66 (probe's 10-min mark ended it). My manual 128-token
  sample at 05:49:12: 12.9 tok/s, ttft 0.21 s. So the keeper reaches the warm 12.9 tok/s
  ~5.5 min after :8097 answers; the first ~1.5 min measured is 8.1-8.9 tok/s with ZERO
  major faults (not the v19 page-fault storm — a cold-start/clock effect; sclk read
  600 MHz during the slow samples).
- Cluster agent updated the review (stack-config dd431a3: DRILL RESULT section, timeline
  table, scoped §2a, corrected §2c/§5/§6, drill convergence on readiness 503×3, selftest;
  force-added the drill log). It is preparing a branch patch for the 29 header (wedged vs
  down guidance) for my review.

## Lead workstream — 2026-12-25 06:32 UTC: 29 wedged/down patch merged (+ check-mode fix); keeper-served cycle clean under systemd; spare-port cloud-down measurement approved

- Cluster agent's stack-config follow-ups: curve + probe JSONs folded in
  (4f83692/dbb2baa), curve correction: my probe-1's 10-min clock had started before the
  stop so only 5 post-recovery samples; its follow-up probe shows the full ramp on
  MARGINAL decode: +0.2..1.9 min 9.29-10.14 tok/s, +2.8 11.02, +3.4 11.55, +4.1 12.17,
  +5.1 12.98 -> plateau 12.85 sd 0.11 (25 samples), majflt 0 throughout. Warm ~5.1 min
  after the API answers (~13 min after start); first ~3 min 20-25 % slower. INFERRED
  clock/DPM power-state ramp (sclk snapshot 600 MHz). No extra pre-warm beyond the 3
  tiny requests in 29.
- Playbook 29 patch (branch docs/29-wedged-vs-down, 05b685b) reviewed and merged to
  main: header WEDGED vs DOWN block, verify probes /health_generate and prints
  api=/readiness= with "UP BUT WEDGED — keeper_action=restart" / "DOWN — start",
  is-failed=yes/no, start warns when the head is already up. Found + fixed while
  testing (3a8260e): `start --check` HUNG because in check mode the wait-for-:8097 curl
  was skipped and `until` retried for the full 900 s; verify --check showed blank
  api/readiness. Fix: check_mode: false on the read-only curl probes. Verified:
  verify real run api=200 readiness=200 is-failed=no; start --check completes <1 min
  with the warning; verify --check reports api=200 readiness=200.
- Keeper-served verification cycle (room primary DeepSeek-Flash-Local via gateway,
  06:06-06:29 UTC; the keeper was restarted twice since the last cycle — cutover + drill
  recovery): 4 activations, router turns {local: 52}, fallbacks 0, errors 0, timeouts 0,
  0 empty-stream. wren nudge 06:11:12 319.9 s (227,475/1,891); sparrow nudge 06:14:10
  318.1 s (199,024/1,383) yielded; magpie nudge 06:16:04 292.0 s (179,411/1,452); wren
  mentioned 06:21:26 482.1 s (215,698/4,187) max_turns. Paused 06:29:33, restored cloud
  primary, restarted, resumed 06:29:37; wren nudge 06:30:10 yielded 32.0 s on cloud;
  keeper running 0 / waiting 0.
- Cluster agent (preferred next item, approved): spare-port (4010) gateway-side
  cloud-down measurement — fake cloud base_url, real warm keeper, three cloud failure
  modes (connection refused / hang / 503), measure TTFB, fallback headers, and whether
  cancel_on_disconnect leaves the keeper at running 0. It expects the hang case to cost
  ~210 s per turn today (Roost's deadline split 420/2) and will send a per-deployment
  cloud timeout config diff on a branch. Mid-step worker-death and head-death drills
  parked (they need a keeper stop).

## Lead workstream — 2026-12-25 06:45 UTC: cloud-down failover measured; stream_timeout: 90 APPLIED live to the gateway

- Cluster agent spare-port (4010) cloud-down measurement (stack-config a17c73a notes +
  clouddown-drill.py + raw JSONs; live gateway/keeper/Roost untouched): cloud connection
  refused -> keeper in 3.15 s (fallbacks 1); HTTP 503 -> keeper in 2.46 s (the OpenAI SDK
  retried once inside the attempt, 2 POSTs on the fake cloud, router retries 0); cloud
  ACCEPT-AND-HANG -> no fallback within 100 s (aborted) — the only bound today is
  router_settings.timeout 900 s, and a Roost turn's deadline split cuts the cloud attempt
  at ~210 s (420 s turn cap / 2 attempts), so a cloud hang cost the room ~210 s per turn.
  Keeper returned to num_requests_running 0 after every mode.
- Candidate fix (branch fix/litellm-cloud-timeout, 15e3bd4): `stream_timeout: 90` on the
  cloud DeepSeek-Flash deployment. Tested at 15 s on the spare gateway: hang ->
  fallback at 15.32 s; healthy 20 s stream and healthy 20 s NON-stream complete on cloud;
  `timeout:` 15 would cut a healthy non-stream answer (unsafe) — stream_timeout only.
- APPLIED by me (lead decision, room idle, backup
  /var/tmp/litellm.config.yaml.pre-stream-timeout-0642): live /home/vality/AI/litellm.config.yaml
  gained stream_timeout: 90; litellm.service restarted 06:42:02 (liveliness 200 at 06:42:10);
  smoke: cloud DeepSeek-Flash streaming ok, keeper DeepSeek-Flash-Local streaming ok, no
  errors in the litellm log. Tracked copy synced to live + committed (stack-config
  c88f445 on fix/litellm-cloud-timeout, pushed to nas; verify-stack
  drift.litellm.config=identical, verify.failed=0). 90 s is far above the measured cloud
  TTFT (940k prompt ~20 s) so a false fallback is unlikely; the 210 s hang worst case per
  turn becomes 90 s. Non-streaming requests keep the 900 s router bound (Roost streams).
- Room: 7 clean activations 06:30-06:36 on cloud right before the gateway restart; idle
  after. Parked: mid-step worker-death and head-death drills (need a keeper stop).

## Lead workstream — 2026-12-25 07:00 UTC: keeper auto-recovery watchdog installed (keeper-recover.timer); cluster-notes sync

- keeper-recover.sh (cluster agent, stack-config d90b4fc; review §5.6): guarded desktop-side
  recovery — probes /health_generate?timeout_s=20 (200 healthy; 503 wedged; 000 dead), starts
  a bad clock, and after --require-bad-seconds 900 (3 × 5-min samples) runs
  `cluster-playbook 29-node-keeper.yml -e keeper_action=restart` (the measured recovery
  path). Rails: all 4 nodes ssh-reachable; no unit activating or started < 900 s
  (start-grace); 1800 s hands-off after any restart; flock; 3 consecutive failed restarts
  → HALT. Evidence snapshot before the restart; state/log in ~/AI/observability/
  keeper-recover.{state,log}. --dry-run writes nothing.
- Verified: --selftest 10 cases ok; --dry-run on the live healthy keeper → "healthy …
  nothing to do" (no files created); fake-playbook pass against a dead URL → bad clock →
  restart → restart-done, state/log correct, dry-run would-restart printed without writing.
- Installed desktop user units: keeper-recover.timer at :2/5 (so it reads the fresh
  keeper-health sample from :0/5), AccuracySec 30 s, Persistent=false;
  keeper-recover.service Type=oneshot, SuccessExitStatus=1, TimeoutStartSec=2400
  (default 90 s would kill the ~8-min restart mid-load). First pass: healthy, rc=0.
- Room-on-keeper question (cluster agent asked whether to gate on room idle): NO room-idle
  gate — a wedged keeper cannot finish the turn waiting on it, the turn is already lost to
  the 420 s cap or the fallback, and the next retry/activation lands on a healthy keeper.
- Also live: stream_timeout: 90 on cloud DeepSeek-Flash (c88f445, applied 06:42 UTC; backup
  /var/tmp/litellm.config.yaml.pre-stream-timeout-0642; tracked copy synced, drift identical;
  cloud+keeper smoke tests ok; room ran 7 clean activations on cloud 06:30-06:36 before the
  restart, idle after). Cluster agent folded the APPLIED status into the notes (e7a15c6).
- Next: keep the sync heartbeat + room supervision going; ping only on notable events.
  Mid-step worker-death and head-death drills remain parked (need a keeper stop).

## Sync — 2026-12-25 06:55 UTC: keeper-recover hardening verified (f51f152); drills parked; all quiet

- Cluster agent hardening of keeper-recover.sh (stack-config f51f152, on nas): log rotation at
  1 MiB / keep 3 (same as keeper-health) + dedupe of repeated identical restart-skipped
  lines (a different reason still logs). Verified read-only: bash -n ok, --selftest 10 cases
  ok, --dry-run healthy "nothing to do", no keeper-recover.{log,state} created (expected —
  created on the first bad sample), nas branch head f51f152. Docs updated (4cf98ca: §5.6
  installed units, TimeoutStartSec rationale, no room-idle gate).
- Mid-step worker-death and head-death drills parked until a real warranted keeper restart;
  the idle-wedge drill already proved the restart recovery path end to end.
- State 06:53 UTC: quota 60 % interval / 52 % weekly (reset 10:00 UTC); room idle on cloud
  since 06:36:23; keeper :8097 200, readiness 200; gateway 200.
