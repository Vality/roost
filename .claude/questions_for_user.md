# Questions for the owner (AFK decision log)

Per the AFK-mode rule, decisions that would normally block on the owner are taken
with the best/default judgement and recorded here rather than blocking. The owner
can review and override any of these on return.

Format: `- [<iso8601>] <decision> — <rationale> (reversible: yes/no)`

## 2026-12-16 — kickoff and jam setup

- [2026-12-16T11:55:00Z] Stack = Python 3.14 + FastAPI + uv (core), TypeScript for the
  Paseo plugin; SQLite + FTS5 for logs/summaries/memory; ACP via the official
  `agent-client-protocol` Python SDK; MCP via the official `mcp` SDK. — Rationale:
  the owner said to use the stack the model knows best and that the project is not
  CPU-bound; Python has the richest ecosystem for LLM SDKs, MCP, ACP and local
  embeddings. (reversible: no, but conventional)
- [2026-12-16T11:55:00Z] Linear provider layer supports both shapes: Anthropic
  Messages (`/v1/messages`) and OpenAI chat-completions (`/v1/chat/completions`),
  over a LiteLLM-compatible base URL, with the Anthropic shape preferred when a
  model supports it. — Rationale: owner asked for "an openapi or anthropic like
  endpoint"; supporting both is cheap and covers more backends. (reversible: yes)
- [2026-12-16T11:55:00Z] Embeddings are pluggable: a `hash` (feature-hashing /
  n-gram, zero-dependency, deterministic) fallback for tests and offline use, an
  `openai`-compatible embeddings provider when configured, and BM25/FTS5 as the
  keyword leg. — Rationale: the local LiteLLM exposes no embedding model; the
  memory system must work without one and improve when one is configured.
  (reversible: yes)
- [2026-12-16T11:55:00Z] Sandbox runner is an abstraction with three profiles:
  `host` (a dedicated unprivileged user, subprocess with cwd limit), `bwrap`
  (bubblewrap, available on this box — used as the default isolated profile for
  tests), and `nspawn` (systemd-nspawn, present; for a full container when
  root/systemd is available), plus `none` (in-process). — Rationale: owner asked
  for hermes-style routing to a sandbox/container/virtual desktop; bubblewrap
  gives strong isolation without root on this box, nspawn covers the fuller VM-ish
  case, host-user covers the "own user account" case. (reversible: yes)
- [2026-12-16T11:55:00Z] ACP is the stdio transport (`roost acp`); the HTTP server
  (`roost serve`) exposes the same core via REST + SSE + WebSocket for multiple
  clients. — Rationale: owner wants a server compatible with Paseo via "an addon or
  acp or both"; doing both is the union. (reversible: yes)
- [2026-12-16T11:55:00Z] The Paseo extension is a separate TypeScript plugin under
  `paseo-plugin/` that calls the Roost HTTP API; it is not required for core
  operation. — Rationale: Paseo 0.20.2 has a plugin SDK; the plugin is a thin
  client, keeping the core independent. (reversible: yes)
- [2026-12-16T11:55:00Z] Web search is a built-in tool (DuckDuckGo HTML/lite as the
  no-key default, pluggable providers) plus MCP servers for anything richer. —
  Rationale: DDG HTML/lite answered 200 on this box with no key; a built-in tool
  keeps web access available without requiring the owner to configure an MCP.
  (reversible: yes)
- [2026-12-16T11:55:00Z] Name = Roost (bird theme throughout: agents are "birds"
  / have bird-codename roles; the room is "the roost"; channels are "branches";
  commands are "calls"). roost.ai is an unrelated enterprise QA product; npm has
  an unrelated `roost` provisioning toolkit; PyPI `roost` is free. Private repo
  `Vality/roost`. — Rationale: owner picked Roost and asked for a bird theme;
  no conflict for a private repo. (reversible: yes, rename)
- [2026-12-16T11:55:00Z] MiniMax-M4 budget: the owner said no fixed cap; use the
  "would I ask a senior engineer this?" test per call. I will record each call and
  its outcome in `.claude/jam/NOTES.md`. — (reversible: n/a)
- [2026-12-16T11:55:00Z] License: MIT (with a `NOTICE`/credits file for any
  upstream code or ideas reused). — Rationale: jam default; permissive, matches
  the "unencumbered by licensing, credit properly" instruction. (reversible: yes)
- [2026-12-16T11:55:00Z] Git strategy: epic branches merged to `main`; all work
  committed and pushed to the private repo as it lands. Parallelism 2 (owner's
  cap: no more than 3 agents at once; jam default is 2). — (reversible: yes)

## Outstanding questions for the owner (non-blocking, answered by default above)

- Q1. Should the "virtual desktop" option (an isolated X/Wayland desktop the
  agents share) be pursued beyond the container profile? Default: provide the
  sandbox abstraction and a documented path; implement the bwrap profile and a
  nspawn profile, but do not build a full virtual desktop in v0.1.
- Q2. Any preference on the default embedding model (we have no local embedding
  endpoint in LiteLLM today)? Default: hash + FTS5 now, `openai`-compatible
  embeddings config ready.
- Q3. Preferred Paseo surface: a plugin that lists the roost and its birds, sends
  messages, and runs commands. Default: that.
