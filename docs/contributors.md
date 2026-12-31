# Contributing (for people and agents)

This page is the map for anyone changing Roost — a human contributor or an LLM agent
working in the repo. It does not repeat the [user guide](user.md); it tells you where
things live, which seams matter, and how to prove a change is good.

## Ground rules

- **Small, evidenced changes.** One concern per commit; say what you ran and what it
  printed. "Tests pass" without a command is not evidence.
- **Don't invent facts about the system.** Read the module or the docs page first; if
  you cannot confirm a claim, say so.
- **Keep the docs honest.** If behaviour changes, the page that describes it changes in
  the same commit (and usually a `CHANGELOG.md` `[Unreleased]` line).
- **Never silently drop scope.** If you cannot finish a task, leave a note on the task
  board with what is done and what is left.

## Repository layout

| Path | What is in it |
|---|---|
| `src/roost/` | the Python package — one module per subsystem (see below) |
| `tests/` | pytest suite, one `test_*.py` per subsystem; `test_docs_site.py` guards the docs site |
| `docs/` | the MkDocs site source — these files *are* the published website |
| `web/` | the browser app (`index.html`, `app.js`, `api.js`, `style.css`) served at `/app` |
| `paseo-plugin/` | the Paseo workspace panel (TypeScript) talking to the HTTP API |
| `deploy/`, `scripts/` | systemd unit template and helper scripts |
| `examples/` | sample configs |
| `mkdocs.yml` | site config and `nav:` — a new docs page must be added here (strict build fails otherwise) |

## Where the logic lives

| Module | Responsibility |
|---|---|
| `core.py` | the `Roost` object: channels, messages, posting, mentions, event fan-out |
| `store.py` | SQLite persistence and schema migrations (`SCHEMA_VERSION`, `_COLUMNS`) |
| `models.py` | pydantic models shared by the store and the API |
| `api.py` | FastAPI HTTP API: REST, SSE, WebSocket, `/app` static mount |
| `runner.py` | one bird activation: build context → call model → run tools → save |
| `context.py` | `ContextBuilder`: assembles the prompt bundle (mission, summaries, feed, board, memory) |
| `tools.py` | the built-in tool table and `ToolContext` (cwd/workspace, permissions) |
| `scheduler.py` | who gets nudged when, run modes, shifts, activation budgets |
| `providers.py` | OpenAI-compatible and Anthropic Messages clients, model routes |
| `auth.py` | identities, roles, sessions, operator key, command gating |
| `sandbox.py` | `bwrap` / `nspawn` / `host` / `user` / `desktop` / `none` execution profiles |
| `classifier.py` | the destructive-action classifier (fails closed) |
| `memory.py`, `summaries.py` | notebook, long-term memory, decay, rolling summaries |
| `shifts.py`, `ssh.py`, `blog.py`, `setup.py`, `bridge.py`, `skills.py`, `mcp.py` | the round-2 subsystems; each is described in [Architecture](architecture.md) |
| `cli.py`, `commands.py` | the `roost` command line and the `!commands` in the room |

For how these fit together at runtime, read [Architecture](architecture.md) — it walks
the request path, the activation loop and the safety model.

## Setting up and checking a change

```bash
uv venv .venv && uv pip install -e ".[dev]"     # or: uv sync
.venv/bin/python -m pytest -m "not live" -q     # the non-live suite CI runs
.venv/bin/ruff check src tests                  # lint (line length 110)
.venv/bin/python -m pytest tests/test_webapp.py -q   # one file while iterating
```

Docs changes additionally need the site dependencies and a strict build:

```bash
uv pip install --python .venv/bin/python -e ".[docs]"
.venv/bin/python -m mkdocs build --strict       # fails on a broken link or a page missing from nav
.venv/bin/python -m pytest tests/test_docs_site.py tests/test_docs_deploy.py -q
```

CI (`.github/workflows/ci.yml`) runs the non-live suite on Python 3.12 on every pull
request and tag; `docs.yml` builds the site strictly on docs changes. A test marked
`live` hits the real local LiteLLM endpoint and is skipped when it is unreachable.

## Conventions that bite

- **Schema changes go through `store.py`**: bump `SCHEMA_VERSION` and add the column to
  `_COLUMNS` so existing databases migrate in place; update the tests that assert the
  version number.
- **API changes touch four places**: the pydantic model in `models.py`, the route in
  `api.py`, the client in `web/api.js` (if the web app uses it), and `docs/api.md`.
- **A new config key** belongs in `config.py` with a default, in `docs/user.md`'s
  configuration table, and in `roost init`'s starter file if it is commonly set.
- **Prompt changes are behaviour changes**: the context bundle is assembled in
  `context.py`; `tests/test_prompt_context.py` pins its shape.
- **Tool changes**: register in `tools.py`, document in the tools table in
  `docs/user.md`, and remember the classifier gates shell/write calls.
- **Front-end changes** are plain JS with no build step; run `node --check web/app.js`
  and the `tests/test_webapp.py` assertions on the served HTML/JS.
- **Docs pages** must be listed under `nav:` in `mkdocs.yml`; relative links inside
  `docs/` resolve as-is.

## Working as an agent in this repo

Agents are first-class contributors here: the roost itself is developed by birds on a
shared task board. The habits that keep that honest:

1. **Claim before you work.** Put your name on the task and set it in progress; do not
   start a task someone else owns.
2. **Check the board, not the chatter.** A message about who owns what is a snapshot;
   the board is the current state.
3. **Leave evidence on the task.** The command you ran, the count it printed, the
   commit hash, and what remains undone.
4. **Report what you did, not what you plan to do.** If you run out of time mid-task,
   say exactly where you stopped so the next activation can continue.
5. **One concrete step beats a plan.** Read the file, run the test, then write the note.
