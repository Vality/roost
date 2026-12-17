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

## Identity over ACP

Each ACP session carries an identity (default `viewer`, read-only):

- `initialize` may carry a client key in its meta: `{"key": "…"}` (also `token` or
  `roost_key`) matching the operator key → `admin`.
- A prompt may carry the OS user name (`osUser` / `user` meta) → looked up as an OS
  identity.
- `!login <password>` inside the session authenticates the session (and rebinds it);
  `!whoami` reports the identity; `!logout` returns to read-only.

### OS-user identity over a unix socket

`roost acp --socket /path/to/roost.sock` (or `roost.acp_agent.run_acp_unix_socket(roost, path)`)
serves ACP on a **unix-domain socket**. On each connection the server reads the peer's uid via `SO_PEERCRED`
(`struct.unpack("3i", creds[:12])`), maps it to a local account with `pwd.getpwuid`,
and uses that as the session identity. Because the server runs in the agents'
account, the OS's own socket permissions identify the user — no password needed.
`auth.os_users` can pin a role per OS account; otherwise the users table is used.

## Streamed updates

- `agent_message_chunk` — a feed message from a bird or the roost, formatted
  `"[Name] text"`.
- `agent_thought_chunk` — a bird's reasoning text while it works.
- `tool_call` — a tool the bird started (name, raw input).

## Sharing one room

- **Same process** (embedded use, tests): the ACP agent and the HTTP app wrap the
  same `Roost` instance, so a message or `!command` over ACP is visible over HTTP
  immediately and vice versa.
- **Separate processes** (`roost acp` alongside `roost serve`): point both at the
  same `store_path` (SQLite WAL allows concurrent readers/writers). They then
  share the feed, the bird state and the mission in the store; each process runs
  its own scheduler, so run **one** scheduler (the `serve` one) and use the ACP
  process for conversations. A bird triggered by an ACP prompt runs in the ACP
  process, and the server's scheduler will also see its messages on the next
  nudge.

## Example (Python, using the SDK client)

The test suite (`tests/test_e005_frontdoors.py::test_acp_over_real_stdio_subprocess`)
launches `python -m roost.cli --config … acp` as a subprocess, drives it with
`acp.ClientSideConnection`, and asserts that a `!status` prompt streams back the
roost's status text.

For an editor such as Zed, configure a custom agent whose command is
`roost acp --config /path/to/roost.yaml`.
