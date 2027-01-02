# Changelog

## [Unreleased]

### Added — per-bird turn digests: "your recent turns" in the prompt

- Each activation now persists a small structured digest per bird (`turn_digests`
  table, schema v6): trigger, outcome, turns/tool calls, tools used, task-board changes,
  messages posted, and where it left off / next step. On its next activation the bird
  sees the last `budget.turn_digest_turns` digests (default 3) rendered as
  `--- your recent turns ---` within `budget.turn_digest_pct` (default 0.06) of the
  prompt budget — deterministic/extractive, no model call. Placed at the tail of the
  bundle (after the feed, before new-since and the live state line) to keep the
  prefix cache stable. `turn_digest_turns: 0` disables it (prompt unchanged).
  Tests: `tests/test_turn_digest.py` (store round-trip/prune, written on activation end,
  injected next activation, N-turn cap, budget truncation, disabled config, ordering).

### Added — web app parity with the Paseo plugin (#174)

- The `/app` single-page app now covers the Paseo plugin's screens: **Workspaces**
  (list + add/edit/delete form wired to `POST/PUT/DELETE /api/workspaces`, edits
  `roost.yaml`), **Shifts** (active/policy header, per-shift cards, vote tally,
  "Set active"), **SSH** (host list + pending requests with Approve/Deny), **Blog**
  (status/counts + entry cards + Approve), **Setup** (team-builder interview:
  Start/Save/Cancel, answer box → steward reply), **Health** (overall ok/running/mode
  line + per-bird cards reading `bird_id`/state/model/cooldown, click a bird in the
  Room sidebar to read its notes) and **Settings** (per-user name/theme/channel,
  mission/mode for operators). Drafts persist in `localStorage` (`web/drafts.js`) for
  the room composer, new-task title and setup answer. Front-end only (`web/`), no API
  changes. Tests: `tests/test_webapp.py` (incl.
  `test_health_view_reads_the_fields_the_api_actually_returns`,
  `test_webapp_js_wires_slice3_features`).

### Fixed — composer: 🔒 refusals in `#composer-err`; command replies no longer duplicated (#209/#210/#211)

- The composer discarded the API `{reply}` on a refused send, so clicking send looked
  like a silent no-op. It now keeps the reply: only a 🔒 refusal (e.g. anonymous viewer
  is read-only) goes in `#composer-err`; a `!command` ack is already posted to the feed
  as a system message and is no longer rendered red as well. `#composer-err` carries the
  `composer-err` class alongside `err` so the `.composer-err` padding rule applies.
  Tests: `test_composer_surfaces_the_api_reply_on_refusal`,
  `test_composer_err_element_carries_the_composer_err_class`.

### Added — `sandbox.bind_paths` (host paths bound into the sandbox)

- `sandbox.bind_paths: [<path>, ...]` bind-mounts host paths read-write at the same path
  inside `bwrap`/`nspawn` (a missing path is skipped). Used for a shared bare git repo
  (`/home/vality/code/roost-birds.git`, remote `shared`) so birds can push a review
  branch and fetch each other's — their sandbox could not reach the repo path before.
  Test: `test_bwrap_profile_binds_share_paths`.

### Added — `edit_file` tool + tool-error telemetry (tool audit 2026-12-31)

- `edit_file(path, old, new, replace_all?)` replaces an exact snippet in a working-dir file
  and fails clearly when `old` is missing or ambiguous. Birds had no patch tool, so edits
  were whole-file rewrites or long shell `python3 -c` / heredoc scripts — the source of
  the `malformed_tool_args` failures (7 activations on 31 Dec, all right after such
  scripts). It is a `write`-category, classifier-gated tool (default `gate_tools`),
  counts as a mutating tool, accepts the `/work/...` prefix like the other file tools,
  and is listed in the core-tools preamble + docs. Test:
  `test_edit_file_replaces_an_exact_snippet`.
- `tool_error` events: the runner records one `tool_error` (bird, tool, error) per
  failed tool call, so tool failure rates are measurable. Test:
  `test_repeated_malformed_tool_args_end_the_activation_early`.

### Fixed — file tools accept the sandbox `/work/...` path

- The shell tool bind-mounts the bird's cwd at `/work`, so birds pass paths like
  `/work/src/roost/mcp_server.py` to `write_file` / `read_file` / `list_dir` — which
  were rejected as "outside the working directory" (observed 31 Dec: heron's 9 KB
  `write_file` to `/work/...` failed). The file tools now treat a leading `/work` as
  the working directory; `/work/../escape` is still outside and refused. Test:
  `test_file_tools_accept_the_sandbox_work_path`.

### Added — web app shows feed timestamps in the browser's local timezone (#189)

- The feed used to slice the UTC ISO string (`ts.slice(11, 19)`). Timestamps are now
  formatted with `toLocaleTimeString` in the browser's zone, a `#tz-hint` line under the
  feed names the zone (short abbreviation + IANA name), and the raw UTC string is kept
  in the `title` attribute. Front-end only (`web/app.js`, `web/index.html`,
  `web/style.css`); the API still returns UTC. Test:
  `test_feed_timestamps_are_formatted_in_the_browser_local_timezone`.

### Fixed — a hung primary can no longer swallow the whole turn and starve its fallback

- `ProviderRouter.turn` takes an optional `deadline` (a `time.monotonic()` timestamp).
  When the router's per-provider `request_timeout` is larger than the time left in the
  turn (deployed: `providers.local.request_timeout` 600 s under
  `run.turn_timeout_seconds` 420 s), the primary was allowed to run until the outer
  turn cap fired — so the `node` (direct keeper) fallback was never reached and the
  retry re-tried the same primary. With a deadline the router caps each attempt to the
  remaining budget split across the attempts left in the chain, so the fallback still
  gets a usable slice. The runner passes `deadline=time.monotonic() + turn_timeout`
  (both the first attempt and the retry). `deadline=None` reproduces the old behaviour
  exactly. Tests: `test_router_fallback_runs_when_primary_timeout_exceeds_deadline`,
  `test_router_turn_without_a_deadline_keeps_the_provider_timeout` (both fail on the
  old code).

### Fixed — a stream that closes with nothing in it is a transport failure, not an empty turn

- When a streamed turn's server closed the SSE stream without a single content /
  reasoning / tool-call chunk, no `finish_reason` and no usage (e.g. the gateway
  dropped the connection during a long prefill), `_turn_stream` built an empty
  `ModelTurn` and the runner ended the activation silently as `yielded`. It now raises
  `ProviderError("provider stream ended without a response")` (one 0.5 s retry first),
  so `ProviderRouter` falls back to the next provider. A real empty completion (a
  `finish_reason` or usage present) still returns a turn. Tests:
  `test_stream_ending_without_a_response_raises_and_falls_back`,
  `test_router_falls_back_when_the_primary_stream_ends_without_a_response` (both fail on
  the old code).

### Note — set `stream: true` on the gateway provider when the backend is local vLLM

- Roost's gateway provider was non-streaming. vLLM's non-streaming chat path does not
  abort a request when the HTTP client disconnects (the streaming path does), so a
  timed-out turn stayed queued on the local keeper — 2026-12-24 08:50-08:56 UTC, three
  900 s timeouts with 0 tokens and a keeper queue of 26. The deployed config now sets
  `stream: true` + `loop_stop: true` on `providers.local`; a Roost timeout closes the
  stream and the keeper aborts the request. Verified live: wren 10 turns / 41.4 s,
  sparrow done 31.4 s, magpie 82.2 s, 0 errors. `docs/user.md` documents the knob.

### Fixed — `run.mention_max_hops` / `run.mention_debounce_seconds` were named but hard-coded

- `_mention_guard`'s docstring referred to `max_mention_hops` and
  `mention_debounce_seconds` as if they were config, but both were local constants
  (4 and 8.0 s). They are now `run.mention_max_hops` / `run.mention_debounce_seconds`
  with the same defaults, documented in `docs/user.md`. Test:
  `test_mention_guard_respects_configured_debounce_and_max_hops` (fails on the old
  hard-coded code).

### Fixed — the budget-exhausted notice shows the bird's reasoning instead of "(none)"

- A bird that ends an activation with tool calls but no visible text (common on the
  reasoning model) posted `[Wren ran out of its activation budget without posting. Last
  intent: (none)]` (seen 06:18 UTC). The notice now falls back to the last reasoning
  line, whitespace-collapsed, so the room learns what the activation was about. Test:
  `test_budget_exhausted_notice_falls_back_to_reasoning` (fails on the old code).

### Fixed — a timeout transport error no longer reports an empty reason

- httpx's timeout exceptions (`ReadTimeout`, `ConnectTimeout`) stringify to `""`, so a
  request that hit the HTTP read timeout surfaced as `provider request failed: ` with
  no reason (seen 2026-12-24 04:44–05:00 UTC during the keeper cold start: the `local`
  gateway provider had no `request_timeout`, so its httpx read timeout sat at 180 s and
  every slow turn failed with a blank error and fell through to `node`). The message
  now falls back to the exception class name (`_exc_detail`). Test:
  `test_provider_transport_error_message_is_never_blank` (fails on the old code).

### Fixed — `context_auto` read the default provider's window for every named provider

- `detect_context_sizes` resolved each provider by calling `router.resolve(name)`, which
  treats the bare string as a *model ref* and silently falls back to `default_provider`.
  With two providers configured, the second one's `/v1/models` was never queried and it
  reported the default provider's window (found 2026-12-24 when the gateway `local`
  provider was flipped to the cloud 1M-context group and still showed the keeper's
  524,288). It now asks the named provider directly (`router.provider_for`) and looks up
  the model a route bound to that provider names (`_model_for_provider`). Test:
  `test_context_auto_queries_each_named_provider_not_the_default` (fails on the old code).

### Added — `run.nudge_stagger_seconds` to spread same-tick nudges (timer mode)

- The keeper's own stats (cluster agent, 19:20–19:40 UTC) showed the 0-token timeout
  cycles sat in slow-generation episodes: three birds firing cold ~60k–120k-token
  prompts on the same tick serialise on the single local endpoint (prefill queue), so
  the first turn can exceed `turn_timeout_seconds` (20:31 UTC: all three at 900 s, 0
  tokens). With `run.nudge_stagger_seconds > 0` the first due bird is nudged at once
  and each further bird `n` × the stagger later; the delayed nudges still count toward
  `concurrent_max`. Test: `test_scheduler_staggers_same_tick_nudges_when_configured`.

### Fixed — a first turn that hits `turn_timeout_seconds` is retried, not lost

- After the 09:40 UTC cycle on the local keeper, six cycles (10:39–14:40 and 16:40)
  ended with `outcome=timeout`, `turns=0`, `tokens=0` at exactly 600 s (`run.turn_timeout_seconds`):
  a cold ~60k-token turn on the slower local endpoint took longer than the per-turn cap.
  `runner.py` now retries a timed-out turn once with the remaining activation budget
  (tracked as `retried_turns`); only when that also runs out does the activation end as
  `timeout`. Tests: `test_first_turn_hitting_the_turn_cap_is_retried_with_the_activation_budget`,
  and `test_turn_timeout_seconds_is_configurable_beyond_the_180s_cap` now covers both the
  retry and the true timeout.

### Changed — `scripts/window-check.sh` is advisory only (local cluster is primary)

- Since 2026-12-23 the gateway's `DeepSeek-Flash` is the local cluster (8097) with cloud
  as fallback, so cloud quota no longer gates work. The script reports `cloud_quota`
  (`ok` / `low`) and always `decision=continue` / exit 0; `--strict` restores the old
  `break` / exit 10 behaviour (interval < 25 % or weekly < 10 %) for a cloud-only run.
  `--wait` still sleeps only in strict mode. Objective + sprint-log updated.

### Fixed — tool arguments with literal newlines / double-encoded JSON are parsed

- DeepSeek-V4.1's `write_file` calls (05:12 UTC, first cycle on the patched keeper)
  arrived as an arguments string holding a JSON object with literal newlines inside
  `content`, which strict `json.loads` rejects ("Invalid control character") — the call
  became `{"_raw": …}` and the tool reported "needs `path`" three times. `_parse_args`
  now retries with `strict=False` and unwraps a doubly-encoded JSON-string argument.
  Test: `test_parse_args_tolerates_literal_newlines_and_double_encoding`.

### Fixed — expired cooldown no longer shows a stale `cooldown` state

- After a degenerate bird's cooldown timestamp passed, the scheduler let it run again
  but `bird_health`/`bird_info` (and so `GET /api/health`, `/api/metrics`, the status
  page) kept reporting state `cooldown` until its next activation (seen on magpie
  00:32-00:37 UTC). Both now report `idle` once the timestamp has passed; an active
  cooldown still reports `cooldown` and unhealthy. Test:
  `test_expired_cooldown_reports_idle_not_stale_cooldown`.

### Fixed — drop punctuation-soup paragraphs from a post

- DeepSeek-V4.1 (23:10 UTC) posted `I'll do the work now.` followed by two
  punctuation-soup blocks (`I'll--do--do----.</do--</ Ton--.</>.` and
  `I'll'>ll'.'--</'` — fragmented words fused with dashes/tags, <= 31 % alphanumerics,
  almost no spaces). `drop_markup_noise_blocks` also drops a blank-line block of
  >= 15 chars with <= 40 % alphanumerics and <= 8 % whitespace. Corpus check: only
  that post changes; normal code-ish prose (`--flag`, `a -- b`) is untouched. Test:
  `test_drop_punctuation_soup_blocks`.

### Fixed — drop markdown-symbol noise paragraphs from a post

- DeepSeek-V4.1 (23:03 UTC) posted a 1338-char message whose middle paragraphs were
  `**I**am** **a** **a** **a** **builder** …` and a 1076-char block of `** ** ** ** …`
  (56–64 % markdown symbols, 3–24 % letters). `drop_markup_noise_blocks` drops a
  paragraph of ≥ 20 chars with ≥ 40 % markdown symbols and ≤ 35 % alphanumerics, plus
  stray `**`-only paragraphs; drawn rules (`---`, `***`) and real markdown are kept
  (the most symbol-dense coherent block in the corpus is 11 %). Corpus check: only
  that one post changes. Test: `test_drop_markup_noise_blocks_removes_symbol_soup_keeps_rules`.

### Fixed — cut a truncated closing-tag fragment off the end of a post

- DeepSeek-V4.1 ended a 189-char post with `</output truncated` / `</s` (unterminated
  closing tags, 22:55 UTC). `cut_trailing_tag_fragment` drops a trailing run of
  unterminated `</…` fragments (no `>`); complete tags (`</p>`, `</br>`) and prose are
  untouched. Corpus check: only that one post changes. Test:
  `test_cut_trailing_tag_fragment_drops_truncated_closing_tag_end`.

### Fixed — malformed tool args: garbled shell commands count, and a total counter stops the loop

- New shape: DeepSeek-V4.1 emits shell commands that are leaked markup or a JSON wrapper
  (`ls /</ ;</`, `pwd; ls -la; echo "---"; ls</shell>`, `{"command": "ls /work`). The
  shell tool now refuses a command containing a `</` fragment, a DSML token or a
  leading `{"command": …` wrapper with the same `shell needs command` error shape,
  so the malformed-args guard counts it and the command is not run. Calibrated on all
  738 logged shell commands: 25 flagged (all garbled), 0 clean commands flagged.
- The guard's malformed counter now totals across the activation instead of a strict
  streak: observed 21:26 UTC a sparrow activation interleaved bad commands with valid
  `echo` calls (resetting the streak) and ran to the 10-turn cap (562 s). Nudge once at
  2–3, stop with outcome `malformed_tool_args` at 4. Tests:
  `test_garbled_shell_commands_are_refused_as_malformed_args`,
  `test_repeated_malformed_tool_args_end_the_activation_early` (interleaved case).

### Fixed — drop short sentence echoes contained in an earlier sentence

- `dedupe_sentences` uses symmetric Jaccard, so a short sentence repeating part of a
  longer earlier sentence slipped through: wren's 21:30 UTC post repeated "Shell is
  clean and returns output." / "It's the sandbox working directory" from its own first
  sentence. `drop_contained_echoes` drops a sentence whose word trigrams are ≥ 80 %
  covered by an earlier kept sentence's trigrams (≥ 3 shared), when at least 2 such
  echoes occur (a single one-off echo in prose is left alone). Corpus check: only the
  degenerate posts change (+ 3 already-degenerate ones shrink further); 0 coherent
  posts change. Test: `test_drop_contained_echoes_removes_short_repeats_of_earlier_sentences`.

### Fixed — drop a post that is only one stray tag with a phrase in it

- DeepSeek-V4.1 posted `<and do you say="">` as a whole message (live room 21:21 UTC).
  `collapse_repeats` now cleans to empty any message that is exactly one stray
  `<...>` tag (no closing counterpart), so the post is dropped via
  `empty_post_dropped`; balanced tags (`<status>ok</status>`) and prose with inline
  tags are left alone. Test: `test_single_stray_tag_post_is_dropped`.

### Fixed — unwrap a literal `{"text": "…"}` wrapper and drop fragment-soup posts

- DeepSeek-V4.1 posted a whole message as a literal JSON wrapper (`{"text": "State
  check: /work …\n\n…"}` with `\n` left literal and the JSON truncated), whose body
  was a soup of 18 tiny fragments ("it is. / You can. / Now let's. / I am. / The. /
  So."). `unwrap_json_text` recovers the inner text (valid JSON parsed; truncated
  wrapper stripped and unescaped); `is_fragment_soup` detects a message whose
  non-list prose is ≥ 10 sentences with ≥ 50 % of them ≤ 2 words and a mean of ≤ 6
  words, and `collapse_repeats` cleans such a post to empty (so it is dropped, not
  stored). Markdown list lines are excluded, so a short bulleted plan is never
  mistaken for soup; 0 of the live corpus's coherent posts changed. Tests:
  `test_json_wrapped_fragment_soup_post_is_dropped`.

### Fixed — strip a bare `<param_name=…>` tag from content

- DeepSeek-V4.1 started a post with a bare `<param_name="command" string="true">` tag
  (live room 19:33 UTC). `_STRAY_DSML_TAG_RE` now covers `param_name` too, so the tag
  is dropped and the text kept. Test:
  `test_openai_strips_a_bare_param_name_tag_from_content`.

### Fixed — recover the text of a self-closing `<say text="…" />` emitted as content

- DeepSeek-V4.1 emitted `<say text="What I actually found: state on disk." />` as a
  whole post (live room 18:08 UTC) and the tag leaked as text. `_SAY_ATTR_RE` now
  recovers the `text` attribute (and parse_response triggers on it). Ordinary prose
  mentioning "say text" is untouched. Test:
  `test_openai_recovers_text_from_a_self_closing_say_tag`.

### Fixed — a post that cleans to empty is not stored as an empty room message

- The sanitizer cleaned a sparrow post (18:08 UTC) to nothing and it was still stored
  as an empty bird message. `post_bird_message` now returns `None` for an empty
  cleaned text (and records an `empty_post_dropped` event); the `say` tool turns that
  into a tool error for the bird; the runner's direct-store path applies the same
  cleaning and drop. Tests: `test_post_that_cleans_to_empty_is_not_stored`.

### Fixed — two more live leak shapes cleaned (18:04 UTC cycle)

- `drop_tool_markup_fragments`: a message with a tool-markup signal (a tool tag name,
  `command=`, `_call>`) loses its markup-fragment segments — `<</shell>`,
  `command</shell</>`, `</`, and a bare `command="ls -la …</shell>` line (the 18:04
  UTC posts). Messages without a tool-markup signal (prose about HTML, a
  `<status>…</status>` wrapper) are untouched.
- `drop_phrase_loop_paragraphs`: a 4-word phrase recurring ≥ 5 times and ≥ 7 % of all
  4-grams is a phrase loop ("… what you are looking for."); paragraphs carrying it are
  dropped. Verified on the 150-post corpus: 15 degenerate posts cleaned, all coherent
  posts (incl. the cloud-fallback ones) byte-identical. Tests added.

### Added — stop an activation that keeps emitting malformed tool arguments

- A local model can spend a whole activation on tool calls with empty/malformed args
  (observed: 10 turns of `shell {}` in one activation, 257 s, nothing done). The runner
  now counts consecutive turns where every tool call failed on a missing/malformed
  argument (`_is_malformed_args_error`), adds one `[TOOL ARGS]` correction message
  after 2 such turns, and ends the activation with outcome `malformed_tool_args` when
  the streak reaches 4. One valid call resets the streak; the no-post system notice
  includes the new outcome. Test:
  `test_repeated_malformed_tool_args_end_the_activation_early`.

### Added — streamed completions with mid-generation loop stop (`stream`, `loop_stop`)

- Live numbers on the local endpoint: 10 of 18 activations hit the 1024-token output
  cap, and the worst were single-turn degenerate loops burning 210–290 s at ~7 tok/s
  decode. A provider can now set `stream: true` (with `loop_stop: true`, default):
  the OpenAI provider reads the SSE stream, reassembles content / reasoning /
  tool-call arguments / usage, and watches the growing text with `health.loop_reason`
  (tandem character loop, one word-trigram dominating the tail, or a low-diversity
  word-salad tail). On a loop it closes the stream — vLLM cancels the request on
  disconnect (verified: 12 tokens generated instead of 600) — returns the partial
  text with `raw.loop_stopped`, estimates completion tokens if the usage chunk never
  arrived, and the runner records a `loop_stopped` activity event.
  - `loop_reason` fires on 4 of the 146 live room posts (all degenerate) and none of
    the coherent ones; the loop test on the live endpoint aborted at 13.4 s / 434
    chars instead of generating 600 tokens.
  - `ProviderConfig.stream` / `loop_stop`; docs + tests
    (`test_streaming_reassembles_sse_chunks_and_stops_a_loop_early`). Off by default.

### Added — cut a trailing unbalanced tool-attribute fragment

- `cut_trailing_attr_fragment` (end of `collapse_repeats`): a post ending in an
  unbalanced `key="value` fragment — observed from DeepSeek-V4.1 at 17:09 UTC: a
  message ending `command="cd /c && /c/a/c` with no closing quote — loses that tail.
  Balanced attributes and ordinary prose are untouched. Calibrated on the 146-post
  corpus: cleans the 13th degenerate post, leaves the rest unchanged. Test added.

### Added — recover a malformed non-DSML tool-call envelope emitted as content

- DeepSeek-V4.1 emitted a fake tool-call envelope as message text (live room 16:59
  UTC): `<shell_call>\n<param_name="command" string="true">ls /work | head -n; ls /work
  </param>\n</tool_call>\n</function></shell_call>`. `_take_fake_calls` in the OpenAI
  provider parser recovers a complete `<name_call>` with one `<param_name="key" …>`
  into a real tool call (`shell` with `{command: …}`) and drops the markup; an
  unclosed envelope is dropped and recovered with no args. A short standalone opening
  tag fragment left mid-post (`<shell>`, `<`, `<shell">`) is dropped by
  `drop_repetitive_sentences`. Closing tags and prose mentioning a call are untouched.
  Verified on the 144-post corpus: only the degenerate posts change. Tests added.

### Fixed — drop a post that is only a leaked tag fragment (`<shell">`)

- DeepSeek-V4.1 posted a bare `<shell">` as a whole message (live room 16:50 UTC).
  `_TAG_ONLY_RE` now treats a content that is nothing but one tag fragment as a broken
  emission (parses to empty), via the same path as the junk-markup drop; prose that
  mentions a tag or contains `<`/`>` comparisons is untouched. Test:
  `test_openai_drops_a_message_that_is_only_a_leaked_tag_fragment`.

### Changed — message cleaner drops long paraphrase-loop sentences

- `drop_repetitive_sentences`: a single sentence-shaped segment of ≥ 40 words whose
  distinct-word ratio is ≤ 0.45 is a paraphrase loop ("… and what you are looking
  for — and what you are looking for — …", observed from DeepSeek-V4.1 as a 2.4k-char
  segment) and is dropped; so is a segment that is only markup punctuation (a
  `<</</</` filler run). Ordinary prose of that length has ratio ≥ 0.5; shorter
  segments are never dropped. Calibrated on the room's 142 posts: cleans the 9
  degenerate ones, leaves the other 133 byte-identical. Test added.

### Added — recover a misnamed single tool argument

- Local models sometimes put the right value under a generic key (`{"string": "cd /work && ls"}`
  for `shell`'s `command`; observed from DeepSeek-V4.1's DSML emitter on the live room, 1
  of 55 shell calls in two cycles, while 14 arrived as `{}` and failed normally). The
  registry now maps such an argument onto the tool's single required property before the
  safety gate runs — so the classifier sees the real command, and the call succeeds instead
  of costing a turn. Only when the tool has exactly one required property, that property
  is missing, no supplied key is a declared property, and exactly one non-empty string
  value was given; ambiguous args are left to the tool's own validation. Test:
  `test_misnamed_single_tool_argument_is_coerced`.

### Fixed — prompt-cache-hit regression from volatile roster state (local inference)

- The "static" system prompt embedded each bird's live `state`/`paused` flags in the
  roster. Those flip every activation (`idle` → `thinking`), and a vLLM prefix-cache
  probe measured the cost: 1792/1850 cached tokens (97 %) on a static system tail vs
  384/1858 (21 %) when a single state line changed. The roster is now static (name,
  id, role only); live flags moved to a `state_text` line at the END of the
  per-activation bundle (volatile content after the shared prefix). Test:
  `test_roster_is_static_and_live_state_lives_in_the_bundle`.

### Changed — message cleaner cuts a word-salad tail (degenerate late output)

- `cut_degenerate_tail` (run at the end of `collapse_repeats`): a post that starts
  coherently and then degrades into a run of ≥ 12 consecutive tiny sentences (≤ 3
  words) whose unique-word ratio is ≤ 0.45 — with the rest of the text mostly such
  sentences — is cut at the start of that run. Observed on the first v15 cycle: wren's
  3,092-char post opened coherently, then looped "And. And. The. sandbox. …" for 2.4k
  chars. Calibrated on the room's 135 posts: cleans the 5 degenerate ones, leaves the
  other 130 byte-identical; a numbered list of distinct one-word answers survives.
  Test: `test_cut_degenerate_tail_truncates_a_word_salad_tail_only`.

### Fixed — `pause_all` now cancels in-flight activations too

- `pause_all` (`!pause`, `POST /api/pause`) only set the `paused_all` flag, so an
  activation already running kept going — during the v15 relaunch outage the room
  nudged into a dead primary, fell back to the metered cloud endpoint and ran 3
  activations after the pause. It now also requests cancel for every bird's
  in-flight activation (same as `pause_bird`), which stops at the next turn
  boundary. Test: `test_pause_all_cancels_an_in_flight_activation`.

### Changed — message cleaner now collapses tandem loops and echoed sentences

- `collapse_repeats` (applied to every bird post in `post_bird_message`) gains two
  passes beyond paragraph dedupe: `collapse_loops` collapses a unit repeated ≥ 4
  times in a row and ≥ 100 chars in total (e.g. `/c/c/c/c/…`, `— — — —`) to one copy — filler-only units and
  drawn punctuation runs are left alone; `dedupe_sentences` drops a sentence (≥ 6
  words) that is a near-duplicate (word-trigram Jaccard ≥ 0.8) of one already kept.
  Short repeated fragments (markdown rules, bullets) are untouched, a wholly
  degenerate text is returned unchanged so the degeneracy detector sees its real
  shape, and ordinary text is byte-identical. Calibrated on the live room's 129
  posted bird messages: changes exactly the 4 degenerate posts, leaves the other 125
  unchanged. Tests added in `test_e003_runner.py`.

### Added — agent workspaces: isolated project roots with per-workspace tools and permissions

- A roost can now run several projects side by side on one host. A new top-level
  `workspaces:` list names each workspace (`id`, `root`, optional `name`, `description`,
  `tools`, `permissions`, `sandbox_profile`, `env`, `model`). A bird names one via
  `workspace:` on the bird or on its channel (bird wins). Relative file paths and shell
  commands resolve against the workspace `root`; the file tools refuse paths outside it
  unless the effective `read_outside_cwd`/`write_outside_cwd` permission allows them; the
  workspace tool allowlist is intersected with the bird's both in the catalogue offered
  to the model and in the executor; permission keys override the bird's; `env` is merged
  into shell/bgtask; `sandbox_profile` overrides the sandbox profile; `model` pins the
  model route. An unknown workspace id is ignored rather than fatal.
- Surfaces: `roost workspace list|show <id>|add <id> <root> …|remove <id>` (edits
  `roost.yaml`, validates first, backs it up), `!workspace [show <id>]` chat command,
  `GET /api/workspaces` and `GET /api/workspaces/{id}`; `/api/roost` and bird info now
  include `workspace` and channel info includes `workspace`; `/api/channels` too.
- Tests: `tests/test_workspaces.py` (config parsing/validation, cross-workspace
  isolation, tool/perm/env/model overrides, channel inheritance, command, API, CLI,
  runner tool-catalogue filtering).
- Paseo plugin: a **Workspaces** tab lists each workspace (root, tools, permissions,
  sandbox profile, model, env keys, birds); the bird card shows `ws <id>` when a bird
  acts in a workspace. RPC `roost.workspaces` (`list` / `show`).

## [0.9.7] — 2026-12-22

### Added — `scripts/long_context_probe.py` (needle-at-depth long-context test)

- A needle-in-a-haystack probe for any OpenAI-compatible endpoint: one random 6-hex code
  at a depth fraction of a code-corpus filler haystack, temperature 0, checks `content`
  and `reasoning` separately (never concatenated). Supports `--no-thinking` for Qwen3
  endpoints. Used on cloud DeepSeek-Flash: **11/11 HIT** up to ~940k prompt tokens
  (22k/88k/352k/704k/940k); a 1.5M request returns HTTP 400 (over the 1M limit). See
  [live-validation](live-validation.md).

### Added — `scripts/switch_room.py` (switch the deployed room's endpoint in one command)

- Operator helper for `~/.config/roost/roost.yaml`: `--base-url`, `--model`,
  `--context-auto`/`--context-size`, `--no-thinking`/`--thinking`, `--fallback`; writes
  a timestamped backup, restarts `roost.service`, runs the room-health check; `--show`
  prints the current routing. Built for moving the room between Qwen3-32B (8093) and a
  long-context DeepSeek endpoint without hand-editing YAML.

### Changed — bench harness `--no-thinking` applies to the raw layer too

- `scripts/bench_harness.py --no-thinking` now also sets
  `chat_template_kwargs.enable_thinking=false` on the raw throughput requests (not only
  the room trial), so raw and room comparisons use the same reasoning-off setting.

### Added — `budget.max_prompt_tokens` (ceiling for very large context windows)

- With `context_auto` a 1M-token endpoint would give the room a 700k-token prompt budget
  and prefill that on every activation. `budget.max_prompt_tokens` caps the prompt
  budget: `budget = min(prompt_budget_pct × context_size, max_prompt_tokens)` (and caps
  an explicit `prompt_budget_tokens` too). None = no extra cap.

### Added — `providers.<name>.context_auto` (adopt the endpoint's served window)

- A provider marked `context_auto: true` reads the endpoint's served context window
  (`max_model_len` / `context_window` / `max_input_tokens` from `GET /v1/models`) at
  start and uses it as `context_size`, so the room fits whatever window a local vLLM
  endpoint serves across restarts (8k → 32k → 40k) without editing config. Off by
  default (a 1M cloud limit would blow up the prompt budget). Falls back to the
  configured `context_size` when the endpoint does not advertise one.
  Detection results are shown in `/api/metrics` (`context_detect`) and
  `/api/roost`; router stats expose `context_size` per provider.

## [0.9.6] — 2026-12-21

### Fixed — activation `duration_ms` was always 0 in usage/events

- `res.duration_ms` is stamped before the usage row and activation event are written
  (previously the finally block set it after they had already been recorded, so
  `/api/metrics` `avg_activation_ms` stayed 0). Regression test added.

### Changed — transport errors fail fast so fallback routing is quick

- During the 8093 outage (22:16–22:21 UTC) a refused connection retried 4 times with
  2/4/8 s backoff (~14 s per turn) before the router fell back to cloud; the room
  spent 27 fallback turns. `_post_with_retry` now retries a transport error
  (connection refused / no route) at most once with ≤0.5 s delay and raises, so the
  router's fallback fires in <1 s. HTTP 429/5xx retry behaviour is unchanged.

### Fixed — setup steward output with list-form `permissions`

- The live setup steward can write `permissions: [write, read]` (a list of category
  names) on a bird, and `default_provider: openai` while naming the single provider
  entry `default`; `normalize_config_dict` now coerces the list to
  `{write: true, read: true}` and points a single-provider default at its actual key,
  so the draft validates. (Seen in the cluster live suite: 11/12 — both slips fixed
  and the steward test re-run passing against the cluster.)

### Changed — a plan-only announcement is pushed to act once instead of posted

- On a local model a turn can be just "I'll investigate …" / "I'm looking into …" and
  stop. The runner now detects that shape (`_looks_like_plan_only`: short, no question,
  starts with "I'll / I will / let me / I'm going to / I'm looking into / investigating /
  checking / reviewing / …") and gives the bird one push: `[ACT]` (do the work with
  tools) when it has not called a tool yet, `[REPORT]` (say what you actually found)
  when it already ran tools — so the room gets the finding instead of the plan.

### Fixed — a model repeating its plan is collapsed before it reaches the room

- A thinking-off local model intermittently looped on the same numbered plan until it
  hit `max_tokens`; the whole repeated blob was posted. `post_bird_message` now runs
  `collapse_repeats` (near-duplicate paragraphs by word-trigram Jaccard >= 0.8 are
  dropped) so a stuck turn posts one copy of its plan.

### Added — `providers.<name>.extra_body` (vendor/endpoint request options)

- A provider can carry `extra_body` (a mapping) whose fields are merged into every
  OpenAI-compatible chat-completions payload. Built to turn off a local reasoning
  model's thinking: `extra_body: {chat_template_kwargs: {enable_thinking: false}}`
  on the cluster's Qwen3 endpoint cut a probe turn from 214 tokens/24.7 s to 44
  tokens/5.7 s with clean prose and working tool calls — thinking was spending the
  output budget and causing empty `max_tokens` turns on the 8192 window.

## [0.9.5] — 2026-12-21

### Fixed — leaked reasoning / tool-call markup in provider `content`

- Some OpenAI-compatible servers leave raw model markup inside the content string when
  their parser does not claim it: Qwen on the cluster emitted literal
  `<reasoning>...</reasoning>` blocks (posted to the room as plain text), a
  truncated `<tool_call>\n{"name": ...` fragment (a one-line post), `<yield>...</yield>`
  tags and `<|start-of-text|>` chat-template control tokens. `OpenAIProvider.parse_response`
  now moves closed `<reasoning>` / think-tag blocks and unclosed trailing blocks into
  `reasoning`, recovers complete `<tool_call>...</tool_call>` blocks as real tool calls when
  the server returned none, strips `<yield>` tags and control tokens, and drops
  unterminated tool-call fragments so no markup reaches the room as text.

### Fixed — reasoning-model turns that spend the whole budget thinking

- On a reasoning-parser endpoint (e.g. Qwen3 with `--reasoning-parser qwen3`) a turn
  can hit `max_tokens` while still thinking and return no text and no tool calls. The
  runner now detects that (`stop_reason == "max_tokens"`, empty text, no tool calls),
  doubles the output budget once (capped at +2048) and asks for a shorter answer,
  instead of ending the activation silently.

### Added — provider fallback routing (`model_routes.<name>.fallbacks`)

- A `ModelRoute` can list ordered `fallbacks` (each a `provider/model` ref, a route
  name, or a bare model id). `ProviderRouter.turn` tries the primary provider first and,
  on a `ProviderError` (connection failure, HTTP error, timeout), falls through the
  fallbacks in order. Built for a local cluster node as **primary** with a cloud
  endpoint as **fallback**.
- Router stats (`fallback_attempts`, `fallbacks_used`, `by_provider`,
  `last_fallback_at/from`, `last_error`, and the configured routes) are exposed in
  `GET /api/metrics` (`router`), `GET /api/roost` (`router`), and `ProviderRouter.stats_snapshot()`.
  `turns_by_provider` counts successful turns per provider so you can see the primary is
  actually serving traffic, not only that fallbacks were not used.
- **`providers.<name>.request_timeout`** (seconds, optional): a per-request timeout
  applied inside the router, so a **hung** primary (open connection, no reply) becomes
  a `ProviderError` and the route's fallbacks get their turn instead of the activation
  stalling.

## [0.9.4] — 2026-12-21

### Changed — `yield` requires a one-line reason

- The `yield` tool's `reason` is now required (schema + runtime check). A bare `yield`
  returns an error to the bird so it can continue its turn instead of ending the
  activation silently; a bird that did work and stopped without posting still has its
  yield reason (or last line of text) posted as its report. Observed on the deployed
  room: three birds made 7–12 tool calls each, then yielded with no reason and no text,
  leaving the feed silent.

## [0.9.3] — 2026-12-21

### Fixed — classifier budget on reasoning-parser endpoints

- `ClassifierConfig.max_tokens` (default 160) and `max_tokens_retry` (default 1024):
  a reasoning-parser endpoint can spend a small classifier budget on thinking and
  return no JSON, so the classifier failed closed and blocked benign actions (found
  live on the Qwen3 cluster endpoint). On an unparseable/empty reply the classifier
  retries once with the larger budget before failing closed.

## [0.9.2] — 2026-12-21

### Fixed — a yield reason is posted when the bird posted nothing

- A bird that did work (tools, files, tests) and ended its activation with
  `yield {reason}` — or with a bare `yield` / `max_turns` after writing text — had that
  report discarded: the room saw nothing. When the bird posted nothing else during the
  activation, its yield reason (or last line of text) is now posted as its one-line
  report. Seen on the deployed room: all three birds did deep sandbox work then
  yielded silently.

### Fixed — context window accounting

- **Tool schema + output tokens are reserved in the context budget**: `ContextBuilder.build`
  takes `reserve_tokens` (the runner passes the tool-schema size + `max_output_tokens`),
  and `AgentRunner` trims the oldest tool results in place (then oldest exchanges)
  before any turn that would still exceed `context_size`. On a small-window endpoint
  (8192) the budget previously ignored the ~3.2k-token tool schema sent every turn.

## [0.9.1] — 2026-12-21

### Added — global activation concurrency cap

- `run.concurrent_max` is now a **global** cap on simultaneous activations across every
  trigger path (scheduler nudge, `@mention` cascade, command), enforced by `AgentRunner`
  with a FIFO slot queue. Waiting activations are queued, not dropped. `0` disables it.
  Useful for small local endpoints: the inference-cluster trial crashed its vLLM engine
  at 2–3 concurrent requests, and mention cascades previously bypassed the scheduler's
  cap.

### Added — harness benchmark & cluster trial tooling

- **`scripts/bench_harness.py`**: measures an OpenAI-compatible endpoint raw (latency
  and tokens/s at concurrency 1..N, tool-call probe) and inside a live 3-bird Roost
  room (per-activation wall time, turns, tool calls, tokens, cache hits, task-board
  progress, health); writes JSON + a markdown summary.
- **`tests/test_live.py` / `scripts/calibrate.py`** accept `ROOST_LIVE_CONTEXT_SIZE`,
  `ROOST_LIVE_ACTIVATION_SECONDS`, `ROOST_LIVE_MAX_OUTPUT_TOKENS` so they can target a
  smaller-context local endpoint.
- **`docs/live-validation.md`**: local inference cluster trial notes (Qwen3-32B-W4A16
  TP=4) and cloud-vs-cluster harness numbers.

### Fixed — issues found live on the inference cluster

- **Slash-bearing model ids are passed through verbatim** (`config.route`,
  `providers.resolve`): only a configured provider name or an `openai`/`anthropic`
  kind prefix is stripped, so ids like `/home/vality/models/Qwen3-32B-W4A16` or
  `Qwen/Qwen3-32B` are no longer truncated at the first `/`.
- **vLLM reasoning field**: the OpenAI provider reads `message.reasoning` as well as
  `reasoning_content`.
- **Provider outages no longer trip the degeneracy cooldown**: an activation that fails
  before any model turn (HTTP error / transport outage) is not recorded in the
  degeneracy detector.
- **Read-only + `yield` is not an "empty turn"**: `TurnRecord` carries the tool-call
  count, so a bird that inspected the board and yielded is not penalised.
- **Prompt tokens are summed per turn** from provider usage (local context estimate is
  a fallback only), fixing an impossible cache-hit ratio (`cached_tokens` used to be
  summed per turn while `prompt_tokens` was counted once per activation).
- The live tool-call round trip uses `max_tokens=600` so reasoning-parser endpoints do
  not spend the whole budget on thinking and return no tool call.
- **Steward normalizer coerces a list of `auth.os_users` names into a mapping** (a live
  steward run emitted `auth.os_users: [operator]`, which failed validation).
- **Hosted-service live trial**: the deployed room on :8788 was restarted on current
  `main` and worked a real two-task board end-to-end (wren wrote a README line, magpie
  reviewed it and found a weakness).
- **Solo vs team harness comparison**: one bird closes a seeded two-task board in ~24 s
  and ~2 000 completion tokens; the 3-bird team takes ~100 s and ~10 000 but
  self-creates an audit task and cross-checks evidence (cost per post is the same).

### Added — documentation website

- **MkDocs Material static site** built from `docs/` (`mkdocs.yml`, strict build),
  with a landing page (`docs/index.md`), a Getting started guide
  (`docs/getting-started.md`), a guide index (`docs/guide.md`), a Paseo plugin page
  (`docs/paseo-plugin.md`), a website page (`docs/website.md`), a custom SVG
  logo/favicon and a small stylesheet.
- **`CHANGELOG.md` / `CREDITS.md` included** into the site as `docs/changelog.md` /
  `docs/credits.md` via `pymdownx.snippets`, so those root files stay the single
  source of truth.
- **GitHub Pages workflow** (`.github/workflows/docs.yml`): strict build on push/PR,
  artefact upload + `actions/deploy-pages` on `main` (no `gh-pages` branch).
- **`docs` optional dependency group** (`mkdocs>=1.6`, `mkdocs-material>=9.5`) and
  `tests/test_docs_site.py` (config, nav coverage, assets, workflow, link checks and
  a strict build when MkDocs is installed).
- README points at the site docs and the build commands.

## [0.9.0] — 2026-12-17

**Feature-complete.** Every traced requirement from the opening brief (46 items) and
the round-2 list (8 items) is implemented, tested and documented; see
`docs/requirements-status.md` and `docs/0.9.0-notes.md`. What remains before 1.0 is
the final text and quality pass.

### Fixed — dead-config sweep

Seven config knobs that were accepted in `roost.yaml` but did nothing are now wired
(or removed):

- `auth.allow_login_command: false` disables `!login` over chat/ACP (the HTTP
  `/api/login` still works); the command reports the role requirement.
- `auth.default_role` now sets the unauthenticated caller's role (clamped to viewer
  for an unknown role; never an authenticated admin); token protection still applies.
- `sandbox.desktop_vnc: true` now really starts `x11vnc -localhost -rfbport
  <desktop_vnc_port> -forever -shared -bg` inside the virtual display when x11vnc is
  installed (previously it only passed a no-op flag).
- `shifts.sequential_model_loading: false` dispatches the election activations
  concurrently instead of one bird at a time (default stays sequential).
- `shift_queue_max` caps the per-bird off-shift queue: the oldest queued input is
  dropped (with a `shift_queue_trimmed` event) and the new one kept.
- `ssh.default_approval_seconds` is used by `!ssh approve <id> default` (an omitted
  window or an API `seconds: 0` is still a fail-safe one-off).
- `sandbox.bwrap_bind_mode` (never implemented, meaningless) was removed.

### Docs

- `docs/0.9.0-notes.md` — what feature-complete means, how to try it, the sprint
  table, the documented limits, and a joint-testing checklist for the weekend.
- `docs/user.md` — the wired knobs and the desktop VNC behaviour.
- README — safety summary, doc links.

## [0.8.0] — 2026-12-17

### Added — resilience & operations

- **Schema migrations** — `SCHEMA_VERSION = 2` (`kv schema_version`); on open,
  `Store._migrate_locked()` adds any missing column to an older store (additive
  `ALTER TABLE … ADD COLUMN` only) and records what it added in
  `Store.migrated_columns`. A pre-v0.6 tasks/birds/kv store upgrades in place.
- **Backup / restore / checkpoint** — `Store.backup(dest)` (online backup API,
  atomic `os.replace`), `Store.restore(src)` (validates a roost backup, copies into
  the live connection), `Store.checkpoint()` (WAL truncate; also on `Roost.stop()`).
  CLI: `roost backup [--out PATH]`, `roost restore PATH [--yes]` (saves a
  pre-restore copy), `roost maintenance [--json]`.
- **Token / cost accounting** — `usage` table, one row per activation
  (`Store.add_usage`), aggregated by `Store.usage_summary(since)` (totals, by bird,
  by model, by outcome, cache hit ratio) and `Store.usage_recent(limit)`.
- **Observability** — `GET /api/metrics` (room health, bird states, scheduler,
  usage, average activation duration, store size/schema, rate limit, bridge) and
  `GET /api/usage?since=&recent=`. `roost doctor --json` adds store schema version,
  backup dir, retention status and expected migrations.
- **Rate limiting** — mutating `/api/*` requests limited per caller
  (`server.rate_limit_per_minute`, default 120/min; `0` disables) with `429` +
  `Retry-After`; the operator key is exempt and `/api/logout` is exempt; password
  attempts have a separate `server.login_rate_per_minute` (default 20/min).
- **Tests** — `tests/test_sprint6_persistence.py` (migrations, backup/restore,
  usage, CLI) and `tests/test_sprint6_resilience.py` (rate limits, metrics, usage
  accounting, multi-session concurrency, prompt-size/prefix-stability regression).

### Docs

- `docs/deploy.md` — backup/restore, migrations, maintenance, metrics, rate limits.
- `docs/api.md` — `/api/metrics`, `/api/usage`, rate-limit rules.
- `docs/architecture.md` — `usage` table, `SCHEMA_VERSION`, migration and
  backup/restore mechanics.

## [0.7.0] — 2026-12-17

### Added — extensibility & ecosystems

- **IRC chat-client bridge** (`src/roost/bridge.py`, `bridge:` config) — optional
  mirror of the roost into an IRC channel: each bird speaks from its own nick,
  human/system lines relay from a relay nick, IRC channel messages post into the
  roost as humans and `@mentions` trigger birds (loop-proof, colour-stripped, long
  lines split, auto-reconnect with backoff). Commands are off by default.
- **`!mcp [tools <server> [refresh]]`** and **`!skills [rescan]`** operator commands.
- **`docs/reuse-decision.md`** — why Roost is written from scratch rather than
  forked from an existing harness, and what protocols/conventions/SDKs are reused.
- **`paseo-plugin/README.md`** — architecture (client ↔ RPC ↔ HTTP), how to add an
  action, development/typecheck, and how UI permissions map to server roles.

### Changed — MCP / skills refinements

- MCP tool lists are cached for 5 minutes (`tool_cache_seconds`); `mcp_list_tools`
  takes `refresh: true` (and `!mcp tools <server> refresh`).
- MCP connection/session failures are recorded (`McpManager.status()`, `!mcp`, the
  catalogue); a dropped session is invalidated and reconnects on the next call.
- The MCP catalogue shows tool counts (or the last error) so a bird can tell a
  connected server from an unfetched or broken one.
- `skills_list` / `skill_load` take `rescan: true` to re-read the skills dirs.

## [0.6.0] — 2026-12-17

### Changed — agent effectiveness

- **Prompt tuning** — the default preamble gains a "Working well on your own" section
  (act rather than announce, claim tasks with `in_progress`, use direct mentions
  sparingly, stop and write a note/question when looping); the roster explains that
  `@id` wakes a bird and the room is shared; the mission text frames direction changes
  as something to propose rather than silently drop; the nudge prompt prefers one
  concrete action or finding over a plan.
- **Shift clock** — every trigger prompt's shift line now says whether the bird is on
  or off shift and that off-shift inputs are queued until its shift starts.
- **Degeneracy detector** — repetition always counts (halved only when real progress —
  a mutating tool other than `say`, or `web_*` — was made in the window), so a bird that
  only `say`s the same thing every activation trips it; say-only turns are scored on
  the posted text; a whole window of empty turns scores 1.0.
- **Cooldown UX** — cooldowns back off exponentially on consecutive trips (base
  `run.cooldown_seconds`, doubling, capped at 8×); a one-line roost notice is posted to
  the room with the reason, the expiry and how to resume early; `!resume`/`!clear`
  reset the trip counter.
- **Run modes** — a mode set with `!mode` / `POST /api/mode` persists across restarts
  and resets the rotation on change; a bird whose activation is running reports `busy`
  instead of blocking `alternating`/`time_blocked`; the first nudge of each
  `time_blocked` block always fires; `scheduler.next_due_in` (and
  `block_seconds_left`) are exposed in status.
- **Memory / notes / summaries** — recall keyword overlap on word tokens only with
  deterministic tie-breaking (stronger, more important, newer first); memory prompt
  block without numeric scores and trimmed whole lines; notebook notes capped at 280
  chars with an age prefix (`[2h ago]`) and whole-line trimming; extractive summaries
  skip punctuation-only and consecutive near-duplicate lines and keep 40 % head / 60 %
  tail on overflow.

### Added — task board QOL

- **Due dates** (`due_at`, ISO or a relative offset like `3d`, `12h`, `2w`) and
  **labels** (`labels`, free-form tags) on tasks: `!task add … due:2d #bug`,
  `!task due <id> <when|none>`, `!task label <id> <labels…|none>`, `task_add` /
  `task_update` tools, `POST`/`PATCH /api/tasks`, `GET /api/tasks?label=`. Listings and
  the prompt task board show `due:…` and `!OVERDUE` for open overdue tasks, and sort
  open work by status, priority, then nearest due date.
- **Store migration** — additive `ALTER TABLE` migration for the two new task columns,
  so a store created by an earlier version upgrades in place.

### Tooling

- `scripts/calibrate.py` — live calibration run against DeepSeek-Flash with a seeded
  task, two birds, a transcript and a context breakdown.

## [0.5.0] — 2026-12-17

### Added

- **Uniform API error envelope** — every 4xx/5xx response is now
  `{"ok": false, "error": {"code", "message"}, "detail"}` with a stable
  `error.code` (`unauthorized`, `forbidden`, `not_found`, `validation_error`,
  `rate_limited`, …); `detail` is kept for compatibility and `429` still carries
  `Retry-After`.
- **`GET /api/openapi.json`** — the OpenAPI schema, served publicly (no secrets);
  the app version now comes from `roost.__version__`.
- **`GET /api/whoami`** now also returns `roles`, `capabilities` (a boolean per
  capability for the caller), `token_required` and `session_active`.
- **Blog preview** — `GET /api/blog/entries/{id}` and a read-only HTML page at
  `GET /blog/preview/{id}` (escaped text, editor's note shown, same auth as reads).
- **Status page** — identity/role hint (with a password sign-in form, session
  kept in `sessionStorage`, Sign out), a vote panel (open / cast / close with
  tally bars), shift set/next buttons, SSH Approve once / Approve 1h / Deny
  buttons, and blog preview links. Controls are shown only for capabilities the
  caller has; the operator key still comes only from the URL fragment.
- **CLI QOL** — `roost setup --check <file>` (offline validation), readable
  `roost doctor` output (with `--json` additions: `version`, `python`, `store`,
  `auth`, `providers`), a polished `roost status` table with shifts/tasks/ssh/blog
  lines, and `roost repl` slash commands (`/help`, `/status`, `/tasks`, `/pause`,
  `/resume`, `/channel`, `/quit`).
- **Paseo plugin 0.2.0** — five new RPCs (`roost.tasks`, `roost.shifts`,
  `roost.ssh`, `roost.blog`, `roost.setup`) and a tabbed panel (Room, Tasks,
  Shifts, SSH, Blog, Setup).

### Docs

- `docs/api.md` documents the error envelope, whoami hints, OpenAPI, the blog
  preview routes and the status page controls.

## [0.4.0] — 2026-12-17

### Added

- **Sandbox `user` profile** — shell/bgtask commands run as a dedicated OS account
  (`sandbox.user`, overridden per bird with `os_user`) via `sudo -n -u <account>`.
- **Sandbox `desktop` profile** — the `user` profile wrapped in a virtual X display
  (`xvfb-run -a -s "-screen 0 <desktop_screen>"`); exposes x11vnc on localhost when
  installed (`desktop_vnc`, `desktop_vnc_port`).
- **`roost install-service`** — writes `~/.config/systemd/user/<name>.service` pointing at
  this venv's `roost` and the absolute config path, runs `daemon-reload`, and with
  `--enable` enables + starts it. Keeps the venv interpreter path (does not resolve the
  symlink to `/usr/bin`).
- **`roost doctor`** now reports `sandbox_effective_profile`, sandbox tool availability
  (`sudo`, `xvfb-run`, `Xvfb`, `x11vnc`, `systemctl`) and `service.{unit_path,installed}`.
- Deployed and verified the user unit on this box (`~/.config/roost/roost.yaml`, env file
  `~/.config/roost/env` with `ROOST_TOKEN`); unit enabled and running, birds paused.

### Docs

- `docs/user.md` documents `user`/`desktop` profiles and `bird.os_user`.
- `docs/deploy.md` documents `install-service`; README notes the nspawn fallback.

## [0.3.0] — 2026-12-17

### Security (hardening pass)

- **C1** `/api/login` requires the operator key when `server.token` is configured; unknown
  names no longer self-enrol when a key is set; the first login becomes admin only with
  an empty users table and no key, or when matching `ROOST_BOOTSTRAP_SECRET`.
- **C2** the operator key is no longer accepted from the query string (HTTP/SSE/WS/status
  page); WS authenticates with a first `{"type":"auth","key":…}` message; the status page
  reads `#key=` into `sessionStorage` and sends `Referrer-Policy: no-referrer`.
- **H1** sessions are bounded (`auth.max_sessions`) and expire (`auth.session_ttl_seconds`);
  logout deletes the mapping; the WS session key is random and removed on disconnect.
- **H2** ACP `initialize` meta `osUser`/`user` is only honoured when the peer uid was
  verified from the socket (`SO_PEERCRED`); stdio ignores it.
- **H3** `/api/setup/save` and `!setup save <path>` only honour a caller-chosen path for
  `admin`; operators write the configured output path.
- **M1** login throttling: per-name failure counter, exponential lockout, constant-time
  dummy scrypt on unknown/locked names, HTTP `429` + `Retry-After`.
- **M2** invalid roles are rejected with an error (not silently coerced).
- **M3** closing an open shift vote requires `control` (members may cast a vote).
- **M4** the operator command ladder excludes `ADMIN_COMMANDS`.
- **M7** `blog.generator_command` is validated (no shell operators).
- **L1/L2** ACP unix socket created under `umask 007`; a live socket is not unlinked; a
  connection with no kernel uid is closed.
- **L4** SSH borrowed key lives in a private `0700` temp dir and is removed after the run.
- **L5** `classifier.gate_tools` and `fail_closed` are honoured centrally;
  `Tool.gated` removed; `mcp_call` is gated by default.
- **L6** `read_file`/`list_dir` are confined to the working directory unless
  `permissions.read_outside_cwd`.
- **L7** `web_fetch` blocks loopback/private/link-local targets (per redirect hop);
  `web_allow_private: true` is the escape hatch.
- **L8/L9/L10** session map bounded; `identity_from_request(os_user=)` removed;
  `/api/messages` can no longer claim `author_type: "system"`.

### Config wiring

- Per-bird `permissions` honoured per tool category (`read`, `write`, `shell`, `web`,
  `mcp`, …) centrally in `ToolRegistry.execute`, alongside the legacy `shell`/`write` keys.
- `budget.recent_pct` is honoured as the verbatim-zone share; dead knobs
  `budget.short_chunk`, `budget.medium_chunk`, `run.history_verbatim_messages` removed.
- New config: `auth.max_login_attempts`, `lockout_seconds`, `session_ttl_seconds`,
  `max_sessions`, `bootstrap_secret_env`; `web_allow_private`.

### Tests

- 25 new regression tests in `tests/test_hardening.py` (one per finding, plus multi-session
  concurrency and "every default gated tool is actually gated"); suite now 203 non-live.

## [0.2.0] — 2026-12-16

### Added

- **Identity & permissions (`auth.py`)** — roles `viewer < member < operator < admin`
  with capabilities; password login (`!login`, `/api/login`) verified against a
  salted scrypt hash and then forgotten (never stored or kept); operator key
  (`server.token` / `ROOST_TOKEN` / `server.operator_key_env`, ACP `initialize`
  meta `key`); OS-user identity over an ACP unix socket (`SO_PEERCRED`); sessions
  via `X-Roost-Session` / `?session=`; `!whoami`, `!logout`, `!users`; HTTP routes
  capability-gated (`/api/ssh*`, `/api/blog*` approve, `/api/shifts` ops).
- **Model shifts (`shifts.py`)** — sets of birds with only the active set running;
  inputs for off-shift birds are queued and delivered on rotation; policies
  `rotate`, `vote` (end-of-block, critical-mass tool calls, no self-election twice
  in a row), `election` (every bird votes on its own model sequentially) and
  `scheduled`; `shift_status`/`shift_vote` tools, `!shift` commands, `/api/shifts*`;
  every prompt knows the active shift and time until the next one.
- **Classifier discovery hints** — on a safe verdict the classifier may attach an
  optional one-line hint about a tool the bird overlooked; stored per bird and
  shown once in its next prompt.
- **SSH key borrowing (`ssh.py`)** — `ssh_hosts` / `ssh_run` tools; the operator
  approves one-off or for a time window (`!ssh approve <id> [15m]`, `/api/ssh/*`);
  the key is copied to a 0600 temp file for `ssh -i`, the command runs detached as
  a background task with a timeout, output is delivered via `bgtask_list`.
- **Blog (`blog.py`)** — `blog_draft`/`blog_list` tools; drafts are pending until
  the operator annotates (`!blog note` / approve annotation), approves or rejects;
  approval exports markdown with YAML front matter to `blog.output_dir` and runs
  `blog.generator_command`; optional reminder in prompts after `interval_seconds`
  + `grace_seconds`; `!blog` commands and `/api/blog*` endpoints.
- **Team builder (`setup.py`)** — a one-off steward interview (`roost setup` or
  `!setup`) that produces a draft config, validates it and repairs it on request,
  then writes it atomically with a `.bak.<timestamp>` backup.

## [0.1.1] — 2026-12-16

### Added
- **Task board** — see 0.1.0 notes below (included in v0.1.0's "Added" list).

## [0.1.0] — 2026-12-16

First usable release: a persistent, self-directed team of LLM agents in a shared
chat room.

### Added

- **Task board** — a shared, editable list of tasks (title, description, status
  todo/in_progress/blocked/done/cancelled, priority, assignee, notes) that the
  operator and every bird can add to, claim, note on, finish or remove; shown in
  every bird's prompt; `task_list`/`task_show`/`task_add`/`task_update`/
  `task_note`/`task_delete` tools, `!task …` chat commands, `/api/tasks`
  endpoints, `task` stream events and a status-page panel.
- **Core room** — birds with roles, prompts, per-bird or shared models, thinking
  levels, home channels, tool allowlists, skills, MCP servers and permissions.
- **Providers** — OpenAI-compatible (`/v1/chat/completions`) and Anthropic
  Messages (`/v1/messages`) shapes, multimodal content blocks, tool calls; tested
  live against LiteLLM + DeepSeek-Flash.
- **Activation runner** — timed tool-call loop with a per-activation budget, an
  expiry `[TIME NOTICE]`, a near-cap wrap-up notice, yield, background tasks
  across activations.
- **Scheduler** — `timer`, `fast`, `alternating`, `time_blocked`, `concurrent`
  run modes; pause/resume one or all; cooldown after degenerate output.
- **Context builder** — static-first prefix-cacheable prompt, token budget
  (tiktoken, default 70% of context size), rolling summaries for
  1h/1d/1w/1mo/1y, verbatim recent messages, tiered compression buckets
  (short/medium/long/ancient), notes and memory blocks.
- **Store** — SQLite (WAL) + FTS5: feed, summaries, memories, notes,
  background tasks, events, kv.
- **Memory** — per-bird notebook; shared/personal long-term memory with hybrid
  embedding+keyword recall, importance, access boost, exponential decay and aging
  out; hash embedder (offline) and pluggable OpenAI embedder.
- **Tools** — `say` (with `@mention` triggers), `note`, `notes_list`, `remember`,
  `recall`, `summary`, `search_log`, `feed_read`, `web_search`, `web_fetch`,
  `shell`, `write_file`, `read_file`, `list_dir`, `skills_list`, `skill_load`,
  `mcp_list_tools`, `mcp_describe_tool`, `mcp_call`, `bgtask_start`,
  `bgtask_list`, `yield`, `set_intent`.
- **Web** — Bing HTML search (decoding wrapped links) with DuckDuckGo fallback;
  readable-text fetch.
- **MCP** — progressive discovery (catalogue → list → describe → call) over the
  `mcp` SDK (stdio, SSE, streamable-http).
- **Skills** — progressive discovery of `SKILL.md` skill directories.
- **Sandbox** — `bwrap` (default, no root), `nspawn`, `host`, `none`; branch
  working directories; remote-style timeout and output caps.
- **Classifier** — separate-model destructive-action gate for shell and writes,
  fail-closed, decisions recorded.
- **Health** — per-bird health report and degeneration score (repetition /
  no-progress / empty turns) with cooldown; `!status` and `/api/health`.
- **Chat commands** — `!help`, `!about`, `!birds`, `!status`, `!pause`, `!resume`,
  `!trigger`, `!mission`, `!mode`, `!summary`, `!remember`, `!note`, `!clear`,
  `!start`, `!stop`; `@bird` immediate triggers.
- **Anti-ping-pong** — bird-to-bird mention cascades capped and debounced.
- **HTTP API** — REST + SSE `/api/stream` + WebSocket `/ws` + a small status page
  at `/`; optional bearer token.
- **ACP** — `roost acp` over stdio via the official SDK; shares the room with
  HTTP.
- **CLI** — `init`, `serve`, `acp`, `status`, `send`, `run`, `repl`, `doctor`.
- **Paseo plugin** — TypeScript plugin (`paseo-plugin/`) with a workspace panel
  and RPCs `roost.status`, `roost.feed`, `roost.say`, `roost.trigger`,
  `roost.control`.
- **Deploy** — systemd unit `deploy/roost.service`, `docs/deploy.md`.
- **Docs** — README, `docs/user.md`, `docs/architecture.md`, `docs/api.md`,
  `docs/acp.md`, `docs/live-validation.md`, `CREDITS.md`, `LICENSE`.
- **Tests** — 69 unit/integration tests with a fake provider and a real MCP test
  server, plus 6 live tests against DeepSeek-Flash through LiteLLM.

### Added — think blocks pass through with messages when thinking is enabled

- Owner directive: reasoning/think content is passed to the client when a bird's
  thinking is on — attached as `meta.thinking` on the posted message (both the plain
  reply path and the `say` tool), rendered collapsed/expandable on the status page and
  in the Paseo plugin, and always recorded in full in the event log (`thought` events).
  With thinking off no think block is attached.

### Note — a daily backup timer ships in `deploy/` (`roost-backup.service` + `.timer`)

- `roost backup` existed but nothing took periodic snapshots: the live room's
  SQLite store had never been backed up until a manual run on 2026-12-25. The
  two example user units in `deploy/` run `roost --config ... backup` daily at
  03:30 local with a 10-minute jitter (`Persistent=true`) and prune snapshots
  older than 14 days. Installed and enabled on the host (`systemctl --user
  enable --now roost-backup.timer`; first snapshot verified 04:15 UTC).
  `docs/deploy.md` now documents the install.
