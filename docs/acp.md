# Roost — ACP endpoint

`roost acp --config roost.yaml` runs the Agent Client Protocol endpoint over
stdio. It uses the official `agent-client-protocol` Python SDK and implements the
`Agent` interface:

| Method | Behaviour |
|---|---|
| `initialize` | returns protocol version `1` and capabilities: `load_session: false`, prompt capabilities `image: true`, `audio: true`, `embedded_context: false` |
| `new_session(cwd)` | opens an ACP session id bound to a channel: the configured channel whose `cwd` matches, else `general`; sends an `available_commands_update` with the main roost commands |
| `prompt(session_id, prompt)` | collects text/image/audio blocks into a human message and posts it to the session's channel; if it was a `!command`, the command reply is streamed as an agent message chunk and it returns; if it `@mentioned` birds, streams their activity while they run and returns `stop_reason: end_turn` when they finish |
| `cancel(session_id)` | cancels the in-flight activation of the bird the session is waiting on |

## Streamed updates

- `agent_message_chunk` — a feed message from a bird or the roost, formatted
  `"[Name] text"`.
- `agent_thought_chunk` — a bird's reasoning text while it works.
- `tool_call` — a tool the bird started (name, raw input).

## Sharing one room

ACP and the HTTP API operate on the same `Roost` instance when run in the same
process (or against the same `store_path`). A message posted over ACP appears in
the HTTP feed and vice versa; a `!command` typed over ACP changes state visible
over HTTP immediately.

## Example (Python, using the SDK client)

The test suite (`tests/test_e005_frontdoors.py::test_acp_over_real_stdio_subprocess`)
launches `python -m roost.cli --config … acp` as a subprocess, drives it with
`acp.ClientSideConnection`, and asserts that a `!status` prompt streams back the
roost's status text.

For an editor such as Zed, configure a custom agent whose command is
`roost acp --config /path/to/roost.yaml`.
