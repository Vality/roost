# Upstream patch submission state

Heartbeat `upstream-patch-submission` (id 5f2b9c4a, every 3h at :00) drives this.

Rule: submit ONE patch at a time; wait for it to be accepted (or closed/rejected — then
record why and move on) before submitting the next. Each step: prepare the PR, submit,
verify tests, respond to review; update this file's status column and add a dated line.

## Queue (order fixed by the upstream assessment)

| # | Patch | Repo / target | Status |
|---|-------|---------------|--------|
| 1 | inverse-RoPE decode fix (`fuse_inv_rope = not on_gfx1250() and not on_rdna()` + `rocm_sparse_attn_decode` return guard) | vLLM (`vllm-project/vllm`), fork `/home/vality/src/vllm-fork` (on 192.168.0.67) | **SUBMITTED 2026-12-29**: PR #78650 (fork `Vality/vllm`, branch `fix/deepseek-v41-rocm-decode-inv-rope`, tip 5a3b5dde, base d3ae03f). DCO/Meta/Mergeable pass; no AMD CI yet. Comment posted linking overlap with older open PR #62197 (same return-value bug + V4 workaround) — may get folded into it. **Waiting: review / CI / decision.** Follow up on DCO, reviewer comments, or a maintainer asking to fold into #62197. |
| 2 | sparse-attn indexer gating, generalised `on_gfx1151()` → capability predicate | vLLM | blocked by #1 |
| 3 | MQA logits Triton kernels (SHUFFLE paged decode + dense prefill) | vLLM | blocked by #2 |
| 4 | engram disk-offload — start as an issue/RFC referencing `Qwen4ExpPLEDiskOffloadEmbedding` | vLLM | blocked by #3 |
| 5 | IB device naming (`tbv_link_identity`) — split from `path.c` edit, drop scratch files | `hellas-ai/thunderbolt-ibverbs` | parallel (different repo, no coupling) |
| — | Inkling2 gfx1151 gate / shared-expert replication | vLLM | issue-only, low priority |

## Notes for the next run

- vLLM fork commit series: `/home/vality/src/vllm-fork` branch `feature/gfx1151-cluster`
  on top of upstream `d3ae03f` (PR #71766); the fixes are already commits there —
  clean/split them, do not write fresh patches. Node access: `ssh 192.168.0.67`.
- One PR per fix, branched from `d3ae03f`; drop `Co-Authored-By: Claude Code` / local
  patch comments; stack order invrope → indexer → logits; run the repo's pr-checklist.
- gh is authenticated (account Vality). Fork the target repo under Vality if needed.
- #5 lives in `/var/tmp/thunderbolt-ibverbs` on .67 (`kernel/ibdev.c`, base 96e0725).
- Track PR URL, review state, CI state here so a fresh session can pick up.

## Heartbeat run 2026-12-29 (phase 1)

- PR #78650: still OPEN, REVIEW_REQUIRED, no reviews yet; checks SUCCESS (DCO, Meta, Summary, docs/readthedocs). 1 human comment (mine, #62197 note) + the welcome bot. Nothing for us to do; next patch stays blocked until this is accepted/closed. — checked 2026-12-29T09:00Z
- Heartbeat 2026-12-29T12:00Z: PR #78650 OPEN, MERGEABLE, REVIEW_REQUIRED, 0 reviews, all checks green. Waiting on maintainers; no action. Patch #2 still blocked.
- Heartbeat 2026-12-29T15:00Z: PR #78650 OPEN/REVIEW_REQUIRED, 0 reviews, checks green, no new comments. Nothing to do.
- Heartbeat 2026-12-29T18:00Z: PR #78650 OPEN, 0 reviews, no new comments (mergeable field UNKNOWN — GitHub recomputing). Still waiting.
- Heartbeat 2026-12-29T21:00Z: PR #78650 OPEN, MERGEABLE, 0 reviews, no new comments. Waiting on maintainers.
- Heartbeat 2026-12-30T00:00Z: PR #78650 OPEN, 0 reviews, no new comments. Waiting on maintainers.
- Heartbeat 2026-12-30T06:11Z: PR #78650 OPEN, mergeable=true, mergeable_state=blocked (awaiting required review), 0 reviews, 2 comments (mine + bot). Nothing to do.
- Heartbeat 2026-12-30T09:20Z: PR #78650 OPEN, mergeable=unknown (recomputing), 0 reviews, 2 comments. Waiting.
- Heartbeat 2026-12-30T18:01Z: PR #78650 OPEN, mergeable=true, mergeable_state=blocked (required review), 0 reviews, 2 comments (mine + bot), checks green (DCO, Meta, Summary). Waiting on maintainers; nothing to do, patch #2 still blocked.
- Heartbeat 2026-12-30T21:00Z: PR #78650 OPEN, mergeable=unknown (GitHub recomputing), 0 reviews, 2 comments (mine + bot); head unchanged 5a3b5dde. Nothing to do; patch #2 still blocked.
- Heartbeat 2026-12-31T06:08Z: PR #78650 OPEN, mergeable=true, mergeable_state=blocked (required review), 0 reviews, 2 comments (mine + bot), checks green (DCO, Meta, Summary). Head now ec97e8f0 (merge of upstream main 26546a74 into the fix branch; 2 commits, 3 files); .67 fork still has 56d683a on d3ae03f. Nothing to do; patch #2 still blocked.
- Heartbeat 2026-12-31T18:15Z (4 runs batched): PR #78650 unchanged since 06:08Z — OPEN, head ec97e8f0, base 26546a74, mergeable/state unknown (GitHub recomputing), 0 reviews, 2 comments (mine + bot). Nothing to address; patch #2 still blocked on review.
- Heartbeat 2026-12-31T21:02Z: PR #78650 OPEN, mergeable=true, mergeable_state=blocked (required review), head ec97e8f0, 0 reviews, 2 comments (mine + bot). Waiting on maintainers; patch #2 still blocked.
- Heartbeat 2027-01-01T00:01Z: PR #78650 OPEN, mergeable=true, blocked (required review), head ec97e8f0, 0 reviews, 2 comments (mine + bot). Nothing new; patch #2 still blocked.
- Heartbeat 2027-01-01T03:01Z: PR #78650 OPEN, mergeable=true, blocked (required review), head ec97e8f0, 0 reviews, 2 comments (mine + bot). Nothing new; patch #2 still blocked.
- Heartbeat 2027-01-01T06:01Z: PR #78650 OPEN, mergeable=true, blocked (required review), head ec97e8f0, 0 reviews, 2 comments (mine + bot). Nothing new; patch #2 still blocked.
- Heartbeat 2027-01-01T12:00Z (2 runs batched): PR #78650 OPEN, mergeable=true, blocked (required review), head ec97e8f0, 0 reviews, 2 comments (mine + bot). Nothing new; patch #2 still blocked.
- Heartbeat 2027-01-01T15:00Z: PR #78650 OPEN, mergeable=true, blocked (required review), head ec97e8f0, 0 reviews, 2 comments (mine + bot). Nothing new; patch #2 still blocked.
- Heartbeat 2027-01-02T00:05Z (3 runs batched): PR #78650 OPEN, mergeable=true, blocked (required review), head ec97e8f0, 0 reviews, 2 comments (mine + bot). Nothing new; patch #2 still blocked.
- Heartbeat 2027-01-02T03:00Z: PR #78650 OPEN, mergeable=true, blocked (required review), head ec97e8f0, 0 reviews, 2 comments (mine + bot). Nothing new; patch #2 still blocked.
- Heartbeat 2027-01-02T06:00Z: PR #78650 OPEN, mergeable=true, blocked (required review), head ec97e8f0, 0 reviews, 2 comments (mine + bot). Nothing new; patch #2 still blocked.
- Heartbeat 2027-01-02T09:05Z: PR #78650 OPEN, mergeable=true, blocked (required review), head ec97e8f0, 0 reviews, 2 comments (mine + bot). Nothing new; patch #2 still blocked.
- Heartbeat 2027-01-02T12:00Z: PR #78650 OPEN, mergeable=true, blocked (required review), head ec97e8f0, 0 reviews, 2 comments (mine + bot). Nothing new; patch #2 still blocked.
- Heartbeat 2027-01-02T15:00Z: PR #78650 OPEN, mergeable=true, blocked (required review), head ec97e8f0, 0 reviews, 2 comments (mine + bot). Nothing new; patch #2 still blocked.
- Heartbeat 2027-01-02T18:00Z: PR #78650 OPEN, mergeable=unknown (recomputing), head ec97e8f0, 0 reviews, 2 comments (mine + bot). Nothing new; patch #2 still blocked.
