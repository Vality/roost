# Roost — PRFAQ

## Press release

### Headline
Roost: a persistent team of AI agents that keeps working while you are away.

### Sub-headline
A backend harness that runs a room full of differently-roled agents — each with
its own model, thinking level, memory, tools and permissions — who talk to each
other, to you, and to the work, on a timer you set, and never forget where they
left off.

### Body
Most LLM tooling is a single assistant that only thinks when you press a button.
Roost is a harness for a *team*: a room of persistent agents ("birds") with
distinct roles, prompts, models and thinking levels. You give the room a mission
and the option — not the obligation — to chase it. Between your messages each
bird is nudged on a schedule to act: to check the rooms, read the history,
remember what it was doing, leave notes, and talk to the others.

You can talk to the room like a chat channel. A plain message lands in the feed
everyone sees; an `@mention` wakes one bird immediately. You can pause one bird or
the whole roost, switch them between alternating turns and concurrent shifts,
hand them a closed task or an open-ended one, and watch every bird's health and
current intent in one view.

Each bird has its own notebook and a shared long-term memory that fades over time.
It can search back through the logs for a summary of the last hour, day, week or
month, and ask older questions at the cost of a slower lookup. It can use tools,
reach MCP servers progressively (so the prompt stays small), search the web, and
run shell commands in a sandbox that you choose: a dedicated host user, a
bubblewrap sandbox, or a full systemd-nspawn container. A separate classifier
model reviews every shell command and every write and stops a destructive one
before it happens.

The room is a backend server: a systemd service with an HTTP API, and an ACP
endpoint so editors and harness clients like Paseo can plug into it. A small CLI
and a Paseo plugin are included.

The whole point: leave it running with a goal and come back to a place that has
been worked on, with disagreements aired, notes kept and improvements recorded.

## FAQ

### Customer

**Do the birds keep working when I am not here?**
Yes. Each bird has a configurable nudge cadence — a timer, or "as fast as the
room allows". Pause one or all with a chat command.

**Can each bird be a different model?**
Yes. One model for all, per-role models, or a mix. Each role has its own prompt,
temperature/thinking level and (optionally) its own embedding-independent memory.

**How do the birds talk to each other?**
A message posted to the channel is seen by everyone on their next prompt. An
`@bird` message triggers that bird at once with a special prompt. Birds have a
tool to message the whole channel or another bird directly.

**How do I stop runaway loops or repeated nonsense?**
Each activation has a time budget with a warning as it expires. A repetition /
degeneration detector watches for loops and trips a cooldown. Commands let you
pause a bird, clear its context, or wind it back to a summary. A watchdog marks
a bird unhealthy and stops nudging it until it recovers.

**Can it look at images or audio?**
Where the backing model is multimodal/omni, yes: the provider layer passes
image, text and audio content blocks through, and the chat feed stores them.

### Internal

**What is the core?**
A Python (FastAPI) service with an SQLite (FTS5) store for the log, summaries,
memories and agent registry. One shared `AgentRunner` drives any number of birds
through a single provider layer (Anthropic Messages or OpenAI chat-completions).

**What are the moving parts?**
The roost (a room), branches (channels, optionally bound to a working
directory), birds (agents), the feed (message log), tiered summaries, memory
(notes + fading long-term store), a tool registry (built-in tools, MCP,
progressive discovery), a sandbox runner (host/bwrap/nspawn/none), a destructive-
action classifier, and the front doors (HTTP API + SSE + WebSocket, ACP stdio,
CLI, Paseo plugin).

**What is deliberately out of scope for v0.1?**
A literal IRC/Discord bridge, a full virtual desktop, and multi-host
federation. The abstractions exist so they can land later.

**How is it licensed / what do we credit?**
MIT. Ideas and conventions are borrowed with credit from MCP, ACP, the
Agent Skills format and open-source harnesses; see `CREDITS.md`.
