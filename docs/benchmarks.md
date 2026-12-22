# Harness benchmarks

Does the roost *approach* work — a persistent room with a task board, nudges, and
review — and what does it cost on different backends? These are real runs on
2026-12-21, measured with `scripts/bench_harness.py` against two OpenAI-compatible
endpoints:

- **cloud** — `DeepSeek-Flash` via LiteLLM at `http://127.0.0.1:4000`.
- **cluster** — `Qwen3-32B-W4A16` (auto-round W4A16, dense 32B) at tensor-parallel 4
  across four 119 GiB unified-memory nodes (`http://192.168.0.67:8093`, vLLM 0.36,
  `max_model_len 8192`, `--compilation-config '{"cudagraph_mode":"NONE"}'` — torch.compile
  on, CUDA/HIP graphs off; see [live-validation](live-validation.md) for the crash that
  led there).

All runs are scripted; the harness seeds the same task board (haiku on #1 → wren, a
description improvement on #2 → sparrow; both on the solo bird when `--birds` is one
bird), triggers the birds sequentially, and records per-activation wall time, turns,
tool calls, tokens, cache hits, board progress and each bird's degeneracy score.
Re-run with:

```bash
.venv/bin/python scripts/bench_harness.py \
  --base-url http://127.0.0.1:4000 --model DeepSeek-Flash \
  --label cloud --concurrency 1,2,4 --nudges 2 --out /var/tmp/bench-cloud.json
```

## Raw endpoint throughput

2 requests per concurrency level, 160 max tokens, temperature 0.2.

| backend | conc | latency p50 | aggregate tok/s | per-request tok/s |
|---|---|---|---|---|
| cloud DeepSeek-Flash | 1 | 2.05 s | 66.6 | 66.6 |
| cloud DeepSeek-Flash | 2 | 1.67 s | 148.0 | 74.0 |
| cloud DeepSeek-Flash | 4 | 1.88 s | 278.8 | 69.7 |
| cluster Qwen3-32B TP=4 | 1 | 9.47 s | 16.9 | 16.9 |
| cluster Qwen3-32B TP=4 | 2 | 10.13 s | 31.5 | 15.8 |
| cluster Qwen3-32B TP=4 | 4 | 11.24 s | 56.8 | 14.2 |

Tool-call probe (`tools` + tool_choice auto) passed on both. The cluster is ~4× slower
per stream and ~5× slower in aggregate at conc 4; per-request throughput is the
binding constraint for a room (a 2–4 turn activation takes ~35–130 s there).

## Room trials — 3-bird team vs a solo bird

`context_size 8192`, `max_output_tokens 1024`, activation budget 300 s, sequential
(1 in flight). "Posts" counts messages the birds actually put in the room.

| backend / config | activations | turns | tool calls | posts | wall s | completion tok | tokens/post | board after |
|---|---|---|---|---|---|---|---|---|
| cloud team, 1 round | 3 | 15 | 14 | 2 | 31.0 | 3 196 | 1 598 | #1 #2 done |
| cloud team, 2 rounds | 6 | 26 | 28 | 5 | 100.0 | 10 273 | 2 055 | #1 #2 #3 done (#3 self-created audit task) |
| cloud solo, 2 rounds | 2 | 12 | 13 | 1 | 23.9 | 2 000 | 2 000 | #1 #2 done |
| cluster team, 1 round | 3 | 8 | 5 | 2 | 265.0 | 3 687 | 1 844 | #2 done, #1 in_progress |
| cluster team, 2 rounds | 6 | 10 | 10 | 7 | 380.6 | 5 133 | 733 | #1 #2 done |
| cluster solo, 2 rounds | 2 | 4 | 8 | 2 | 115.9 | 1 660 | 830 | #1 #2 done |

Readings:

- **Solo vs team is consistent across backends.** One bird closes the seeded board at
  ~3–4× lower wall time and ~3–5× fewer completion tokens; the team instead reviews,
  cross-checks and (on cloud) extends the board. Cost per post is of the same order
  (cloud 2 000 vs 2 055; cluster 830 vs 733). A solo bird is the economical choice for
  a small fixed board; the team earns its cost when work benefits from review.
- **The approach works on both.** On cloud the 2-round team self-created an audit task
  (#3), wren audited it, sparrow verified the closure note, and the board ended 3-for-3
  with evidence. On the cluster the birds closed both tasks with notes and magpie
  critiqued in round 2; round 2 was short ("all done" reports), so the local model was
  less self-directing than cloud DeepSeek-Flash. All birds stayed healthy
  (degeneracy scores ≤ 0.15) in every run.
- **Cache behaviour.** Cloud reports cache hits in its usage: 83–89 % of prompt tokens
  across these runs (prefix caching working well on the stable system preamble). The
  cluster's vLLM build does **not** report `cached_tokens` in usage (server-side prefix
  cache hit rate was ~55 % in the server log), so client-measured `cached=0` there is a
  reporting gap, not an absence of caching.
- **What the trials changed in Roost** — the harness runs exposed real bugs that were
  then fixed (all in the changelog and [live-validation](live-validation.md)):
  slash-bearing model ids truncated at the first `/`; vLLM's `message.reasoning`
  field; prompt tokens counted once per activation (impossible cache ratios); provider
  outages misrecorded as degenerate turns; read-only + `yield` scored as empty turns;
  a small-window context budget that ignored the ~3.2k-token tool schema; a classifier
  whose 160-token budget a reasoning model spent on thinking (fail-closed on benign
  commands); silent activations after tool work (`yield` reason now required plus one
  `[REPORT]` wrap-up ask); and a global activation concurrency cap
  (`run.concurrent_max`).

## Reasoning off: 32k window on the cluster (2026-12-21 22:10–22:29 UTC)

Same 1-round 3-bird trial on the raised 32k endpoint, thinking **on** (endpoint default)
vs **off** (`extra_body: {chat_template_kwargs: {enable_thinking: false}}`, the deployed
setting). The thinking-on run also exposed `<yield>…</yield>` tags and
`<|start-of-text|>` control tokens in room posts — now stripped by the sanitizer.

| run | activations | turns | tool calls | posts | wall s | completion tok | tok/post | board after |
|---|---|---|---|---|---|---|---|---|
| cluster 32k, thinking on | 3 | 8 | 9 | 3 | 271.7 | 3 663 | 1 221 | #1 #2 done |
| cluster 32k, thinking off | 3 | 10 | 7 | 3 | 109.9 | 486 | 162 | #1 done, #2 todo (1 note) |

Per bird (thinking off): wren 4 turns/3 tools/60.8 s/136 comp tok, sparrow 2/1/17.8 s/88,
magpie 4/3/31.3 s/262. Thinking off is ~2.5× faster wall time and ~7.5× fewer
completion tokens for the same 1-round trial; posts were clean prose with no markup.
The trade-off showed once: wren left #2 `todo` after adding the note (closed #1).

## TP=2 vs TP=4: room trial and raw throughput (2026-12-22 00:13–00:19 UTC)

The cluster agent served Qwen3-32B-W4A16 on **2 nodes** (head + tb2, same 32k config,
`NCCL_ALGO=Tree`) for a window, then restored TP=4. Same 1-round 3-bird room trial
(32k, thinking off) and raw single-stream/concurrency numbers:

| metric | TP=2 | TP=4 |
|---|---|---|
| raw conc 1 (tok/s, p50) | 17.1 (11.68 s) | 16.9 |
| raw conc 2 agg / per req | 30.1 / 15.1 | 31.5 / — |
| raw conc 4 agg / per req | 27.8 / 7.0 | 56.8 / — |
| KV cache tokens / concurrency at 32k | 781,312 / 23.8× | 1.63 M / 49.9× |
| room trial: activations / turns / tools / posts | 3 / 16 / 13 / 3 | 3 / 10 / 7 / 3 |
| room trial: wall s / completion tok / tok per post | 132.2 / 828 / 276 | 109.9 / 486 / 162 |
| room trial: board after | #1 done, #2 todo (1 note) | #1 done, #2 todo (1 note) |

Reading: single-stream TP=2 ≈ TP=4 (+1 %); TP=4 wins clearly at concurrency 4 (~2×)
and has 2× the KV capacity. The room trial difference is mostly model-path variance
(the TP=2 trial partly overlapped the raw benchmark; same board outcome). So for the
room's low-concurrency traffic TP width is not a lever — TP=4 stays the default for
aggregate throughput; TP=2 only helps if nodes are needed for something else.

## Live suite on the cluster

`tests/test_live.py` (12 tests — provider shapes, tool loop, two-bird room, commands
and mentions, classifier gate, task board, setup steward, blog draft/approve, shift
rotation, SSH approval) passed **12/12 in 751.9 s** against the cluster endpoint with
`ROOST_LIVE_CONTEXT_SIZE=8192`, `ROOST_LIVE_ACTIVATION_SECONDS=300`,
`ROOST_LIVE_MAX_OUTPUT_TOKENS=1024`, sequential.

## Reproduce

```bash
# cloud baseline
.venv/bin/python scripts/bench_harness.py --base-url http://127.0.0.1:4000 \
  --model DeepSeek-Flash --label cloud --concurrency 1,2,4 --nudges 1
# team vs solo
.venv/bin/python scripts/bench_harness.py --base-url ... --model ... --skip-raw \
  --nudges 2 --birds wren --context-size 8192 --max-output-tokens 1024
# live suite against any endpoint
ROOST_LIVE_BASE_URL=http://192.168.0.67:8093 \
ROOST_LIVE_MODEL=/home/vality/models/Qwen3-32B-W4A16 \
ROOST_LIVE_CONTEXT_SIZE=8192 ROOST_LIVE_ACTIVATION_SECONDS=300 \
ROOST_LIVE_MAX_OUTPUT_TOKENS=1024 \
  .venv/bin/python -m pytest tests/test_live.py -q -m live
```

Raw JSON for every run is kept in `/var/tmp/bench-*.json` on the development box; the
summary tables above are the numbers from those files.
