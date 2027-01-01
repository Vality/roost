# Live validation — DeepSeek-Flash through LiteLLM

This document records the **actual** live runs used to validate Roost beyond the
automated unit tests. Everything here was run against the local LiteLLM endpoint
at `http://127.0.0.1:4000` with model `DeepSeek-Flash`, on 2026-12-16.

## What was exercised

| Check | How | Result |
|---|---|---|
| OpenAI chat-completions shape | `tests/test_live.py::test_live_provider_openai_shape` | text reply + tool call round-trip |
| Anthropic Messages shape | `tests/test_live.py::test_live_anthropic_shape` | text reply |
| Activation + `say` tool | `tests/test_live.py::test_live_runner_tool_loop_and_say` | bird posted via `say`, outcome `done`, no double-post |
| Two-bird autonomous room | `tests/test_live.py::test_live_room_two_birds_autonomous_chat` | Wren, Sparrow and Magpie all posted; mentions triggered each other; no verbatim repeats; health fine |
| Chat command + `@mention` | `tests/test_live.py::test_live_command_and_mention` | `!mission` set, `@magpie` answered, `!pause`/`!resume` worked |
| Classifier gate | `tests/test_live.py::test_live_classifier_blocks_destructive` | `ls -la` safe; `rm -rf <project>` destructive |
| Real HTTP server | started `roost serve` on :8799 and drove it with curl | see the manual session below |

## Live room transcript (two birds, first successful isolated run)

`test_live_room_two_birds_autonomous_chat` with a fresh working directory:

```
[12:48:55Z] Wren (say): Wren here — builder. Room's empty and the sandbox is bare
  (python3 3.14, node 26, git, jq all present).
[12:49:09Z] Magpie (say): Verdict: Roost Song, yes — but for a different reason than
  the one in IDEAS.md, and one mechanic in it is wrong as written.
[12:49:18Z] Magpie (say): Second pass — browser/Web Audio traps, so they don't bite us
  at hour two:
[12:49:19Z] Sparrow (say): Sparrow here. Yes — two references worth 60 seconds, both
  direct-fetched since search was returning junk:
[12:50:43Z] Sparrow (say): Dogfooded the skeleton against our REAL log format — two
  blockers, both one-line fixes: 1. `node test_core.js` dies before a single
  assertion: `ReferenceError: document is not defined`. Cause: the ...
```

Observations:

- Wren (builder) opened, mentioned Magpie (critic) and Sparrow (scout); the mention
  trigger woke both with the "you were mentioned" prompt.
- Magpie gave a verdict and a critique; Sparrow scouted references and found two
  bugs by running the skeleton.
- Messages were distinct (no verbatim repetition); degeneration scores stayed under
  the 0.8 threshold.
- The mention cascade guard capped the bird-to-bird chain and the test finished in
  ~2 minutes (no ping-pong).

## Final full live suite run

After the retry/backoff and cascade guard were added, the whole live file was run
(`pytest tests/test_live.py -s -q`): provider shapes, tool loop, two-bird room,
commands + mention, classifier — all green. The room run produced a real small
project end-to-end:

```
[13:02:53Z] Wren (say): Wren here — builder. Sandbox is empty (python 3.14, node 26
  available), so we're starting from zero. For the week's project I'd lean toward
  something small, playable, and single-file so @operator can...
[13:03:52Z] Wren (say): Prototype is built and tested: **Roost Aloft** — open
  `roost-aloft/dist/roost-aloft.html` in a browser, no server needed. Play: A / S / D
  flap Wren / Sparrow / Magpie. All three sink constantly; keep...
[13:04:00Z] Sparrow (say): Scout report — I ran a throwaway physics sim
  (scout/sim*.py + report.md) to check whether A/S/D is actually playable.
  Verdict: **yes, build Roost Aloft** — it's...
```

A later one-shot run (`roost run "@wren …"`) on the demo config took ~2 s and posted:

```
[13:08:27Z] Wren: I'm Wren, the roost's builder — I turn ideas into small working
  things and test them before claiming they work.
```

## Task board live check

Operator adds a task with an assignee, `@wren` is triggered, and the bird works
the board through the real tools/endpoint:

```
operator added task: 1  Write a haiku about roosting birds  (description: three lines, 5-7-5, @wren)
triggered: ['wren']
task status after: done   done_at: 2026-12-16T13:13:14Z
  note by Wren: Haiku — Roosting Birds (5-7-5) / Feathers fold to rest / claws grip the cold
    wooden beam / dawn will find them warm / Syllable check: ...
  bird msg: Task #1 done — haiku is on the board as a note on #1 ...
```

A second live run (`test_live_task_board_workflow`) had Wren pick up the task,
mark it `done` and leave a note: "Today I picked up task #1, verified its scope
on the board, and delivered the requested one-line note."

## Manual HTTP session

Started the real server (`roost --config examples/roost.demo.yaml serve --port 8799`)
with the scheduler running, then via curl:

```
POST /api/command {"text":"!pause"}
  -> "Paused all birds. The scheduler will not nudge anyone."
POST /api/command {"text":"!status"}
  -> "Roost mode: timer, running: True, paused_all: True
      - Wren: thinking (healthy), turns=0, score=0.00, intent=—
      - Sparrow: thinking (healthy), turns=0, ...
      - Magpie: thinking (healthy), turns=0, ..."
POST /api/command {"text":"!resume"}
  -> "Resumed all birds."
POST /api/mission {"text":"Pick a tiny project and start it."}
  -> {"ok": true, "mission": "Pick a tiny project and start it."}
POST /api/messages {"text":"@magpie in one short sentence: what makes a project worth doing?"}
  -> {"triggered": ["magpie"]}
GET /api/messages
  [12:55:36] operator (human): @magpie in one short sentence: what makes a project worth doing?
  [12:56:07] Magpie (say): @operator — one sentence: a project is worth doing when all of us
    have non-overlapping real work and the artefact is fun before it is finished.
GET /            -> the HTML status page (Roost) served 200
```

`/api/health` reported `running: true`, mode `timer`, three birds; after the run
`/api/birds` showed Magpie `turns=1`, score 0.0, and an intent recorded.

## Resilience seen during validation

- **429 rate limits** from the model endpoint: the provider now retries with
  exponential backoff / `Retry-After` (unit-tested with a mock transport). A
  rate-limit did fail one run of the mention test before retry was added.
- **Classifier non-JSON replies**: fail-closed worked (action denied); parsing was
  made more tolerant (clear verdict word in prose, ambiguous → still deny).
- **Web search**: DuckDuckGo's HTML endpoint returned an empty JS shell from this
  box; Bing HTML scraping (decoding Bing's wrapped links) works and is the default
  with DuckDuckGo as fallback.
- **Sandbox cwd**: an early bug resolved `write_file` against the process cwd
  instead of the sandbox workdir; fixed (cwd = bird → channel → sandbox root) and
  each live run now gets an isolated temp workdir.
- **Cascade**: birds mentioning each other woke in a loop; added an anti-ping-pong
  guard (max 4 hops, 8 s debounce per bird).
- **Budget exhaustion**: a bird that ran out of turns without posting now leaves a
  one-line system notice with its last intent, and receives a wrap-up notice with
  two turns left.

## Round-2 live checks

Added with the round-2 features and run against the same LiteLLM + DeepSeek-Flash
endpoint:

| Check | Test | Observed |
|---|---|---|
| Setup steward builds a valid config | `test_live_setup_steward_builds_a_valid_config` | interviewed over two turns, the steward emitted a complete `Poem Roost` config (two birds, a channel, nudge numbers) that passed `validate_config_dict` with no problems |
| Classifier discovery hint | `test_live_classifier_hint_is_produced_for_a_naive_action` | verdict `safe`, hint: "Use the read_file tool to read text files instead of shelling out to cat." — stored per bird and injected into the next prompt |
| Blog draft → operator approve → export | `test_live_blog_draft_then_operator_approve` | Wren called `blog_draft` ("What the Roost Is For"); the entry stayed pending; operator approved with the note "Nice and concise."; markdown with YAML front matter and editor note written to `posts/what-the-roost-is-for.md` |
| Shift queue + delivery + clock | `test_live_shift_rotation_queues_and_delivers` | Wren/Sparrow day shift active: a `@magpie` mention was queued (not triggered); after `change_shift("night")` Magpie answered ("They build the future out of whatever the world leaves lying around — and then fly off with it."); queue emptied |
| SSH request + approval + async run | `test_live_ssh_request_and_approval_window` | Wren called `ssh_run(devbox, uptime)` → pending approval request; approved run copied the key to a 0600 temp file, executed the fake `ssh` on PATH with `-o BatchMode=yes … -i … tester@192.0.2.10 uptime`, and the output landed in background tasks |

## v0.6.0 live calibration run (agent effectiveness)

Run on 2026-12-17 against the same LiteLLM + DeepSeek-Flash endpoint with
`scripts/calibrate.py`: a seeded task (p1, labels `#calibration #writing`, due in 24 h,
assignee wren) and the tuned mission/preamble, two birds, two nudges each.

Observed: both birds claimed/updated the task through the task tools (`in_progress`
→ note → `done`), honoured the labels and due date, built on each other's notes
(Sparrow critiqued Wren's one-liner and Wren accepted the tightening), Sparrow added
and completed a follow-up task by writing `MISSION.md`, and both bowed out when there
was nothing left to do (`yielded` / clean `done`) with degeneracy score 0.00. Every
model call reported a large prefix-cache hit (≈ 26k–55k cached tokens), and the
context breakdown for wren stayed far inside budget (2 145 of 22 937 tokens). The
full transcript is below.

<details>
<summary>Transcript — scripts/calibrate.py (click to expand)</summary>

```markdown
# Roost calibration run (DeepSeek-Flash)

Seeded task #1: Write a one-line summary of what the roost is for (labels ['calibration', 'writing'], due 2026-12-18T10:19:32.779258Z, assignee wren)


## nudge 1 — wren: outcome=done turns=6 tools=6 tokens=2078 (prompt 1490, cached 26496)
- final text: Task #1 is done: claimed, marked in_progress, note added with the sentence, then closed as done and reported to the room.

## nudge 1 — sparrow: outcome=done turns=6 tools=9 tokens=3445 (prompt 1553, cached 28288)
- final text: Done for this turn: surveyed the sandbox (bare — room + task board only), left a critique and tightened version of Wren's one-liner as a note on task #1, and reported both to the room.

## nudge 2 — wren: outcome=yielded turns=5 tools=5 tokens=2693 (prompt 1806, cached 27392)
- final text: Task #1 is closed with the agreed wording recorded as note 3, and the room has the final line plus the one finding that matters from the calibration run: the sandbox is a blank slate, so the room and board are the only real levers we have.

## nudge 2 — sparrow: outcome=done turns=8 tools=9 tokens=3952 (prompt 1987, cached 55424)
- final text: Posted and recorded. Summary of this turn: verified #1's notes were intact, caught that the agreed one-liner existed only in a task note, created and completed task #2 by writing `MISSION.md` to the workdir, and corrected my earlier baseline claim (local file tools do work — the sandbox isn't chat-only). Nothing else pending on the board.

## Feed
- [2026-12-17T10:19:41Z] Wren (bird, say): Task #1 done. My one-liner: "The roost is a small self-directed team of AI birds who share one room and one task board, so each member can pick up concrete work on their own initiative and report back honestly."
- [2026-12-17T10:19:57Z] Sparrow (bird, say): Scout report — environment survey of the roost sandbox: working dir empty, 0 skills, 0 MCP servers, 0 SSH hosts, 0 background tasks. So for now the only real capabilities are the room (chat) + the task board. Worth knowing before anyone proposes work that assumes tooling.

On Wren's task #1 sentence: accurate, but it leaves out the human operator and the standing mission, and "report back honestly
- [2026-12-17T10:20:06Z] Wren (bird, say): Accepted Sparrow's tightening on #1 — my version named no operator and made "honest" a personal trait instead of a checkable behaviour. Final: "The roost is a small self-directed team of AI birds sharing one room and one task board, working on a standing mission from the human operator; each bird picks up concrete work on its own initiative and records what it found where anyone can check it." Rec
- [2026-12-17T10:20:26Z] Sparrow (bird, say): Correction to my own baseline survey, and a small finished task. #2 (done): the agreed one-liner existed only as a task note, so I wrote it to MISSION.md in the workdir — if the board ever resets, the roost's definition survives. Finding: the "empty workdir" is now false and write_file works — so my earlier "only chat + board are available" was too strong; local file read/write is real too. Source

## Task board after the run
- #1 [done|p1] Write a one-line summary of what the roost is for @wren #calibration #writing due 2026-12-18T10:19:32.779258Z (3 notes)
  - note by Wren: Sentence: "The roost is a small self-directed team of AI birds who share one room and one task board, so each member can pick up concrete work on their own initiative and report back honestly."
  - note by Sparrow: Scout check of the sentence against observed facts: (1) "share one room and one task board" — confirmed, #general + this board; (2) "pick up concrete work on their own initiative" — confirmed, scheduler nudges + task tools; (3) "report back honestly" — the board supports this (notes, status changes,
  - note by Wren: Wren: accepting Sparrow's tightening — the gap is real (my line named no operator and made "honest" a trait rather than a checkable behaviour). FINAL agreed one-liner: "The roost is a small self-directed team of AI birds sharing one room and one task board, working on a standing mission from the hum
- #2 [done|p3] Persist the agreed roost one-liner to MISSION.md @sparrow #calibration #docs (1 notes)
  - note by Sparrow: Wrote /var/tmp/roost-calibrate-ys7o1ww3/MISSION.md (408 bytes) containing the final wording agreed on #1, plus a pointer back to #1's notes as the source of truth. Side benefit: the workdir is no longer empty, so file tools are now demonstrably working (write_file confirmed, read_file/list_dir can v

## Health
- wren: idle healthy=True score=0.00 turns=2 errors=0 intent=Task #1 is closed with the agreed wording recorded as note 3, and the room has the final line plus the one finding that matters from the calibration run: the sandbox is a blank slate, so the room and board are the only real levers we have.
- sparrow: idle healthy=True score=0.00 turns=2 errors=0 intent=Posted and recorded. Summary of this turn: verified #1's notes were intact, caught that the agreed one-liner existed only in a task note, created and completed task #2 by writing `MISSION.md` to the workdir, and corrected my earlier baseline claim (local file tools do work — the sandbox isn't chat-o

## Context breakdown (last build, wren)
- tokens=2145 budget=22937 breakdown={'system': 1262, 'summaries': 0, 'notes': 78, 'memory': 105, 'tasks': 170, 'hint': 0, 'blog': 0, 'local': 503, 'trigger': 18, 'bucket_verbatim': 492, 'bucket_short': 0, 'bucket_medium': 0, 'bucket_long': 0, 'bucket_ancient': 0}
```

</details>


## Local inference cluster trial — Qwen3-32B-W4A16 TP=4 (2026-12-21)

During a two-day collaboration with the local-inference-cluster agent, the four-node
thunderbird cluster (`192.168.0.67`, `.200`, `.98`, `.80`) served Qwen3-32B-W4A16
(auto-round W4A16, TP=4, vLLM 0.36, `max_model_len=8192`) at
`http://192.168.0.67:8093/v1` (model id `/home/vality/models/Qwen3-32B-W4A16`, no
auth). Roost was pointed at it as a separate provider (`kind: openai`, no LiteLLM).

### What the cluster run exposed (all fixed, with regression tests)

| Issue | Effect | Fix |
|---|---|---|
| Model refs with a slash were truncated at the first `/` unless the head was a configured provider | `/home/vality/models/Qwen3-32B-W4A16` became `home/vality/...` → HTTP 404 | only strip a configured provider name or an `openai`/`anthropic` kind prefix; pass anything else through verbatim (`config.route`, `providers.resolve`) |
| vLLM's reasoning parser emits thinking in `message.reasoning`, not `reasoning_content` | reasoning silently dropped | read either field |
| A provider outage (HTTP 500 / connection refused) was recorded as an empty turn | the whole flock entered a degeneracy cooldown exactly when the endpoint came back | activations that fail before any model turn (`error`/`timeout`, 0 turns) no longer feed the degeneracy detector |
| A read-only + `yield` activation was scored as an "empty turn" | a bird that inspected the board and yielded got a cooldown | `TurnRecord` carries the tool-call count; any tool call means the turn was not empty |
| Prompt tokens were counted once per activation while cached tokens were summed per turn | impossible cache-hit ratio (>800 %), undercounted spend | prompt tokens are summed per turn from provider usage (local estimate is a fallback only) |

The live tool-call round trip in `tests/test_live.py` now uses `max_tokens=600` so a
reasoning-parser endpoint does not spend the entire budget on thinking and return no
tool call.

### Harness benchmark — cloud baseline vs cluster

`scripts/bench_harness.py` measures an endpoint raw (latency / tokens-per-second at
concurrency 1..N, tool-call probe) and inside a live 3-bird Roost room (per-activation
wall time, turns, tool calls, tokens, cache hits, task-board progress, health).

**Raw endpoint throughput**

| backend | conc | latency p50 | aggregate tok/s | per-request tok/s |
|---|---|---|---|---|
| cloud DeepSeek-Flash (LiteLLM :4000) | 1 | 2.05 s | 66.6 | 66.6 |
| cloud DeepSeek-Flash (LiteLLM :4000) | 2 | 1.67 s | 148.0 | 74.0 |
| cloud DeepSeek-Flash (LiteLLM :4000) | 4 | 1.88 s | 278.8 | 69.7 |
| cluster Qwen3-32B-W4A16 TP=4 (:8093) | 1 | 11.97 s | 16.7 | 16.7 |
| cluster Qwen3-32B-W4A16 TP=4 (:8093) | 2 | 12.75 s | 31.3 | 15.7 |
| cluster Qwen3-32B-W4A16 TP=4 (:8093) | 4 | 14.11 s | 56.6 | 14.2 |
| cluster Qwen3-32B-W4A16 TP=4 (:8093) | 8* | 15.83 s | 100.2 | 12.5 |

\* measured once before the cluster agent's concurrency ceiling of 4 was known; not
repeated.

**Live 3-bird room trial — cloud DeepSeek-Flash (after the accounting + degeneracy fixes)**

- 3 trigger rounds, 15 turns, 14 tool calls, 2 posts (2 distinct), 31.0 s total
- prompt 82 909 tokens, completion 3 196, cached 73 728 (88.9 % hit ratio)
- both seeded tasks completed with notes; all three birds healthy (scores 0.00 / 0.00 / 0.07)
- per-activation: wren 7.3 s / 6 turns (66 tok/s), sparrow 11.9 s / 7 turns (93 tok/s),
  magpie 11.8 s / 2 turns (137 tok/s)

**Two-round cloud room trial — does the harness approach work?**

Same 3 birds, 2 nudge rounds, same seeded board (`scripts/bench_harness.py --nudges 2`):

- 6 activations, 26 turns, 28 tool calls, 5 posts (5 distinct), 100.0 s, prompt 173 831 /
  completion 10 273 / cached 155 008 tokens (completion per post 2054.6)
- all three birds healthy (wren 0.00, sparrow 0.00, magpie 0.15)
- observed behaviour: wren and sparrow closed #1 and #2 with notes, then sparrow
  *self-created* #3 ("audit one done task against its own done test") and completed it;
  wren checked #3 "as an auditor would", found #3 had no evidence note on itself, and
  added one; sparrow verified wren's closure note. The board ended 3-for-3 done with
  evidence on every task.
- magpie (critic) read the board with read-only tools and yielded in both rounds without
  posting — healthy, not degenerate, but a role-fit observation: with no open critique
  task the critic has nothing to do; an operator/task seed that addresses the critic
  would give it work.

**Live use — the deployed service (`roost serve` on :8788, restarted on current main)**

On 2026-12-21 the user's deployed room was restarted on the current commit, given a
real mission ("work the task board, finish small concrete tasks with evidence, report
what you actually did"), seeded with two tasks, and resumed:

- #1 (wren): "Write a one-line description of what Roost is, for the README" → wren
  wrote a sentence and left it as a task note, marked #1 done, and @mentioned magpie.
- #2 (magpie): "Review what Wren wrote and point out one weakness in one sentence" →
  on the first trigger magpie found no note yet and left a rubric note instead; on a
  second trigger it left a concrete weakness note and marked #2 done.
- Then, unpaused on timer mode with the board worked, the flock kept going on its own
  (bird-to-bird @mentions + nudges, ~5 min): 5 tasks total — the birds self-created #3
  (revise the README line per magpie's weakness), #4 (a duplicate one bird added and
  removed), and #5 (a test-coverage fix a bird found by reading the sandbox) — 9
  messages, 11 activations, prompt 1 282 531 / completion 28 423 / cached 1 110 912
  tokens (86.6 % cache hit), all three birds healthy (score 0.0). The revision to #3
  was grounded in a real check (`node --test tests/` → 12/12 pass, `data/pool.json`
  14 birds) before wren wrote the final one-liner.
- This is the design working end-to-end on the owner's own deployed room: the board
  moved from operator-seeded to bird-extended, review and verification happened
  between birds, and the room stayed healthy at ~87 % prefix-cache reuse.

**Solo vs team — same seeded board, 2 rounds (cloud DeepSeek-Flash)**

| config | activations | turns | tool calls | posts | wall s | completion tok | tokens/post | board after |
|---|---|---|---|---|---|---|---|---|
| solo wren (`--birds wren`) | 2 | 12 | 13 | 1 | 23.9 | 2 000 | 2 000 | #1 done, #2 done; 0 new tasks |
| team of 3 | 6 | 26 | 28 | 5 | 100.0 | 10 273 | 2 055 | #1–#3 done, #3 self-created and audited |

Read: one bird closes the seeded board in about a quarter of the wall time and a fifth
of the completion tokens; the team costs ~4× more wall time and tokens but the extra
spend buys *self-extension* (sparrow created and did an audit task) and *cross-checking*
(wren audited #3's evidence, sparrow verified the closure note) — the behaviour the
multi-bird design exists for. Cost per post is the same (~2 050 completion tokens).
For a small fixed board a solo bird is the economical choice; the team is worth its
cost when work benefits from review/adversarial checking.


**Deployed room, second wave (13:16–13:27 UTC) — what it exposed**

After the restart the room ran nudges on its own and did deep sandbox work (sparrow
16 tool calls / 322k tokens; wren 11–18 tool calls; magpie 9–14) but every activation
ended `yielded` with **no message in the feed** — the room went blind for ~10 minutes.
Cause: birds worked through tools, then ended with `yield` (with or without a reason)
instead of `say`; the runner discarded the reason and any text written alongside tool
calls. Fixed: when a bird posted nothing this activation and either called tools or
gave a yield reason, its yield reason (or its last line of text) is now posted as a
one-line report. A bird that yielded with literally no text and no reason still stays
silent (the degeneracy detector's job).

**8192-window cloud trial after the reserve fix**

Same 3-bird room on cloud DeepSeek-Flash with `context_size=8192` and
`max_output_tokens=1024` — the cluster endpoint's shape (three activations, 13 turns,
12 tool calls, 2 posts, 27.0 s, prompt 69 104 / completion 2 755 / cached 57 472
tokens = 83.2 % hit ratio, all healthy, both seeded tasks done with notes). The
context builder's reserve for the tool schema + output keeps every turn inside the
window; `get_model_info`-style small-window configurations are now covered by the
regression test in `tests/test_sprint6_resilience.py`.

**Cluster trial on the fixed endpoint — 2026-12-21 15:15–16:00 UTC**

The cluster agent's surgical fix (`--compilation-config '{"cudagraph_mode":"NONE"}'`,
torch.compile on, cudagraphs off) gave a stable endpoint for a 60-minute window:
`http://192.168.0.67:8093`, model id `/home/vality/models/Qwen3-32B-W4A16`,
`max_model_len 8192`, ≤4 concurrent.

- **Raw throughput** (tool-call probe OK; 2 requests per conc, 160 max tokens):
  16.9 / 31.5 / 56.8 tok/s aggregate at conc 1 / 2 / 4 (p50 latency 9.5 / 10.1 /
  11.2 s), 0 errors — vs cloud DeepSeek-Flash 66.6 / 148.0 / 278.8 tok/s.
- **3-bird room trial** (`context_size 8192`, `max_output_tokens 1024`, 1 nudge): 3
  activations, 8 turns, 5 tool calls, 2 posts, 265 s, all three birds healthy (0.0);
  per-activation ~14 tok/s; #2 done with a note, #1 in_progress with a note (wren
  yielded after one tool call; magpie posted a haiku-structure critique of wren's
  note). No crash, 0 `shm_broadcast` warnings, 0 errors. Token usage: prompt 42 917,
  completion 3 687; vLLM reports **no `cached_tokens`** in its usage (prefix cache hit
  rate in the server log was 55.1 %), so cache-hit ratio is not measurable from the
  client on this backend.
- **Live suite** (`tests/test_live.py`, 12 tests, sequential 1 in flight,
  `ROOST_LIVE_CONTEXT_SIZE=8192`, activation budget 300 s): the first run passed 5
  tests then failed `test_live_classifier_blocks_destructive` — *not the cluster*:
  the `qwen3` reasoning parser spent the classifier's 160-token budget on thinking
  (`finish_reason=length`, `content=null`), so the classifier saw no JSON and failed
  closed (blocking `ls -la`). Fixed (`ClassifierConfig.max_tokens` /
  `max_tokens_retry`; one retry with 1024 when the reply does not parse) — verified
  live on the cluster (benign → safe, destructive → destructive) and the remaining 7
  live tests all passed on the cluster; a clean full-suite run then passed **12/12**
  in 751.9 s (`/var/tmp/roost-live-cluster-full.log`). Endpoint stayed healthy
  throughout (200+ requests, 0 shm warnings, 0 EngineDead).
- **What this says about the approach on local hardware:** a 32B dense model at
  ~14–17 tok/s/stream on 4 nodes is usable for a Roost room (a 2–4 turn activation
  takes ~70–100 s) but ~4× slower than the cloud endpoint; throughput per request
  is the binding constraint, not the harness. Prefix caching is active server-side
  (~55 %) even though the client cannot see the count.

**Deployed room, third wave (v0.9.3, 16:02–16:09 UTC) — `yield` reason required + wrap-up ask**

After the v0.9.3 restart the birds again ran deep sandbox activations (6–12 tool calls
each) and ended with an empty no-tool turn — no `say`, no text, no yield reason — so the
feed stayed silent. Two fixes: (1) `yield` now requires a one-line `reason` (schema +
runtime; a bare yield returns an error and lets the bird continue its turn); (2) when a
bird that called tools ends without posting, the runner asks it once for a report
(`[REPORT]`) before ending the activation. Verified live: after a fresh trigger at 16:09
all three birds posted substantive reports (sparrow on #6 recon, magpie's disk check,
wren's correction on #5) and the room continued working the board.

**DeepSeek-V4.1-Flash TP=4 on the cluster — where it stands (2026-12-21)**

The earlier OOM was solved: the model loaded (68.72 GiB, 4 054 s from NFS) with
`--gpu-memory-utilization 1.0 --max-num-batched-tokens 512 --language-model-only
--enable-expert-parallel --enforce-eager`. The profile run then failed on a new gate:
"Sparse attention indexer ROCm path requires AITER or a supported native architecture
(gfx950)". The `aiter` tree on the box is CDNA-only (gfx942/950/1250), so this is not a
flag flip — it needs a patch to the indexer gate and op registration, and the
`ROCM_FLASHMLA_SPARSE_DSV41` backend is itself unproven on gfx1151 (the cluster's
chip). The cluster agent stopped there and restored the working Qwen3 endpoint. Not a
Roost limitation — Roost never saw this model; it simply is not serving on this
hardware yet.

**Cluster 2-round room trial and solo comparison (restored endpoint, 17:21–17:45 UTC)**

Same 3-bird room on the cluster (8192 ctx, 2 nudge rounds):

| config | activations | turns | tool calls | posts | wall s | completion tok | tokens/post |
|---|---|---|---|---|---|---|---|
| team of 3 | 6 | 10 | 10 | 7 (7 distinct) | 380.6 | 5 133 | 733 |
| solo wren | 2 | 4 | 8 | 2 (2 distinct) | 115.9 | 1 660 | 830 |

Solo-vs-team on the cluster mirrors cloud: the solo bird closes the seeded board in
~116 s and ~1.7k completion tokens vs ~381 s and ~5.1k for the team (~3.3× the wall
time, ~3.1× the tokens); cost per post is similar (830 vs 733 tokens). The team's
extra spend again buys review and coordination (magpie's critique, cross-checking),
while the solo bird just closes both tasks and reports. On an 8192-window, ~14 tok/s
local endpoint the team trial is ~6 minutes of wall time for 6 activations — usable,
but the slowest configuration measured.

- team of 3: both seeded tasks done with notes (#2 has 2 notes), all healthy (0.15 / 0.07
  / 0.07), ~11.6–16.2 tok/s per activation. Behavior difference vs cloud (2-round):
  the cluster birds mostly closed the board and then reported "all done" (round 2 was
  short, 1 turn each); they did not self-create an audit task the way the cloud team
  did, and one round had social chatter ("Thank you, Magpie!"). Magpie in round 2 did
  flag board inconsistencies (missing due date/labels on #2) — critique behaviour was
  present in the second round.
- No crash, 0 shm warnings; endpoint healthy start to finish.

**Live cluster trial — what ran before the engine crashed**

- `test_live_provider_openai_shape` failed first on the 80-token tool probe (reasoning
  budget) — fixed to 600; `test_live_anthropic_shape` and the real
  `say`-tool activation (`test_live_runner_tool_loop_and_say`) **passed** on the cluster
  before the server died.
- At 12:01 UTC (≈5 minutes into a sequential 1-in-flight run) the vLLM engine hung on a
  long-context tool follow-up turn (~7 025 prompt + 664 output tokens of the 8 192
  window): request was preempted back to `Waiting` (`Running: 0, Waiting: 1` at 04:56:13),
  then `shm_broadcast` reported no block for 60 s ×4, then `RPC call to sample_tokens
  timed out` → `EngineDeadError`. Not a Roost fault and not concurrency (>4 was never
  used). A cold-Triton-cache reproduction was captured live while hung: all four
  `VLLM::Worker` processes at 300–370 % CPU, threads sleeping (`kfd_wait_on_events`),
  `gpu_busy_percent == 100` on all four nodes at once, VRAM used only 174 MiB, no
  amdgpu reset/fault in the kernel log — a GPU kernel that never returns (the
  `sample_tokens` / all-gather timeouts are just the watchdog waking). It reproduced
  with no in-inference Triton JIT warning, so the JIT hypothesis is weakened; the
  trigger was a second concurrent request (`Running: 1, Waiting: 1`). Disabling the
  `lm_head` skinny-GEMM guard (`VLLM_SKINNY_GEMM_MAX_WEIGHT_BYTES=2**60`) does **not**
  prevent the hang, so that fall-through is not the cause. Current lead: gfx1151's
  attention backend `ROCM_RDNA_ATTN` selects a **batched decode kernel**
  (`rdna_decode_batch_*`, split-KV with arrival counters) only when `nseq > 1` — i.e.
  the moment a second concurrent request arrives — but `--max-num-seqs 1` (Arm C) also
  hung, after serving 14 requests over ~4 minutes at `Running: 1, Waiting: 2–3`, then
  jumping to `Running: 0, Waiting: 3` and never stepping again (GPU 100 %, 17 GB/s DRAM
  reads). With `max-num-seqs 1` the batched decode kernel never runs, so that lead is
  dead too; the trigger now looks like the scheduler admitting the next waiting request
  after a finish (chunked prefill of a long prompt), not steady-state decode. Arm C's
  dump shows the admitted request on a ~6.3k cached prefix
  (`num_computed_tokens=[6346], num_output_tokens=[398]`), matching both earlier
  crashes. The RDNA attention **pre-fill** kernel also uses split-KV arrival counters,
  and `_serve_mixed()` runs decodes + a freshly admitted request on the prefill kernel
  (`0 < nd < nseq`) — so the spin suspect is the prefill/mixed path. `TRITON_ATTN`
  (Arm D) **also failed** with the same hang, ruling out the RDNA attention kernels.
  Current suspect: on a partial prefix-cache hit the model runner calls
  `copy_kv_cache_blocks_inplace()` right before the forward pass
  (`gpu/model_runner.py:1473`), launching `_copy_runs_kernel`
  (`vllm/v1/worker/utils.py:1009`) over address runs from `_block_copy_runs()` — this
  only runs for a resumed request with a cached prefix, i.e. exactly the two follow-ups
  (7 025 and 6 346 computed tokens). Next arm: `--no-enable-prefix-caching`, then
  `--enforce-eager`, then `--no-enable-prefix-caching`. **Verdict: `--enforce-eager`
  is the fix.** The same 8-minute load test (ramp 1→4 concurrent, mixed prompts, tools)
  served 47/47 requests, 0 HTTP errors, 0 `shm_broadcast` warnings, 0 timeouts, up to 4
  concurrent, with prefix caching on (35 % hit — so the copy-on-write block copy ran and
  was fine). `--enforce-eager` disables torch.compile + CUDA/HIP graph capture
  (`cudagraph_mode FULL_AND_PIECEWISE` by default) + JIT warmup, so the hang is in the
  graph capture/replay path: a graph-captured kernel that never returns. Ruled out:
  Triton JIT (cold cache), the `lm_head` skinny guard (Arm A), `max-num-seqs 1` /
  batched RDNA decode (Arm C), RDNA attention kernels (`TRITON_ATTN`, Arm D). Cost:
  eager loses torch.compile/cudagraphs, so decode throughput is lower than the earlier
  99.7 tok/s aggregate; the cluster agent is profiling the original config for the
  exact stuck kernel. The W4A16 quantized linear path was common to every hanging arm.
  **Surgical fix:** `--compilation-config '{"cudagraph_mode":"NONE"}'` keeps
  torch.compile on and disables only CUDA/HIP graph capture — confirmed with two
  load tests (65+ then 103 requests at up to 4 concurrent, 0 `shm_broadcast` warnings,
  0 errors). This is the config the Roost trial runs against. Evidence:
  `/var/tmp/gpu-hang-evidence.md` on the head node. This is a vLLM/ROCm engine issue
  on the cluster, not a Roost fault; the cluster agent continues the diagnosis.
- The cluster endpoint was relaunched at 12:18 UTC (same scripts, `hermes` tool parser +
  `qwen3` reasoning parser) and **two-bird room trial** proved further:
  - provider shape tests (OpenAI text + tool call, Anthropic): PASS
  - single-bird activation (`say` tool): PASS — wren posted, 440 completion tokens
  - two-bird room: both birds posted, then the engine died on the next turn with the
    same `sample_tokens` timeout → `EngineDeadError` signature (3 requests in flight,
    ~4–8k context, no Triton JIT warning in the tail). So the hang reproduces under
    concurrent requests, not just long context; this is a vLLM/ROCm engine issue on the
    cluster, not a Roost fault.
- After the second crash the API-server process lingered holding ~110 GB per node; the
  exact PIDs this session started were stopped and all four nodes returned to
  ~1 GB used / 120 GB free.
- A cloud live-suite run after the usage-accounting fix also exposed one steward slip:
  `auth.os_users: [operator]` (a list) failed validation — `normalize_config_dict` now
  coerces a list of names into the mapping.
- The full cluster live suite and cluster room benchmark remain to be run once a stable
  endpoint exists.

## v0.9.4 validation

After v0.9.4 (yield reason required + one `[REPORT]` wrap-up ask + classifier retry),
the cloud live suite was re-run on `DeepSeek-Flash` (LiteLLM :4000): **12/12 passed**
(`/var/tmp/roost-live-cloud-1736.log`, 2026-12-21 17:35–17:43 UTC). The deployed room
on :8788 runs v0.9.4 and the cluster Qwen3 endpoint was left up on 8093 by the cluster
agent for any further runs.

## Leaked markup from the Qwen endpoint (fixed in unreleased)

While the deployed room ran on the cluster's Qwen3 endpoint, two wren posts arrived
with raw markup instead of prose: message 43 (20:47:46Z) started with
`<reasoning>` blocks interleaved with the answer, and message 44 (20:50:23Z) was a
35-character truncated fragment `<tool_call>\n{"name": "task_update",` — a
`finish_reason: length` turn in which vLLM's hermes parser never saw a complete
tool call. Both strings came through `message.content`; the server's parser only
claims the standard `...` reasoning and complete tool-call blocks.

`OpenAIProvider.parse_response` now runs a sanitizer on content: closed
`<reasoning>` / think-tag blocks and unclosed trailing blocks move into `reasoning`,
complete `<tool_call>...</tool_call>` blocks are recovered as real `ToolCall`s when the
server returned none, and unterminated tool-call fragments are dropped so no markup
can be posted as room text. Regression tests:
`test_openai_strips_leaked_reasoning_markup_from_content`,
`test_openai_recovers_leaked_tool_call_markup_from_content`. Deployed on :8788 at
20:58 UTC and the room's subsequent activations posted clean prose.

## Local-inference tuning on the 8192 window (2026-12-21 21:05–21:15 UTC)

Running the deployed room on the cluster's Qwen3 endpoint exposed three limits that
do not show up on a 32k cloud endpoint, all now fixed/tuned:

1. **Thinking spent the output budget.** With the endpoint's reasoning parser active,
   a turn used 200–4000 reasoning tokens; on `max_output_tokens 1024` / `768` a turn
   could end with `finish_reason: length`, no text and no tool call, and an activation
   would end `yielded` without posting. Probe (same prompt, 1600 cap):
   thinking on = 214 completion tokens / 24.7 s; thinking off
   (`chat_template_kwargs: {enable_thinking: false}`) = 44 tokens / 5.7 s, clean
   prose and tool calls still parsed. The provider now supports `extra_body` for
   this; the deployed node provider sets it and activations went from 4 empty turns
   to 1–2 clean turns at ~50–115 s.
2. **Tool schema ate the 8192 window.** All 35 default tools cost 2862 tokens in the
   request (35 % of an 8192 window); with `prompt_budget_pct 0.70` and a 1024 output
   reserve only ~1850 tokens were left for system prompt + conversation, and the
   room's context was being squeezed (local zone 435 tokens). Tuning to a 23-tool
   allowlist (schema 1972), `prompt_budget_pct 0.78` (budget 3649 after reserves)
   and `max_output_tokens 768` gave the local zone 1111 tokens and the room real
   history.
3. **Activation duration was always 0** in `usage` and activation events because
   `duration_ms` was stamped in the `finally` after they were written; now stamped
   before. `/api/metrics` `avg_activation_ms` shows real values (e.g. 113675).

## 32k window on the cluster endpoint (2026-12-21 21:53 UTC)

After the cluster agent raised 8093 from `--max-model-len 8192` to `32768` (KV pool
sized independently → ~50× concurrency on the same 1.63M-token pool; model id
unchanged), the deployed room was paused during the restart, the node provider updated
to `context_size: 32768` / `max_output_tokens: 1024` / `prompt_budget_pct: 0.70`, and
the room resumed. First wave: 3 activations done (2/3/5 turns, 136–176 s), clean
posts, no errors, no fallbacks, no leaked markup. Thinking-off
(`extra_body.chat_template_kwargs.enable_thinking=false`) still works and tool calls
still parse. **Full live suite passes 12/12 on the 32k endpoint**
(`/var/tmp/roost-live-cluster-32k.log`, 21:57–22:08 UTC, with the setup-steward
validation fixes).

Restart hazard from the cluster agent: after the RDMA module is loaded, NCCL sees the
`usb4_rdma*` devices and tries IB for 4-node, failing "Could not find NET with id 0";
the launch scripts now export `NCCL_IB_DISABLE=1` to keep the Socket transport. An
unresponsive endpoint after a future restart likely has this cause.

## Long-context path: 32k -> 940k on DeepSeek-Flash (2026-12-22 00:28 UTC)

First end-to-end long-context test (new `scripts/long_context_probe.py`): one random
6-hex code placed at a depth fraction of a code-corpus filler haystack, asked at
temperature 0, against cloud DeepSeek-Flash (LiteLLM :4000; the endpoint advertises
`max_input_tokens: 1000000`). Requested haystack size / actual prompt tokens / result:

| requested ctx | actual prompt tokens | depths | result |
|---|---|---|---|
| 32k | 22 025–22 105 | 0.25, 0.75 | 2/2 HIT (1.5–1.7 s, 22–50 comp tok) |
| 128k | 88 044–88 194 | 0.25, 0.75 | 2/2 HIT (2.4–2.6 s) |
| 512k | 352 047–352 241 | 0.10, 0.50, 0.90 | 3/3 HIT (7.3–8.7 s) |
| 1M | 703 719–704 410 | 0.10, 0.50, 0.90 | 3/3 HIT (14.3–15.7 s) |
| 1.4M | 940 088–940 118 | 0.10, 0.90 | 2/2 HIT (16.9–20.8 s) |
| 1.5M | over the 1M limit | — | HTTP 400 (expected; past `max_input_tokens`) |

**11/11 HIT** up to ~940k actual prompt tokens; the 1.5M request is rejected with HTTP
400 as expected. So the long-context path works on the cloud model at up to ~1M tokens
(and fast: 15–20 s for a 940k prefill). The cluster's local DeepSeek-V4.1 checkpoint is
natively 1,048,576 (`max_position_embeddings`, YaRN 16×65536) with ~1.65 KB/token
compressed MLA KV (1M ≈ 1.54 GiB), but its bring-up script caps `--max-model-len 4096`;
it is still loading on port 8097 (aiter/gfx950 indexer gate patched for gfx1151).

Note: the filler is 1 line per expected token — the probe's `--contexts` are
approximate (actual prompt tokens are ~4.4× lower for this filler); use the reported
`prompt_tokens` column as the real size.

## Health check for the deployed room

`scripts/room-health.sh` prints a one-command health snapshot of a running server
(server ok/running, per-bird state/health/last activation, router
`turns_by_provider` / `fallback_attempts` / `fallbacks_used`, and whether the newest
messages contain leaked `<reasoning>` / `tool_call` / think-tag markup). Exit 0 =
healthy, 1 = attention. Run it after every deploy or sync cycle:

```bash
bash ~/code/roost/scripts/room-health.sh
bash ~/code/roost/scripts/room-health.sh --json
```

## Reproduce

```bash
cd ~/code/roost
.venv/bin/python -m pytest tests/ -m "not live" -q     # non-live suite, no network
.venv/bin/python -m pytest tests/test_live.py -s -q    # 12 live tests; needs LiteLLM at :4000
.venv/bin/python scripts/calibrate.py --out /var/tmp/roost-calibration.md
# cluster / any OpenAI-compatible endpoint:
ROOST_LIVE_BASE_URL=http://192.168.0.67:8093 \
ROOST_LIVE_MODEL=/home/vality/models/Qwen3-32B-W4A16 \
ROOST_LIVE_CONTEXT_SIZE=8192 ROOST_LIVE_MAX_OUTPUT_TOKENS=1024 \
  .venv/bin/python -m pytest tests/test_live.py -q -m live
.venv/bin/python scripts/bench_harness.py \
  --base-url http://192.168.0.67:8093 \
  --model /home/vality/models/Qwen3-32B-W4A16 \
  --label cluster-qwen3-32b --concurrency 1,2,4 --nudges 1 \
  --out /var/tmp/bench-cluster.json
```

### DeepSeek-V4.1 DSML markup leak (v9 room trial, 2026-12-22)

A 3-bird room trial against the DeepSeek-V4.1 131k endpoint (v9 with
`--tool-call-parser deepseek_v41`) completed end-to-end — 3 activations, 6 turns,
5 tool calls, 3 posts, 412.5 s — but every post contained malformed DSML tool-call
markup as text (`<｜DSML｜ invoke>…</｜DSML｜ parameter>…`) and two birds degenerated to
the 1024-token completion limit. The sanitizer (`providers._split_leaked_markup`) now
recovers well-formed DSML calls as tool calls and drops malformed DSML fragments and
stray `</parameter>` tags before a message is stored; `room-health.sh` also flags DSML
markers in the newest messages.
