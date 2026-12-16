# Roost — design overview

## Top 5 architectural decisions

1. **One core, many front doors.** A single `Roost` object owns the room state,
   the feed, the scheduler, the runner and the tool registry. The HTTP server
   (FastAPI), the ACP stdio endpoint, the CLI and the Paseo plugin are thin
   adapters onto that one core. Nothing in the core imports a transport.
2. **Provider layer normalises two shapes.** `AnthropicProvider` (POST
   `/v1/messages`) and `OpenAIProvider` (POST `/v1/chat/completions`) both
   return a `ModelTurn {text, tool_calls, reasoning, usage, stop_reason}` and
   accept a `ModelRequest {system, messages, tools, max_tokens, temperature}`.
   The model string selects the provider (`anthropic/...`, `openai/...` or a
   config mapping); default is OpenAI-compatible for the local LiteLLM.
3. **The feed is the source of truth and the prompt is assembled from it.**
   SQLite (WAL) holds `messages`, `summaries`, `memories`, `notes`, `birds`.
   On each activation the `ContextBuilder` reads the feed and produces a
   token-budgeted prompt in four ordered zones — static (cacheable), roster,
   rolling summaries + local context, and the trigger — so the static prefix is
   stable across calls for prefix caching.
4. **Activation is a loop with a budget, not a single completion.** Each nudge
   grants an activation time budget. The runner loops: call model → execute
   tool calls → append results → repeat until the model stops calling tools, the
   budget runs out (with a warning injected at a threshold), or the model yields.
   This is what lets a bird "do things" rather than answer once.
5. **Safety is a separate model call.** Shell commands and writes are reviewed
   by a `Classifier` (its own model, default a cheap one) given the command and
   recent context; an unparseable or failed classification blocks (fails closed).

## Out of scope for v0.1

- Third-party chat-network bridge; full virtual desktop; multi-host federation.
