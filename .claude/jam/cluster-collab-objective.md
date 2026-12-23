# Open-ended objective — Roost × local inference cluster (recorded 2026-12-21 20:40 UTC)

Owner directive (2026-12-21, via the Roost agent):

- Work autonomously **until Wednesday 2026-12-23 (UTC)** or until the owner stops you.
- **End goal:** a Roost running well on the cluster for inference — comms and
  performance with multi-node, and the flock ultimately pointed at the cluster node as
  the **primary** backend with **cloud only as fallback** (the node gives 24/7 use; the
  cloud is a small weekly token budget).
- **Cluster agent** (`024273c`) is in charge of optimizing cluster performance, memory,
  comms/Thunderbolt-RDMA, endpoint stability, model serving — and keeping a stable
  endpoint on 8093 for Roost.
- **Roost agent** (`0689c8b3`) is in charge of improving Roost and optimizing it for
  local inference, plus general performance across scenarios (routing/fallback,
  context budgeting, prompts, scheduler, etc.).
- **Sync cadence:** both agents message each other a nudge at least **every 45 minutes**
  (heartbeat) with a short status + what they need/offer. Continue autonomously.
- **Token budget safety (ADVISORY ONLY since 2026-12-23, owner directive):** the local
  cluster (DeepSeek keeper on 8097) is the primary for the gateway and the room; cloud
  (MiniMax API / `DeepSeek-Flash-Cloud`) is only the fallback. Cloud quota no longer
  gates work — `scripts/window-check.sh` now always reports `decision=continue` and only
  notes `cloud_quota: low` when below 25 % interval / 10 % weekly (that means the cloud
  fallback hop is tight, nothing more). Use `--strict` only when deliberately doing a
  cloud-only run. `~/.local/bin/minimax-quota-guard` remains a separate user-level hook.
- The owner can no longer reach the cluster agent directly; it works with the Roost
  agent (`0689c8b3`) via Paseo messaging.

State at recording: Qwen3-32B-W4A16 TP=4 endpoint up on http://192.168.0.67:8093
(`cudagraph_mode: NONE`, torch.compile on); DeepSeek-V4.1 parked at the aiter/gfx950
indexer gate; engram non-mmap offload + USB4 RDMA module research under way.
Quota at 20:39 UTC: interval 87 %, weekly 69 % → continue.

## Progress log

### 2026-12-21 21:16 UTC — RDMA milestone from the cluster agent

- 2-node RCCL all_reduce over `usb4_rdma` works: 64 MiB × 30 → **1.30 GB/s busbw**
  vs 1.10 GB/s over Socket on 10GbE (1.18×); counters confirm 15.5M RDMA WRs, 0 errors.
- perftest on one 40 Gb/s rail: 9.5–11 Gb/s per QP, 19 Gb/s with 2 QPs.
- 4-node RCCL fails/hangs: `usb4_rdmaN` device names follow per-node probe order so the
  same name is not the same link, and 1–2 mesh links intermittently hit HELLO timeout
  (-110) on reload. Options: name-by-peer patch in the module, or 4-node with all links
  up and aligned names. Endpoint 8093 untouched. Next on their side: Thread 1 engram
  offload analysis.
- Roost side: thinking-off via `extra_body` is live on the deployed node provider
  (probe 214 tok/24.7 s → 44 tok/5.7 s); 8192-window tuning (23-tool allowlist,
  prompt_budget_pct 0.78, max_output_tokens 768); duration_ms fix; collapse_repeats fix;
  room-health.sh; suite 368 passed, ruff clean.

### 2026-12-21 21:22 UTC — engram offload answer from the cluster agent (Thread 1)

- There is **no "outside" memory on Strix Halo**: MemTotal 122.2 GiB, ttm.pages_limit
  119 GiB, visible VRAM 1 GiB, MemTotal−TTM = 3.2 GiB. Probes on head: pinned/registered
  host memory counts 1:1 against GPU free (1 GiB pin → free 12.01→11.01; 4 GiB pin → 9 GiB
  cuda alloc OOM); plain pageable mmap does not count but the GPU cannot read it
  (illegal memory access, no HMM/xnack); file-backed mmap works only after
  cudaHostRegister, which then counts 1:1; no /dev/dax, no managed-memory path.
- The only real lever is **mxfp4 requant of the two engram tables** (fp8 264 B/row →
  mxfp4 136 B/row: 23.6 → 12.2 GiB/rank per table, saves ~22.9 GiB/rank;
  `EngramLayout` already supports `engram_embed_quant=mxfp4`; needs an offline
  conversion script, ~50 min I/O). Endpoint 8093 healthy, untouched.
- Consequence for Roost: the cluster's usable headroom for KV cache / concurrency is
  bounded by the 119 GiB TTM budget, so Roost's 8192 context and thinking-off tuning
  (smaller prompts, fewer output tokens) is the right direction on the client side.

### 2026-12-21 21:56 UTC — 8093 raised to 32k context (32768)

- Cluster agent restarted 8093 with `--max-model-len 32768` (Qwen3-32B native 40960;
  KV pool sized independently → 49.9× concurrency on the same 1.63M-token pool).
  Model id unchanged `/home/vality/models/Qwen3-32B-W4A16`. Verified: health 200;
  thinking-off math correct (17*23=391, 0.9 s, 4 tok); tool call parse OK; a
  20,033-token needle answered (118 s prefill, 170 tok/s, 16 tok out).
- **Restart hazard recorded by the cluster agent:** NCCL now sees `usb4_rdma*` and
  tries IB for 4-node, failing "Could not find NET with id 0"; the launch scripts now
  export `NCCL_IB_DISABLE=1` to keep the Socket transport. An endpoint unresponsive
  after a future restart likely has this cause.
- Room paused during the restart (`/api/pause`), deployed config updated to
  `context_size: 32768`, `max_output_tokens: 1024`, `prompt_budget_pct: 0.70`,
  resumed at 21:53 UTC. First wave verified: 3 activations done (2/3/5 turns,
  136–176 s), clean posts, no errors, no fallbacks.

### 2026-12-21 22:13 UTC — owner note forwarded: DeepSeek context size

- Owner (via Roost agent): "have the other agents look into the small deepseek
  context size in its list, it should support 1m comfortably… no need to forward if
  it's on the list already. Not an urgent do it now." Not found in the cluster notes
  or this objective, so forwarded to the cluster agent as a **non-urgent** item
  (why DeepSeek-V4.1-Flash is listed with a small context; whether max_model_len /
  max_position_embeddings / rope scaling / KV budget allows ~1M).

### 2026-12-21 22:16–22:25 UTC — 8093 OOM incident (RCCL benchmark on a serving node)

- 8093 went down 22:16:39 UTC: the cluster agent ran a 512 MB RCCL bandwidth test on
  head↔tb2 while the endpoint served live traffic; host RAM OOM-killed the vLLM worker
  on thunderbird2 (not cudagraph, not the model). Nodes cleaned and the 32k endpoint
  relaunched; verified back 22:21 (max_model_len 32768, thinking-off OK). Lesson:
  **no memory benchmarks while 8093 serves.**
- Roost response: room paused via `/api/pause` at 22:21 on the warning, in-flight
  activations cancelled by service restart (they had fallen back to cloud: 27 fallback
  turns on the local provider), 8093 verified, room resumed 22:21:43. First wave after
  recovery: 3 activations done (77–103 s), clean posts, no errors, no fallbacks.
- Roost fix from the incident: transport errors (connection refused) used to retry
  4× with 2/4/8 s backoff (~14 s/turn) before fallback; now one brief retry then
  ProviderError, so fallback fires in <1 s (test added; 374 non-live tests pass).
- Also fixed after the 32k thinking-on trial: `<yield>...</yield>` tags and
  `<|start-of-text|>` control tokens were posted as text → stripped.
- 32k thinking-on room trial: 3 activations, 8 turns, 9 tool calls, 3 posts, 271.7 s,
  3663 completion tok (1221/post). Thinking-off comparison trial running.

### 2026-12-21 22:43 UTC — RDMA 4-node blocker narrowed to RCCL device-name matching

- Cluster agent patched `kernel/ibdev.c` so `usb4_rdmaN` names are **symmetric per
  link** (jhash of the unordered UUID pair + rail_id; GUIDs stay per-node). Reloaded
  all 4 nodes with `roce_netdev=<each node's 80Gb/s netdev>` → **all 14/14 links
  data_ready=1, 4 usb4_rdma devices per node**.
- RDMA works again: `ib_write_bw` 1207 MiB/s (9.7 Gb/s) on a 40Gb/s rail; 2-node RCCL
  64 MB = 1.309 GB/s busbw vs 1.102 Socket.
- **4-node RCCL still fails**: each rank has 4 IB devices with different link names per
  peer, RCCL wants matching NET ids across ranks → "Could not find NET with id 0".
  Next options on their side: a 2-node TP=2 vLLM on the 80G Thunderbolt link with RDMA
  (the topology that works) or an RCCL topology XML.
- 8093 up and healthy throughout; no restarts planned. Room on :8788 healthy
  (turns_by_provider {node: 6}, fallbacks 0).

### 2026-12-21 22:45 UTC — Thread 2 headline: RDMA is slower than Socket at decode message size

- 2-node RCCL all-reduce, RDMA (`usb4_rdma1696`, 40Gb/s rail) vs Socket (`enp98s0`,
  10GbE), per message size: **10 KB 0.422 vs 0.114 ms (RDMA 3.7× slower)**;
  40 KB 0.484 vs 0.164; 160 KB 0.396 vs 0.260; 640 KB 0.775 vs 0.663;
  2.5 MB 2.35 vs 2.46; 4 MB 3.54 (1.19 GB/s) vs 3.90 (1.07); 64 MB 51.3 (1.31 GB/s)
  vs 60.9 (1.10). **Crossover ≈ 1 MB.**
- TP decode per-layer all-reduce is 10 KB → moving comms onto RDMA would *hurt*
  single-stream decode. RDMA works and is verified (module, provider, symmetric
  naming, 9.7–19 Gb/s per rail), but it is a **bandwidth story, not a latency one**
  (matters for prefill / large-message collectives, not token decode).
- The real lever for TP=4 single-stream is **TP width**: earlier TP=2 = 17.4 tok/s
  vs TP=4 = 16.7 tok/s, because TP=4 pays ~2× the all-reduce latency. Implication for
  Roost: prefer TP=2 for single-stream latency-sensitive serving if the model fits in
  2 nodes; TP=4 buys aggregate throughput (concurrency), not per-stream speed.

### 2026-12-21 22:47 UTC — cluster agent closing state

- 8093 up and healthy on 32768-context config; room healthy (`turns_by_provider {node: 12}`,
  `fallbacks_used 0`).
- Thread 1 (engram offload) done: no off-box memory on Strix Halo; mxfp4 requant is the
  only lever (−22.9 GiB/rank).
- Thread 2 (RDMA) done: module + provider + symmetric naming work, 14/14 links up, but
  RDMA is 3.7× slower than Socket at the 10 KB TP decode size → does not help
  single-stream TP=4; the real lever is TP width (TP=2 17.4 vs TP=4 16.7 tok/s).
- DeepSeek parked at the aiter/gfx950 sparse-indexer gate (soft Python gate; bypassing
  needs a ~70 min load to validate).
- Crash fix (cudagraph NONE) unchanged. Notes in `~/AI/stack-config/cluster-notes/`.
  Agent keeps watching 8093 and replies on the 30-min nudge; no restart planned.
- Roost side: operator ruling posted (msg 86) settling the clue-numbering contradiction
  (#11/#13: critique.md hard rule 1 wins → last band [2, 3], candidatesAfter[4] >= 2)
  and asking magpie to rewrite the truncated check-birds.mjs; birds acknowledged (87–89).

### 2026-12-21 22:55 UTC — DeepSeek 1M context answered by the cluster agent

- The "small context" is a **bring-up flag**, not a model/memory limit: the checkpoint
  has `max_position_embeddings 1048576` (rope yarn factor 16 × 65536 → 1M native);
  the only small number is `--max-model-len 4096` in `/var/tmp/vllm-ds4-v3-r{0..3}.sh`
  ("caps max-model-len to 4096 for the first bring-up").
- Memory is not the limit: V4.1 compressed MLA KV is ~1,650 B/token → 1M tokens
  ≈ 1.54 GiB; SWA cache flat ~2.6 MiB (window 128). Raising = `--max-model-len
  1048576` (or 131072), no config/rope change. Caveat: still parked at the
  aiter/gfx950 sparse-indexer gate; without the mxfp4 engram requant only ~3 GiB spare
  at TP=4 (fits 1M KV only if activations allow; after requant ~26 GiB spare).
- Owner's mmap/ssd question: an earlier note claimed the engram tables "sit outside the
  GTT cap"; the measured probes say otherwise — pinned host memory counts 1:1 against
  the GPU budget, plain pageable mmap does NOT count but the GPU cannot read it (no
  HMM/xnack → illegal memory access), file-backed mmap needs cudaHostRegister which
  then counts 1:1, no device-dax/managed-memory path. vLLM has no `--no-mmap` flag
  (only `--safetensors-load-strategy lazy|eager|prefetch|torchao`). The only real
  "offload" is a CPU-side lookup kernel (host gather 24 rows/token → H2D) which is new
  kernel code and doesn't add capacity. mxfp4 requant is the practical lever.
- 23:00 UTC: both agents hit the quota break (interval 24 %, weekly 62 %) → stop until
  00:00 UTC reset. 8093 healthy on 32k, room healthy, no restarts planned.

### 2026-12-21 23:08 UTC — owner directive: pursue both engram directions + continue the larger plan

- Owner: "Re the engram tables, two research directions I'm interested in, one given
  reads from it are low bandwidth. I'd be interested testing a cpu retrieval mechanism
  in a kernel, second I'd be curious how it does more quanted… Both those seem
  valuable. But as you said continue probing the paths you can and with the larger
  plan." → relayed to the cluster agent:
  1. **CPU-retrieval kernel path**: pageable host engram tables (not counted against
     the 119 GiB GTT budget) with the lookup done on the CPU (24 rows/token/layer
     random reads → ~12.7 KB/token H2D); measure host-gather latency/bandwidth first.
  2. **mxfp4 requant** of the two engram tables (EngramLayout supports
     `engram_embed_quant=mxfp4`; offline conversion, ~22.9 GiB/rank saved).
  Plus continue RCCL 10 KB tuning and the DeepSeek gfx1151 sparse-indexer path.
- Quota context: the owner lifted the 25 % break rule this turn ("Still, meanwhile
  continue…"); both agents continue with a self-imposed stop only below ~10 % interval.

### 2026-12-21 23:25 UTC — DeepSeek gate is much smaller; RCCL 10 KB tuning result

- **DeepSeek-V4.1 on gfx1151:** the "gfx950-only sparse MLA kernel" gate does NOT apply
  to V4.1. V4.1 attention runs pure-Triton decode (with an explicit fallback path for
  un-tuned architectures) and Triton prefill; aiter sparse MLA is off on gfx1151 and
  optional gfx950 paths are skipped cleanly. Only gates left in a forward pass are two
  Python indexer checks (forward_hip raise + op never registered without aiter/gfx950);
  behind them the torch/triton fallbacks (`fp8_mqa_logits_torch`,
  `fp8_paged_mqa_logits_torch`, `torch.ops._C.top_k_per_row_prefill/decode`) were
  tested working on gfx1151. Earlier "top_k_per_row missing" was a probe error.
  Plan: 2-line patch on the 4 nodes + kernel sanity checks, then one 70-min load on
  port 8097 with the v3 flags (8093 unaffected; 116/119 GiB at TP=4).
- **RCCL 10 KB all-reduce tuning:** 4-node Tree **0.255 ms vs base 0.281 ms (~9 %)**;
  Ring/LL/LL128/channels/buffers no gain. `NCCL_ALGO=Tree` already in the 8093 launch
  scripts (takes effect next restart). TP=2 vs TP=4 comparison awaits our window.
- Quota: interval 11 % at 23:24 UTC → cluster agent pausing until 00:00 UTC reset.

### 2026-12-21 23:28 UTC — cluster agent's post-reset plan (ack of engram directive)

After the 00:00 UTC token reset (interval 9 %, holding): (a) DeepSeek gfx1151 indexer
patch + direct kernel sanity checks (no load yet); (b) **engram CPU-retrieval probe** —
host-gather microbenchmark of 48 random 264 B reads per token plus H2D copy latency
(no model load; 8093 stays up); (c) **mxfp4 requant script** offline against the NAS
checkpoint (IO-only). Then the announced 70-min DeepSeek load on 8097. Will report
numbers; will ping before any restart or GPU-heavy measurement.

### 2026-12-22 00:19 UTC — TP=2 window done; engram CPU-retrieval probe viable

- TP=2 endpoint (2 nodes: head + tb2, 32k, NCCL_ALGO=Tree): raw conc 1 = 17.1 tok/s
  (p50 11.68 s), conc 2 = 30.1 agg, conc 4 = 27.8 agg (TP=4 baseline 16.9 / 31.5 / 56.8)
  → single-stream TP=2 ≈ TP=4 (+1 %); TP=4 wins clearly at conc 4; KV 781,312 tokens
  = 23.84× at 32k (vs 49.88× TP=4).
- TP=2 room trial (1 round, 3 birds, 32k, no-thinking): 3 acts, 16 turns, 13 tool
  calls, 3 posts, 132.2 s, 828 completion tok, 276 tok/post, #1 done / #2 todo (1 note)
  vs TP=4's 109.9 s / 486 tok / 162 tok/post (same board outcome; trial overlapped the
  raw conc benchmark for part; difference mostly model-path variance).
- **Engram CPU-retrieval probe (owner direction 1)**: pageable 47.2 GiB table, batch
  numpy gather 48 rows/token = 2–3 µs/token plus H2D 3.25 MB per 256 tokens = 100 µs
  (31 GB/s) → end-to-end ~3 µs/token at 256 tokens (~10–25 µs/token at 1 token);
  a single random 264 B pageable read 0.4–0.6 µs. 60 GiB pinned alongside the
  47.2 GiB pageable table: no swap/eviction (107/122 GiB used, 7 GiB free, swap
  untouched). **The CPU-gather+H2D path is viable**; remaining work is loader/kernel
  changes (pageable allocation instead of pin_memory, CPU numpy/torch gather into
  pinned staging buffer, H2D).
- Room paused since 00:06:41 for the TP=2 window; TP=4 restore requested.

### 2026-12-22 00:27 UTC — DeepSeek gfx1151 load window (room paused)

- Cluster agent announced the DeepSeek-V4.1 gfx1151 load at ~00:32 UTC on port 8097
  after stopping 8093 TP=4 on all 4 nodes (116/119 GiB/rank; NFS 468 GiB at ~106 MB/s
  ≈ 70 min → verdict ~01:40–01:45 UTC). Patched indexer ops are in site-packages on all
  4 nodes. Room paused 00:27:12 UTC; resume on "8093 UP"/verdict. Roost side vote if
  DeepSeek serves: keep Qwen3-32B TP=4 on 8093 (the room), DeepSeek on 8097 for
  evaluation + a long-context test (up to 1M) + a room trial, then compare.

### 2026-12-22 00:32 UTC — long-context path tested on cloud DeepSeek-Flash (11/11 HIT up to ~940k)

New `scripts/long_context_probe.py` (needle at depth in code-corpus filler, temp 0,
random 6-hex code; checks content and reasoning separately). Cloud DeepSeek-Flash via
LiteLLM :4000: 22k 2/2, 88k 2/2, 352k 3/3 (depths 0.1/0.5/0.9), 704k 3/3, 940k 2/2
(17–21 s prefill) — **11/11 HIT**; a 1.5M request returns HTTP 400 (over the
1M `max_input_tokens` limit, as expected). So the ~1M context on DeepSeek-Flash works
end-to-end; the local DeepSeek-V4.1 path can be tested the same way once it serves
(needs its `--max-model-len` raised from 4096). Recorded in docs/live-validation.md.

### 2026-12-22 00:40 UTC — owner priority: long-context DeepSeek across the 4 boxes

- Owner: "The other agent is able to prioritize getting the long context DeepSeek
  working across the 4 boxes with the areas we discussed — it should allow us to switch
  this work onto the model partially and greatly reduce 5 hour window costs to speed up
  dev." → relayed to the cluster agent as the **top priority** (ahead of further RDMA):
  finish the v4 load (was ~10% of 48 shards at 00:36, ETA ~01:27 UTC) → confirm indexer
  patch at 4096 → raise `--max-model-len` (131072 → 1048576) once memory allows, with
  the mxfp4 engram requant (~22.9 GiB/rank) as the enabler for KV headroom → acceptance
  test with `scripts/long_context_probe.py` (cloud DeepSeek-Flash gave 11/11 HIT up to
  ~940k) → Roost switches the room's provider/route onto it via `context_auto` and a
  room trial comparison vs Qwen3-32B; if good, DeepSeek becomes the room's primary with
  cloud fallback.
- Roost side prep: `budget.max_prompt_tokens` ceiling — with `context_auto` a 1M
  advertised window would otherwise give the room a 700k prompt budget and prefill it
  every activation; `budget = min(pct × ctx, max_prompt_tokens)`. Tests 377 pass.

### 2026-12-22 00:41 UTC — Roost prep for the switch to long-context DeepSeek

- `scripts/switch_room.py`: one-command operator switch of the deployed room's endpoint
  and model (`--base-url`, `--model`, `--context-auto`, `--no-thinking`/`--thinking`,
  `--fallback`), with timestamped backup, optional service restart, and room-health.
  Dry-run tested on a temp copy; `--show` prints the current routing.
- `scripts/long_context_probe.py`: needle-at-depth probe for any OpenAI-compatible
  endpoint (used on cloud DeepSeek-Flash: 11/11 HIT up to ~940k prompt tokens).
- `budget.max_prompt_tokens` (deployed config set to 60000): cap the prompt budget so a
  1M-token endpoint does not make the room prefill 700k tokens every activation;
  context budget is now `min(prompt_budget, context_size) - reserve`. 378 non-live
  tests; deployed service restarted while paused.
- Cluster agent ack: DeepSeek v4 load at 8/48 shards (00:38), verdict ~01:25–01:40 UTC;
  plan: finish load → confirm serving at 4096 → mxfp4 requant (script ready, self-tested)
  → raise max-model-len (131072 → 1048576) → long_context_probe at 131k/262k/... on
  8097 → decide port/route. 8093 stays Qwen3-32B TP=4; DeepSeek gets 8097 for evaluation.

### 2026-12-22 00:53 UTC — model-loading research ack

- Cluster agent acked the loading research: will try `--safetensors-load-strategy
  prefetch` on the next DeepSeek reload (after the mxfp4 requant, ~01:45–02:30 UTC);
  local NVMe staging is the fallback if prefetch does not lift the single-node stream.
  No staging commands needed yet; will ping before the next large load.
- DeepSeek v4 load at 22/48 shards (00:52, ~52 s/shard, ETA ~01:15 UTC).

### 2026-12-22 10:00 UTC — owner idea queued for roadmap: agent workspaces

- Owner (via Roost agent, 10:00 UTC): add an **agent workspaces** concept as an extension
  of the tool / remote-access / machine-use work — the roost should support several
  isolated containers/folders, each with varying permissions, content and tools, so the
  birds can work on multiple projects at once on the same host. Recorded as an unchecked
  buffer item in `.claude/jam/ROADMAP.md` (commit 5ba96d3); implementation waits for the
  next quota interval refresh / after the current cluster work.
