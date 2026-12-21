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
- **Token budget safety:** neither agent may exhaust the MiniMax API token budget —
  check quota periodically (`~/.local/bin/mmx quota show`, or
  `~/code/roost/scripts/window-check.sh`); below 25 % of the interval window or 10 % of
  the weekly window → take a break until the reset.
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
