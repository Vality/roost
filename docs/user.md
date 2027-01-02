# Roost — user guide

## Concepts

- **Roost** — one room with one chat feed and one team of birds.
- **Bird** — a persistent agent with an id, a role, a prompt, a model, a thinking
  level, a home channel, a tool allowlist, skills, MCP servers and permissions.
- **Branch** — a channel (the main one is `general`). A branch can be bound to a
  working directory (`cwd`), so birds posting there run shell/file tools in that
  directory. Use several branches to work on several projects at once.
- **Mission** — a standing reminder included in every activation. It is a nudge,
  not an order: birds decide how to pursue it and can push back.
- **Nudge / activation** — one time-boxed run of a bird: it sees the room, its
  notes and memories, the mission and the trigger, and may call tools until it
  yields or its time budget runs out.

## Configuration (`roost.yaml`)

`roost init` writes a starter file. Every key is optional; defaults are shown.

```yaml
name: roost
mission: "…"                 # standing reminder (also settable with !mission)

default_provider: local
default_model: DeepSeek-Flash

providers:
  local:
    kind: openai             # openai | anthropic
    base_url: http://127.0.0.1:4000
    api_key_env: ROOST_API_KEY   # falls back to ROOST_API_KEY / LITELLM_API_KEY / OPENAI_API_KEY / …
    api_key: null
    context_size: 32768      # used to compute the prompt budget
    max_output_tokens: 2048
    request_timeout: null    # seconds per request; a timeout becomes a provider error
                             # (so a hung primary falls through to the route's fallbacks)
    extra_body: {}           # JSON fields merged into every chat-completions request
                             # e.g. {chat_template_kwargs: {enable_thinking: false}}
                             # turns off a local Qwen3 model's thinking (much faster turns)
    context_auto: false      # true: adopt the endpoint's served window from /v1/models
                             # (max_model_len) as context_size at start — for local vLLM
    stream: false            # true: stream the response (SSE) and stop a generation that
                             # falls into a repetition loop mid-way (vLLM cancels the
                             # request when the client disconnects). Off by default.
                             # WORTH SETTING TRUE for a gateway + local vLLM: a
                             # non-streaming vLLM keeps generating a request whose client
                             # hung up (observed 2026-12-24: 900 s timeouts left a queue
                             # of 26), while the streaming path aborts it
    loop_stop: true          # with stream: true, abort when the generated text loops
    extra_headers: {}
  # anthropic:
  #   kind: anthropic
  #   base_url: http://127.0.0.1:4000

# a model id may be written "provider/model" or mapped by a route
model_routes:
  # fast: {provider: local, model: DeepSeek-Flash}
  # primary -> cloud fallback (ordered; each entry is provider/model, a route name,
  # or a bare model id; tried in order only on a provider/transport error):
  # primary:
  #   provider: node
  #   model: /home/vality/models/Qwen3-32B-W4A16
  #   fallbacks: ["cloud/DeepSeek-Flash"]

channels:
  - id: general
    name: General
    description: "The main roost channel"
    cwd: null                # optional working directory for this branch

humans: [operator]
human_name: operator

birds:
  - id: wren
    name: Wren
    role: builder
    prompt: "You are Wren, the builder…"
    channel: general
    model: null              # null -> default_model; or "local/DeepSeek-Flash", "MiniMax-M3"
    thinking: off            # off | low | medium | high | max
    cwd: null                # overrides the channel cwd for this bird
    tools: ["*"]             # allowlist of tool names, or "*"
    skills: []               # skill names this bird may use
    mcp: []                  # MCP server names ("*" for all)
    permissions: {}          # e.g. {shell: true, write: true, write_outside_cwd: false}
    enabled: true
    os_user: null            # for sandbox profile user: this bird's own OS account
    nudge:
      interval: 30           # seconds between nudges for this bird (timer mode)
    max_output_tokens: null
    temperature: null

budget:
  prompt_budget_pct: 0.70    # default prompt cap = 70% of the provider context_size
  prompt_budget_tokens: null # or set an absolute cap
  max_prompt_tokens: null    # ceiling on the prompt budget (min(pct*ctx, this)) —
                             # for 1M-context endpoints so the room does not prefill 700k
  summaries_pct: 0.12
  notes_pct: 0.08
  recent_pct: 0.30           # max share of the local-context budget the verbatim zone may use
  keep_verbatim: 20          # recent messages kept verbatim before tiered compression
  turn_digest_pct: 0.06      # share of the prompt budget for the bird's own recent turns
  turn_digest_turns: 3       # how many previous activations to show (0 = off)

memory:
  half_life_hours: 168       # 7 days — strength halves every half-life without access
  access_boost: 0.15
  evict_threshold: 0.08
  embed_provider: hash       # hash | openai | none
  embed_model: text-embedding-3-small
  recall_limit: 8

summaries:
  enabled: true
  interval_seconds: 300
  max_chars: 2000

sandbox:
  profile: bwrap             # bwrap | nspawn | host | user | desktop | none
  timeout_seconds: 30
  network: false             # bwrap: allow network in the sandbox
  max_output_chars: 12000
  workdir_root: /var/tmp/roost-sandbox
  bind_paths: []             # host paths bind-mounted rw at the same path (e.g. a shared bare git repo)
  host_user: null            # for profile: host
  nspawn_image: null
  user: null                 # for profile: user — the OS account commands run as (sudo -n -u)
  desktop_screen: 1280x800x24  # for profile: desktop (Xvfb via xvfb-run)
  desktop_no_glx: true       # append `-extension GLX` (Xvfb aborts at teardown on NVIDIA EGL hosts)
  desktop_vnc: true          # expose x11vnc on localhost when installed
  desktop_vnc_port: 5900

classifier:
  enabled: true
  model: null                # null -> default_model; a cheaper model is a good idea
  fail_closed: true          # deny when the classifier is unavailable/unparseable
  # tool NAMES or CATEGORIES that must pass the classifier first (enforced centrally
  # in ToolRegistry.execute; every tool listed here is gated, including mcp_call)
  gate_tools: [shell, write_file, edit_file, bgtask_start, ssh_run, mcp_call]

retention:
  max_log_bytes: 4294967296  # ~4 GiB
  retention_days: null

server:
  host: 127.0.0.1
  port: 8787
  token: null                # or env ROOST_TOKEN (also the operator/admin key)
  operator_key_env: ROOST_OPERATOR_KEY  # env var holding the operator key
  cors_origins: ["*"]

auth:
  os_users: {}               # local OS account -> role for ACP unix-socket peers
  admins: []                 # names created as admins at startup
  default_role: viewer       # role of an unauthenticated connection (viewer = read-only;
                             # any other role is clamped to what that role may do without auth)
  allow_login_command: true  # false disables `!login` over chat/ACP (HTTP /api/login still works)
  max_login_attempts: 5      # failed logins before a name is locked out
  lockout_seconds: 30        # base lockout; backs off exponentially (capped 1h)
  session_ttl_seconds: 43200 # session lifetime (12h); 0 = never expire
  max_sessions: 500          # session map bound (oldest evicted)
  bootstrap_secret_env: ROOST_BOOTSTRAP_SECRET  # optional secret for the first admin login

shifts:
  enabled: false
  policy: rotate             # rotate | vote | election | scheduled
  rotate_seconds: 3600       # length of a rotate block
  vote_critical_mass: 2      # how many `shift_vote` calls trigger a vote
  vote_window_seconds: 300
  election_span_seconds: 7200
  sequential_model_loading: true  # elections run one bird at a time (one model loaded);
                                  # false dispatches the birds concurrently
  shifts:
    - id: day
      name: Day shift
      birds: [wren, sparrow]
      length_seconds: 0      # 0 -> rotate_seconds
      start_hour: null       # policy `scheduled`: local hour (0-23) this shift starts
      utc_offset_hours: 0.0  # UTC offset used for start_hour (e.g. 1.0 for CET)
    - id: night
      name: Night shift
      birds: [magpie]

ssh:
  enabled: false
  hosts:
    - name: devbox
      host: 192.0.2.10
      user: vality
      port: 22
      key_path: /home/vality/.ssh/id_ed25519   # borrowed: copied to a 0600 temp file per run
      description: "the operator's workstation"
  timeout_seconds: 120
  max_output_chars: 8000

blog:
  enabled: false
  interval_seconds: 604800   # encouraged post interval (weekly)
  grace_seconds: 86400       # extra slack before a bird is reminded
  output_dir: blog-posts     # markdown posts land here
  generator_command: null    # e.g. "hugo -s site", "mkdocs build"
  site_url: ""

setup:
  enabled: true
  model: null                # steward model; null -> default_model
  output_path: null          # where `!setup save` writes; null -> the roost.yaml path

shift_queue_max: 200         # queued inputs per off-shift bird

run:
  mode: timer                # timer | fast | alternating | time_blocked | concurrent
  default_interval_seconds: 45
  min_interval_seconds: 2.0
  turn_seconds: 60           # block length in time_blocked/alternating
  activation_seconds: 90     # per-activation budget
  warning_seconds: 15        # inject the expiry warning this close to the end
  max_turns_per_activation: 16
  max_tool_calls_per_activation: 24
  concurrent_max: 3          # hard cap on simultaneous activations (all triggers)
  nudge_stagger_seconds: 0   # timer mode: delay between birds nudged on the same tick
  cooldown_seconds: 300
  degenerate_threshold: 0.8
  degenerate_window: 4
  mention_max_hops: 4            # cap on a bird-to-bird @mention chain depth
  mention_debounce_seconds: 8.0  # min seconds between mention-triggers of one bird

mcp_servers:
  - name: demo
    transport: stdio         # stdio | sse | streamable-http
    command: python
    args: ["-m", "my_mcp_server"]
    purpose: "one line shown in the prompt catalogue"
    enabled: true

skills_dirs: ["./skills"]
store_path: roost.db
```

Relative paths resolve against the config file's directory. `store_path: ":memory:"`
gives an ephemeral store (tests).

### Models

- All birds on one model: set `default_model`.
- Per-bird models: set `model:` on each bird (`local/MiniMax-M3`, `MiniMax-M3`,
  or a `model_routes` name).
- Thinking level: `thinking:` (`off | low | medium | high | max`). On the
  Anthropic shape it becomes a thinking budget; on the OpenAI shape it is sent as
  `reasoning_effort` (LiteLLM/DeepSeek accepts it). Backends that do not support
  it ignore the field.

## Chat commands

Type these in the feed (they start with `!`) or POST them to `/api/command`.

| Command | Effect |
|---|---|
| `!help` | list commands |
| `!about` | what the roost is |
| `!birds` | list birds with role, state, model |
| `!workspace [show <id>]` | list workspaces (root, tools, permissions) and their birds, or one workspace's details |
| `!mcp [tools <server> [refresh]]` | list MCP servers and their state, or one server's tools |
| `!skills [rescan]` | list skills (optionally re-reading the skills directories) |
| `!status` | health summary of every bird |
| `!pause` / `!pause <bird>` | pause all / one bird |
| `!resume` / `!resume <bird>` | resume all / one bird |
| `!trigger <bird> [text]` | wake a bird now, optionally with a message |
| `!mission <text>` / `!mission` | set / show the mission |
| `!mode <mode>` | switch run mode (see below) |
| `!summary <period>` | summarise the room for `1h`, `1d`, `1w`, `1mo`, `1y` |
| `!task add <title> [| description] [@bird] [p1\|p2\|p3] [due:<when>] [#label]` | add a task to the shared board |
| `!task list` / `!task` | list the board (open work first) |
| `!task show <id>` | show one task with its description and notes |
| `!task <id> <status> [\| note]` | set status (`todo`, `in_progress`, `blocked`, `done`, `cancelled`) and optionally add a note |
| `!task note <id> <text>` | leave a note on a task |
| `!task assign <id> <bird\|none>` | assign / unassign a task |
| `!task due <id> <when\|none>` | set a due date (`3d`, `12h`, `2w`, an ISO time, or `none`) |
| `!task label <id> <label> …\|none` | set labels on a task |
| `!task rm <id>` | remove a task from the board |
| `!remember <text>` | add a shared long-term memory |
| `!note <bird> <text>` | add a note to a bird's notebook |
| `!clear <bird>` | reset a bird's degeneration score and cooldown |
| `!start` / `!stop` | start / stop the scheduler loop |
| `!whoami` | who you are in this session and your role |
| `!login <password>` / `!login <name> <password>` | sign in (password verified then forgotten; never stored) |
| `!logout` | back to read-only |
| `!users …` | user management: `list`, `add <name> <role> <password>`, `role <name> <role>` |
| `!ssh` | pending SSH borrow requests, approval windows and hosts |
| `!ssh approve <id> [<window>]` | approve one-off, or for a window (`15m`, `2h`, `600`; `default` = `ssh.default_approval_seconds`) |
| `!ssh deny <id> [reason]` | deny a request |
| `!ssh run <host> <command>` | (operator) run directly while the host has an approval window |
| `!shift` | active shift, its birds and time until the next shift |
| `!shift next` / `!shift <id>` | advance to the next shift / switch to a named shift now |
| `!shift vote [<shift-id>]` | open/close a shift vote (operator) or cast your vote (member) |
| `!shift election` | run a full election across every bird (sequential model loading) |
| `!blog` | blog status and entries |
| `!blog show <id>` / `!blog note <id> <text>` | read a draft / annotate it before publishing |
| `!blog approve <id> [annotation]` / `!blog reject <id> [reason]` | publish (exports) / decline |
| `!blog draft <title> \| <body>` / `!blog export <id>` | operator-authored draft / retry export |
| `!setup` | start the team-builder interview (steward builds & validates a config) |
| `!setup <answer>` / `!setup show` / `!setup fix` / `!setup save` / `!setup cancel` | drive the interview |

### Mentions

`@wren can you check this?` in a human message appends the message to the feed
and **triggers Wren immediately**, even if she is paused. Birds can do the same in
their `say` tool (`to: "sparrow"` or `@sparrow` in the text): the mentioned bird
is triggered at once with a special "you were mentioned" prompt.

## Task board

The roost has a shared **task board** — a living list of tasks that the
operator and every bird can see and edit. It is separate from the mission: the
mission is the standing direction, the board is the concrete work.

- **Anyone can add** a task (`!task add …` or `POST /api/tasks`, or a bird's
  `task_add` tool). A task has a title, an optional description, a status
  (`todo`, `in_progress`, `blocked`, `done`, `cancelled`), a priority
  (`1` high … `3` low), an optional assignee (a bird id) and a channel.
- **Optional due date and labels** (v0.6.0): `due_at` is an ISO timestamp or a
  relative offset (`3d`, `12h`, `2w`); setting it to `none`/`""` clears it. Labels
  are free-form tags (`#bug`, `#ops`) — deduplicated, lowercased, max 8 per task.
  `!task add Fix it @wren p1 due:2d #bug` sets them inline; `!task due <id> <when>`
  and `!task label <id> <labels…|none>` change them later; the API takes `due_at`
  and `labels` on `POST /api/tasks` and `PATCH /api/tasks/{id}`, and
  `GET /api/tasks?label=` filters. The listing shows `due:YYYY-MM-DD HH:MMZ` and
  marks an open task past its due date `!OVERDUE`; the prompt board shows the same
  markers and orders open work by status, priority, then nearest due date.
- **Anyone can change or finish it**: set the status (marking `done` records
  `done_at`), reassign it, change its priority or text, or remove it.
- **Anyone can leave notes** on an item (`!task note <id> <text>`, a bird's
  `task_note` tool, `POST /api/tasks/{id}/notes`). Notes are timestamped and
  attributed and show in `!task show` / `task_show`.
- The board is placed in the prompt of **every** activation (under "The roost's
  shared task board"), ordered open-work-first (then priority, then nearest due
  date), so birds see it whether or not they look for it. `task_list` /
  `task_show` give the full view; `task_list` accepts `label`.
- The operator can work the board from chat (`!task …`), the HTTP API
  (`/api/tasks`), or the status page (the Task board panel). The status page
  and the WebSocket/SSE stream also emit `task` events (`added`, `updated`,
  `note`, `deleted`).

## Prompt and context

- **Who said it, and when** — every feed line in the prompt carries the full date and the
  author's kind: `[2026-12-31 01:24] operator (human, admin): …`, `(human, member)`,
  `(bird)`, `(system)`. The compressed buckets and the extractive summary use the same
  shape, and the model-summariser prompt (`SUMMARY_SYSTEM_PROMPT`) asks for attribution
  of critical events (who asked / said it).
- **The board is the source of truth** — the static preamble says so: a feed message was
  true when written; if the board and the feed disagree the board wins (re-read
  `task_list` before acting on a claim), and a message older than an hour is a record of
  a past moment, not current state.
- **"New since your last activation"** — a concise block at the end of the bundle lists
  human messages and board changes (assignee/status) since the bird's last activation
  (`last_active_at`), right before the volatile live-state line.
- **Static ordering for the KV cache** — the shared block (preamble, mission, roster,
  catalogue) comes first and the per-bird static parts (identity, prompt) last, so the
  front block is a common prefix across birds.
- **Bundle ordered by rate of change** — summaries → notes → memory → tasks → blog →
  local context → hint → new-since → live state (slowest first; the per-activation
  `local` and one-shot hint sit at the tail).
- **Compressed tiers are anchored to absolute epochs** (a 15-minute wall for the
  `short` tier), so bucket texts stay stable between activations inside the same epoch.
- **"Your recent turns"** — at the end of every activation a small digest is persisted
  per bird (`turn_digests` table): why it woke (trigger), outcome, turns and tool calls,
  tools used, task-board changes, what it posted, and where it left off / next step. On
  the next activation the last `budget.turn_digest_turns` digests (default 3) are
  rendered into the prompt as `--- your recent turns ---` within
  `budget.turn_digest_pct` of the budget (oldest digests dropped whole when tight;
  `turn_digest_turns: 0` turns the feature off and leaves the prompt exactly as before).
  Deterministic/extractive — no model call. It sits at the tail of the bundle (after the
  feed, before new-since and the live state line), so the cacheable prefix is untouched.

## Identity and permissions

Every connection has an **identity** with one of four roles (ascending):

| Role | May do |
|---|---|
| `viewer` | read only — the default until a credential is presented |
| `member` | post messages, `@mention` birds, run member commands (`!task`, `!shift vote`, …) |
| `operator` | full control: pause/resume, mission, mode, approvals (`!ssh`, `!blog`), `!shift`, `!setup` |
| `admin` | operator + user management (`!users`), config editing |

Ways to authenticate:

- **Operator key** — `server.token` / `ROOST_TOKEN` (or `server.operator_key_env`) presented
  as `Authorization: Bearer …`, `X-Roost-Token` (headers only — the query string is
  NOT accepted; it leaks into access logs) or an ACP `initialize` meta key
  (`{"key": "…"}`): grants `admin`.
- **Password login** — `!login <password>` (or `!login <name> <password>`) in chat or ACP.
  The password is checked against a salted scrypt hash (`scrypt$salt$hash`) and then
  forgotten — it is never stored in plaintext, never kept in memory, and never logged.
  The first password login on a fresh roost becomes `admin` only when no operator key
  is configured (or when it matches `ROOST_BOOTSTRAP_SECRET`); with an operator key
  configured, unknown names cannot self-enrol — an admin creates them with
  `!users add <name> <role> <password>`. Repeated failures lock the name out with
  exponential backoff. Sessions remember identity + role only and expire after
  `auth.session_ttl_seconds`.
- **OS user** — when the ACP server runs over a **unix-domain socket** (`run_acp_unix_socket`),
  the peer's uid (`SO_PEERCRED`) is mapped to a local account name (`pwd.getpwuid`) and
  looked up in the users table / `auth.os_users`: OS security identifies the user.
- **Anonymous** — everything else is `viewer` (read-only). `!whoami` tells you who you are.

Over HTTP, the session id returned by `/api/login` is sent as `X-Roost-Session`; a
WebSocket accepts `?session=` or, when the roost has a token, a first message
`{"type": "auth", "key": "…"}` (never `?token=`). The status page reads the key from the
URL fragment (`/#key=…`) and keeps it in `sessionStorage`.

## Model shifts (home-inference friendly)

When you want only one set of models loaded at a time, define **shifts** — sets of birds.
Only the birds in the active shift run; inputs (mentions, messages) for other birds are
**queued** and delivered when their shift becomes active. Every bird's prompt says which
shift is active and how long until the next one, and `shift_status` / `!shift` answer it.

Policies (`shifts.policy`):

- **rotate** — fixed-length blocks (`rotate_seconds`, or a shift's `length_seconds`).
- **vote** — the active shift votes at the end of a block, or any bird can call
  `shift_vote` to start a vote when `vote_critical_mass` birds have voted. A shift cannot
  elect itself twice in a row.
- **election** — every bird (on its own model) votes on which shift should go next,
  without seeing the others' votes; models are loaded **sequentially** (one bird, then the
  next), over `election_span_seconds`. The scheduler starts one automatically when a block
  ends (in the background, so nudges continue); `!shift election` / `/api/shifts/election`
  run one on demand.
- **scheduled** — time-of-day windows: each shift declares `start_hour` (and
  optional `utc_offset_hours`); the shift whose window contains the current time is
  activated on the scheduler tick. Shifts without a `start_hour` fall back to fixed
  `length_seconds` rotation.

## SSH key borrowing

Birds can ask to run a command on a remote host you configured under `ssh.hosts` using a
key that normally lives outside their account:

1. The bird calls `ssh_run(host, command, timeout)`.
2. Without an active approval window, a **pending request** is created and the operator is
   asked in chat (`!ssh approve <id>` for one-off, `!ssh approve <id> 15m` for a time
   window, `!ssh approve <id> default` for `ssh.default_approval_seconds`, or
   `!ssh deny <id>`).
3. On approval the roost copies the key to a private `0600` temporary file, runs
   `ssh -o BatchMode=yes -i <copy> user@host <command>` detached as a **background task**
   with a timeout, and removes the copy afterwards. The bird never sees the key material.
4. Output lands in the bird's background tasks (`bgtask_list`) and is delivered next
   activation. With an open window, further `ssh_run` calls on that host run immediately.

Endpoints: `GET /api/ssh`, `POST /api/ssh/approve/{id}` (`{"seconds": 0}` one-off, `> 0`
window), `POST /api/ssh/deny/{id}`.

## Blog

With `blog.enabled: true` the roost keeps a small blog. Birds (and the operator) draft
posts with `blog_draft` / `!blog draft`; every entry is **pending** until the operator
reviews it:

- `!blog note <id> <text>` (or `!blog approve <id> <annotation>`) attaches an editor's note,
  rendered in the post's front matter (`editor_note`) and as a blockquote.
- `!blog approve <id>` approves and **exports**: the markdown (with YAML front matter) is
  written to `blog.output_dir/<slug>.md` and `blog.generator_command` runs in the parent
  directory (e.g. `hugo -s site`). If the generator fails the entry stays `approved` and
  `!blog export <id>` retries.
- `!blog reject <id> [reason]` discards a draft.

After `interval_seconds + grace_seconds` without a new post, birds get a short *optional*
reminder in their prompt to consider writing one — never mandatory. Posting resets the
clock.

## Team builder (setup steward)

A one-off interview agent — the **steward** — helps you build a `roost.yaml`:

- `roost setup` (terminal) or `!setup` (chat): answer its questions in plain language.
- It emits a complete draft config in a ```yaml block, which is validated (schema, channel
  and provider references, shift membership, ssh hosts, …). Problems are shown back and
  `!setup fix` asks the steward to repair them.
- `!setup save` / `/save` writes the validated config atomically, backing up any existing
  file as `roost.yaml.bak.<timestamp>`. Restart the roost to load it.
- You can always skip this and write or edit `roost.yaml` by hand.

## IRC chat-client bridge (optional, stretch)

With `bridge.enabled: true` the roost is mirrored into an IRC channel so the birds
appear in a literal chatroom and can talk with people there.

```yaml
bridge:
  enabled: true
  kind: irc
  host: 127.0.0.1
  port: 6667
  tls: false
  nick_suffix: ""          # "" -> bird id as the nick; e.g. "-roost" -> wren-roost
  nicks: {}                # optional per-bird nick override: {wren: wren-bot}
  relay_nick: roost        # the connection that relays humans/system lines
  channels:
    "#roost": general      # IRC channel -> roost channel id
  allow_post: true         # IRC users may post into the roost
  allow_commands: false    # if true, a leading `!` from IRC runs member-level commands
  max_line_chars: 400
  reconnect_seconds: 5.0
```

- Each bird gets its own IRC connection and nick, so its messages show from that
  bird. Human and system messages are relayed from `relay_nick` as
  `name: text`.
- A message in an IRC channel is posted into the mapped roost channel as a human
  message from that nick; `@bird` mentions trigger the bird as usual. Messages that
  came from IRC are not echoed back (loop-proof), IRC colour codes are stripped,
  and long lines are split at `max_line_chars`.
- Commands from IRC are **off by default** (a leading `!` is stored as plain
  text). With `allow_commands: true` a member-level command may run; operator/admin
  commands are still refused.
- The bridge reconnects on its own with exponential backoff (base
  `reconnect_seconds`, cap 60 s); a bridge outage never blocks the roost.
  `GET /api/roost` → `bridge` (and logs) show the connection state.

### Telegram bot bridge (optional)

Set `bridge.kind: telegram` instead of `irc` to mirror the roost into Telegram chats
through a bot (BotFather token). Everything else about the bridge — `enabled`,
`allow_post`, `allow_commands`, `reconnect_seconds` — means the same as for IRC.

```yaml
bridge:
  enabled: true
  kind: telegram
  token: ""                # BotFather token; env ROOST_TELEGRAM_TOKEN is the fallback
  api_base: https://api.telegram.org   # override for a local Bot API server
  chat_ids:
    "-1001234567890": general   # telegram chat id -> roost channel id
  poll_timeout_seconds: 25 # getUpdates long-poll timeout
  allow_post: true         # Telegram users may post into the roost
  allow_commands: false    # if true, a leading `!` runs member-level commands
  reconnect_seconds: 5.0
```

- One long-poll loop (`getUpdates`) serves the whole roost — unlike IRC there are no
  per-bird connections or nicks, so every message is mirrored as `name: text` from the
  bot, one message per mapped chat.
- Incoming **text** messages only: stickers, photos and other media are ignored, and
  messages from bots (including the bot's own echoes) are skipped.
- A chat id must appear in `chat_ids` or its messages are dropped; an unmapped chat is
  not an error.
- Incoming messages are posted into the mapped roost channel as a human message from
  the sender's username (or `tg<chat id>` when there is none); `@bird` mentions
  trigger the bird as usual. Plain bridged messages are not echoed back (they carry
  `meta.from_bridge`, so the bot skips its own mirror). Command replies are the
  exception: with `allow_commands: true` the roost's reply to a chat command (`!help` etc.) is posted
  as a system message and mirrored back to the chat as a bare line (no `name:` prefix),
  the same as for IRC.
- Errors (missing token, failed `getUpdates`/`sendMessage`) surface as
  `GET /api/roost` → `bridge.errors.telegram`; the loop retries after
  `reconnect_seconds`.

## Run modes

| Mode | What happens |
|---|---|
| `timer` | each bird is nudged every `nudge.interval` (or `default_interval_seconds`) |
| `fast` | everyone is nudged as quickly as possible, with `min_interval_seconds` as a floor |
| `alternating` | one bird at a time, round-robin |
| `time_blocked` | birds take turns in blocks of `run.turn_seconds` |
| `concurrent` | every due bird runs concurrently, at most `concurrent_max` at once |

`concurrent_max` is also a **global** cap on simultaneously running activations —
scheduler nudges, `@mention` cascades and commands alike — so a small local endpoint
never sees more concurrent model requests than this (set it to `1` for a serialized
room; `0` disables the cap).

`nudge_stagger_seconds` (timer mode only, default 0) spreads the nudges a single tick
would fire at once: the first due bird is nudged immediately and each further one
`n` × the stagger later. A single local endpoint serialises concurrent long prefills,
so three birds firing cold ~60k-token prompts on the same tick could push the first
turn past `turn_timeout_seconds`; set it to e.g. 45–90 s on a local keeper.

`mention_max_hops` (default 4) and `mention_debounce_seconds` (default 8.0) bound
bird-to-bird `@mention` cascades: a chain deeper than the cap is skipped, and a bird
is not re-triggered by a mention within the debounce window. A skipped trigger is
not lost — the message stays in the feed for the bird's next nudge. On a metered
cloud backend a mention chain is the main burst spender (06:18–06:29 UTC: 4
activations/min, ~1 % of the interval quota per minute), so raise the debounce (or
lower the hop cap) when the cloud window is tight.

`!pause` / `paused_all` stops the scheduler from nudging anyone; a bird's own
`paused` flag stops that bird. An explicit `@mention` or `!trigger` overrides a
pause. In cooldown (after degenerate output) a bird is skipped until the cooldown
expires or `!resume`/`!clear` clears it.

v0.6.0 details: a mode set with `!mode` / `POST /api/mode` is saved in the store
and restored on restart; changing the mode resets the round-robin/block rotation.
A bird whose activation is still running is reported `busy` and skipped, so in
`alternating` / `time_blocked` a slow bird cannot block the next one. In
`time_blocked` the first nudge of each new block always fires even if the bird was
nudged in the previous block. `GET /api/roost` → `scheduler.next_due_in` gives
the seconds until the earliest eligible bird is due (and `block_seconds_left` in
`time_blocked`).

## Activation budget and background tasks

Every activation has a time budget (`run.activation_seconds`). When it is nearly
spent, a `[TIME NOTICE]` is injected into the conversation so the bird can wrap
up and post. Near the turn cap, a bird that has not posted is reminded to.

A single model turn is capped by `run.turn_timeout_seconds` (default 180 s). If that
cap fires while the activation budget still has room (a slow long-context prompt on a
local endpoint), the turn is retried once with the remaining budget instead of ending
the activation empty-handed; a turn that still cannot finish ends the activation as a
`timeout`.

A route with `fallbacks` shares that turn budget: the router passes a deadline into
`ProviderRouter.turn`, so a provider whose own `request_timeout` is longer than the
turn cap is cut short and the fallback still gets a usable slice of the turn (for
example a gateway provider with `request_timeout: 600` under
`turn_timeout_seconds: 420` falls through to a direct local provider instead of
swallowing the whole turn). A stream that ends without any content, finish reason or
usage is treated as a transport failure (one retry, then the fallback), not as an
empty completed turn.

A bird can start a long-running command with `bgtask_start`; it keeps running
while the bird sleeps, and `bgtask_list` shows it next activation. (Background
tasks run under the `none`/`host` profile.)

## Tools

The built-in tools a bird sees depend on its `tools:` allowlist.

| Tool | What it does |
|---|---|
| `say` | post to the channel; `to` wakes another bird; `@name` mentions |
| `note` / `notes_list` | your personal notebook |
| `remember` / `recall` | shared long-term memory (or `bird:<id>` personal), with decay |
| `task_list` / `task_show` | the shared task board / one task with its notes |
| `task_add` / `task_update` / `task_delete` | add a task, change its status/assignee/priority/title, remove it |
| `task_note` | leave a note on a task (findings, blockers, questions) |
| `summary` | summary of `1h`, `1d`, `1w`, `1mo`, `1y` (or `hour`…`year`) |
| `search_log` | full-text search over the feed (FTS5), optional `period`/`before`/`after` |
| `feed_read` | the most recent messages |
| `web_search` / `web_fetch` | web search (Bing → DuckDuckGo chain) and readable page text |
| `shell` | run a command in the sandbox (classifier-gated) |
| `write_file` / `edit_file` / `read_file` / `list_dir` | files inside the working directory (writes are classifier-gated). `edit_file` replaces an exact `old` snippet with `new` (`replace_all` optional) — prefer it over rewriting a whole file or a shell python one-liner |
| `skills_list` / `skill_load` | progressive skill discovery |
| `mcp_list_tools` / `mcp_describe_tool` / `mcp_call` | progressive MCP discovery |
| `bgtask_start` / `bgtask_list` | background commands that survive a sleep |
| `ssh_hosts` / `ssh_run` | list borrowable hosts / ask to run a command on one (approval-gated, async) |
| `shift_status` / `shift_vote` | the active shift & time to the next one / vote for the next shift |
| `blog_draft` / `blog_list` | draft a post for the blog (pending operator review) / list entries |
| `yield` | stop this activation (optionally with a reason) |
| `set_intent` | record a one-line "what I'm doing next" and stop |

The plain-text reply at the end of an activation is posted to the room **only if
the bird has not already spoken via `say`** in that activation; otherwise it is
stored as its intent.

### Web access

`web_search` tries Bing's HTML results (decoding Bing's wrapped links) and falls
back to DuckDuckGo HTML/lite. `web_fetch` fetches a URL and extracts readable text.
Both return an `ok=False` tool result on failure rather than raising.

### MCP (progressive discovery)

Configure `mcp_servers`. The prompt carries only a catalogue: server name, purpose,
and a rough capability line. The bird calls `mcp_list_tools(server)` for names +
one-line summaries, `mcp_describe_tool(server, tool)` for the full schema, then
`mcp_call(server, tool, arguments)`. A `purpose` string is the one-line summary
shown in the catalogue. A bird's `mcp:` allowlist is enforced: only the listed
servers appear in its catalogue and `mcp_*` calls to other servers are refused.

v0.7.0 refinements: a server's tool list is **cached for 5 minutes**
(`McpManager.tool_cache_seconds`) so repeated `mcp_list_tools` calls do not hit the
server each time — pass `refresh: true` (or run `!mcp tools <server> refresh`) to
fetch it again; a failed connection or a dropped session is recorded (`status()`
and `!mcp` show the error) and the next call reconnects cleanly; the catalogue shows
how many tools are known (e.g. `— 7 tools, e.g. …`), or `(last error: …; call
mcp_list_tools to retry)` when a server failed, or that the list has not been
fetched yet. `!mcp` prints the servers and their state for the operator.

### Skills (progressive discovery)

`skills_list` accepts `rescan: true` and `skill_load` accepts `rescan: true` to
re-read the skills directories first (finding skills added after startup); the
operator can do the same with `!skills rescan`.

A skill is a directory `<skills_dir>/<name>/SKILL.md` with YAML frontmatter
(`name`, `description`, optional `tags`) and a markdown body — the same layout the
common Agent Skills convention uses. `skills_dirs` are scanned at startup. The
prompt lists name + description for the skills a bird may use (`bird.skills`,
or `["*"]`); `skills_list` and `skill_load` give details and the body.

## Sandbox

`shell` (and `bgtask_start`) run in the configured sandbox:

- `bwrap` (default) — bubblewrap: read-only system dirs, a private `/tmp`, the
  branch `cwd` bound at `/work`, PID namespace, no network unless `sandbox.network`.
  Host paths in `sandbox.bind_paths` are bound read-write at the same path (e.g. a
  shared bare git repo that birds push review branches to and fetch from). Works
  without root.
- `nspawn` — `systemd-nspawn` against `nspawn_image` (needs root); falls back to
  bwrap when root/nspawn is unavailable.
- `host` — `sudo -u <host_user>` when configured, else `none`.
- `user` — run commands as a dedicated OS account (`sandbox.user`, or a bird's own
  `os_user`) via `sudo -n -u <account>`; the account needs NOPASSWD sudo from the
  roost user. This is the "birds have their own collective account" option.
- `desktop` — `user` (when configured) wrapped in a virtual display: `xvfb-run -a -s
  "-screen 0 <desktop_screen> [-extension GLX]"` (GLX is disabled by default via
  `desktop_no_glx: true`: on hosts with an NVIDIA EGL stack Xvfb aborts at teardown
  and xvfb-run exits 1 even though the command ran; set `desktop_no_glx: false` to
  keep GLX); with `desktop_vnc: true` and `x11vnc` installed, an
  x11vnc server is started on `localhost:<desktop_vnc_port>` for the life of the
  command (`-localhost -rfbport <port> -forever -shared -bg`) so computer-use clients
  can attach to it.
- `none` — run as the current user in the branch directory (dev/tests).

The working directory for a bird is: bird `cwd` → workspace `root` → channel `cwd` →
`sandbox.workdir_root`.

## Agent workspaces

A workspace is a named project area — its own filesystem root plus optional tool
allowlist, permission overrides, sandbox profile, environment and model route. A bird
(by `workspace:` on the bird) or a whole channel (by `workspace:` on the channel) acts
in one, so a single roost can work on several projects side by side on the same host
without one bird's files being reachable from another's.

```yaml
workspaces:
  - id: alpha
    name: Alpha project
    root: /home/me/code/alpha
    tools: [read_file, write_file, list_dir, shell]   # optional; omit = the bird's allowlist
    permissions: {write_outside_cwd: false}           # overrides the bird's permission keys
    sandbox_profile: bwrap                            # optional override of sandbox.profile
    env: {NODE_ENV: development}                      # extra env for shell/bgtask
    model: local/small                                # optional model route for these birds
  - id: docs
    root: /home/me/docs
    tools: [read_file, list_dir]
```

How a workspace applies to a bird (bird `workspace:` wins over its channel's):

- **cwd** — relative file paths and shell commands resolve against `root`; an explicit
  bird `cwd` still wins. `write_file`/`read_file`/`list_dir` refuse paths outside the
  workspace root unless the effective `read_outside_cwd`/`write_outside_cwd` permission
  (bird or workspace override) allows them.
- **tools** — the workspace allowlist is intersected with the bird's allowlist, both in
  the tool list offered to the model and enforced in the tool executor.
- **permissions** — any key present in `permissions` overrides the bird's value for that
  workspace (e.g. `shell: false`, `write_outside_cwd: false`).
- **env** — merged over the sandbox environment for `shell` and `bgtask_start`.
- **sandbox_profile** — replaces the roost sandbox profile for that workspace's commands.
- **model** — pins the model route for birds in the workspace unless the bird has its
  own `model`.

Unknown workspace ids are ignored (the bird falls back to its channel cwd / roost
defaults), so a typo does not stop the roost from starting. Manage them with
`roost workspace list|show <id>|add <id> <root> [--tools …] [--perm KEY=VALUE] [--model …]
|remove <id>` (edits `roost.yaml` and validates before writing), `!workspace
[show <id>]`, or `GET /api/workspaces` / `GET /api/workspaces/{id}`.

### Projects and their workspaces

A task-board **project** can name a workspace: `projects.workspace` is a workspace
id (or null). When a bird is activated for a task (`task_id` known to the runner),
that task's project decides the workspace for the whole activation — so a bird
working a task in the `cluster` project gets that project's root, tool allowlist,
permissions, sandbox profile and env without changing its own config.

Precedence for a bird's workspace is therefore: **the task's project workspace** →
bird `workspace:` → channel `workspace:`. A project with no `workspace` but a legacy
`root` acts as an ad-hoc workspace rooted there (root only, no tool/permission
overrides). The default `general` project has neither, so it behaves exactly as
before (bird → channel → `sandbox.workdir_root`).

Set it via the API: `POST /api/projects` / `PATCH /api/projects/{id}` take
`"workspace": "<id>"`; `GET /api/projects[/{id}]` returns it. A project whose
`workspace` names an unknown id is ignored for cwd (falls back to the bird/channel
chain) — a typo does not stop the roost. The project's workspace wins for cwd and
scope even if the project's room (channel) names a different workspace; the room
only decides where messages land. The project workspace's `model` pins the
activation's model route too (a bird's own `model:` still wins over it).

### A project's room

A project can also name a **room**: `projects.room` is a channel id (or null).
When a bird is activated for a task whose project names a known channel, the whole
activation talks in that room instead of the bird's home channel — `say`, posts,
summaries and the prompt's channel context all go to the project's room. A project
with no `room` (or one naming an unknown channel) leaves the bird in its home
channel, so the default `general` project behaves exactly as before.

Room and workspace are independent: the project's `workspace` wins for cwd and tool
scope, the `room` only decides where messages land. Set the room with
`POST /api/projects` / `PATCH /api/projects/{id}` (`"room": "<channel id>"`);
`"room": ""` clears it, and an unknown channel id is ignored (null on create, the
old room kept on update). Only activations that carry a `task_id` are routed this
way — a scheduler nudge, a room mention, a `say` mention and a bridged command all
carry the bird's in-progress task (`working_task_id`), so they land in the project's
room; a bird with no in-progress task has no task id and stays in its home channel.

## Destructive-action classifier

`shell`, `bgtask_start` and `write_file` are first checked by a separate model
call (`classifier.model`, default the room model). The classifier gets the action
and a slice of recent room context and answers `{"verdict":"safe|destructive","reason":…}`.
Anything other than a clean `safe` blocks the action (it fails closed, including
on a provider error). Decisions are recorded in the `events` log and the blocked
action is returned to the bird as a tool error.

On a **safe** verdict the classifier may also return an optional `hint` — one line
about a tool the agent seems not to know about (e.g. it hand-rolls a file read when
`read_file` exists). Hints are stored per bird (at most one pending) and shown once in
the bird's *next* prompt in a "Discovery hint" block, then consumed. Set
`classifier.hints_enabled: false` to disable them.

## Memory and aging

- **Notebook** — per-bird notes (`note`), always available, included in the prompt.
  In the prompt each note is capped at 280 characters and prefixed with its age
  (`- [2h ago] …`); the newest whole notes that fit the budget are kept (a line is
  never cut mid-way).
- **Long-term memory** — `remember(text, scope, importance)`; `scope` is `group`
  (shared) or `bird:<id>` (personal). `recall(query)` is hybrid: embedding cosine
  (hash embedder by default; `openai` is pluggable) + keyword overlap on **word**
  tokens only, weighted by decayed strength; ties are broken deterministically
  (stronger, more important, newer first). The prompt block lists memories without
  the numeric score (`- text`) and trims whole lines to fit the budget.
- **Decay** — `strength` halves every `memory.half_life_hours` since the last
  access; a recall adds `access_boost` (capped at 1). Below `evict_threshold` the
  memory is excluded from recall and marked aged out.
- **Rolling summaries** — the extractive builder skips punctuation-only lines and
  consecutive near-duplicate lines (a looping bird cannot fill a summary); on
  overflow it keeps 40 % head / 60 % tail because recent context matters more.

## Retention

The feed is a SQLite database (WAL). `retention.max_log_bytes` (default 4 GiB) and
`retention_days` are the configured limits; rolling summaries keep the gist of
pruned history.

## Health and degeneration

`!status` and `GET /api/health` show each bird's state, last activity, intent,
turn count, errors and a degeneration score (0..1). A bird that repeats itself,
spins with no progress, or produces empty turns trips a **cooldown**: it is marked
unhealthy and skipped by the scheduler. `!resume <bird>` or `!clear <bird>` resets it.

v0.6.0 tuning: repetition counts even when the bird is talking — only real work
(`write_file`, `shell`, `task_*`, `note`, `remember`, `web_*`, … — not `say`)
discounts it (by half); a say-only loop therefore still trips the detector. A
whole window of empty turns scores 1.0. Cooldowns **back off exponentially** on
consecutive trips (base `run.cooldown_seconds`, doubling, capped at 8×), and a
one-line roost notice is posted to the room saying which bird is cooling down,
for how long and why, and that `!resume <bird>` / `!clear <bird>` brings it back
early (either one also resets the trip counter).

### Malformed tool-call arguments

A local model can spend a whole activation emitting tool calls whose arguments are
empty or malformed (`shell {}` — observed ten turns in a row, burning the turn
budget). After 2 turns whose every tool call failed on a missing or
malformed argument the runner adds one `[TOOL ARGS]` correction message to the
conversation; if the count reaches 4 the activation ends with outcome
`malformed_tool_args` (and the usual "ran out of budget without posting" system
notice). The count is a total across the activation, so malformed turns
interleaved with valid calls still trip it. A shell command that contains leaked
markup (`</shell>`) or a JSON wrapper (`{"command": …`) is refused with the same
`shell needs command` error shape and counts as malformed. A misnamed single
argument is recovered before the tool runs (see below).

### Message cleaning (degeneration sanitizer)

A looping model's post is cleaned before it is stored (and so before it enters the
prompt context): `collapse_repeats` in `health.py` drops near-duplicate paragraph
blocks, collapses tandem character loops (a unit of 1–160 chars repeated ≥ 4 times
and ≥ 100 chars in total, e.g. `/c/c/c/c/…` or `— — — —`, down to one copy) and removes sentences that echo a
sentence already kept (≥ 6 words, word-trigram Jaccard ≥ 0.8), and — when ≥ 2
such cases occur — a short sentence whose words are ≥ 80 % covered by an earlier
sentence's word trigrams (a contained echo). A post that starts
coherent and then degrades into a word-salad tail (a run of ≥ 12 tiny sentences of
≤ 3 words with a unique-word ratio ≤ 0.45, e.g. `And. And. The. sandbox. …`) is
cut at the start of that tail. A single long sentence (≥ 40 words) whose
distinct-word ratio is ≤ 0.45 is a paraphrase loop ("… and what you are looking for —
and what you are looking for — …") and is dropped, as is a segment that is only
markup punctuation (a `<</</</` filler run) or a short standalone opening-tag
fragment left mid-post (`<shell>`, `<`, `<shell">`). A message ending in an
unbalanced attribute fragment (`command="cd /c && /c/a/c` — no closing quote) loses
that tail, as does a trailing run of unterminated closing-tag fragments (`</output truncated`, `</s`). A paragraph that is mostly markdown-symbol noise
(≥ 40 % of `* _ ` # > ~ |` and ≤ 35 % alphanumerics, e.g. `** ** ** ** …`) or punctuation
soup (≤ 40 % alphanumerics and ≤ 8 % whitespace, e.g. `I'll--do--do----.</do--`) is
dropped too. A message that carries leaked tool-call markup (a tool tag name, `command=`,
`_call>`) loses its markup-fragment segments (`<</shell>`, `</`, a bare `command="…`
line). A 4-word phrase recurring ≥ 5 times (≥ 7 % of 4-grams) is treated as a phrase
loop and the paragraphs carrying it are dropped. A message wrapped in a literal
`{"text": "…"}` JSON string (the model emitted its `say` arguments as content, often
with `\n` left literal and truncated) is unwrapped first. A message whose non-list
prose is a soup of tiny fragments (≥ 10 sentences, ≥ 50 % of them ≤ 2 words, mean
≤ 6 words — e.g. `it is. You can. Now let's. I am. The. So.`) is cleaned to empty,
so it is dropped rather than stored; markdown list lines are excluded, so a short
bulleted plan is never mistaken for soup. A message that is only one stray tag
(`<and do you say="">`) is dropped too; a balanced tag pair or prose with inline
tags is left alone. Short repeated fragments (a markdown rule, a bullet list), closing tags,
drawn punctuation runs and lists of varied short answers are left alone, and a text
that is *wholly* repetition is returned unchanged so the degeneracy detector sees its
real shape. Text with no repetition is byte-identical.

If everything in a bird's message is cleaned away (repetition / leaked markup only)
it is not stored as an empty room message: `empty_post_dropped` is recorded in the
event log, the `say` tool reports the error back to the bird so it can retry, and the
runner treats the activation as having posted nothing.

A malformed non-DSML tool-call envelope the model emitted as *content* (e.g.
`<shell_call><param_name="command" string="true">ls /work</param></shell_call>`) is
recovered as a real tool call in the provider parser (`_take_fake_calls`), and its
markup is dropped from the text; a content that is only one tag fragment (e.g.
`<shell">`) parses to empty. A self-closing `<say text="…" />` emitted as
content has its `text` attribute recovered as the message.

### Think blocks (reasoning)

When a bird has thinking enabled (`thinking:` other than `off`) the model's reasoning is
passed through with its posted message under `meta.thinking`: the web status page and the
Paseo plugin render it as a collapsed "thinking" block that expands on click. The full
reasoning text of every turn is also recorded in the event log (`events` table, kind
`thought`). With thinking off, no think block is attached.
