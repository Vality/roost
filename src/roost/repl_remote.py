"""Remote REPL: talks to a running Roost server over HTTP (poll feed, POST messages).

Also holds the pure text/command helpers shared with the in-process REPL in cli.py.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Sequence
from typing import Any

import httpx

REPL_HELP = """\
REPL commands:
  /help              show this help
  /status            show room status and per-bird one-liners
  /tasks             list the task board (id, status, priority, assignee, title)
  /pause             pause all birds
  /resume            resume all birds
  /channel <name>    switch the active channel (posts + feed)
  /quit, /exit       leave the REPL
Anything else is posted as a message to the current channel.
"""

CONTROL_ACTIONS = {"pause": "paused all birds", "resume": "resumed all birds"}


# --- pure text helpers (shared with cli.py) ---------------------------------------------


def truncate(text: str | None, limit: int = 100) -> str:
    """Trim `text` to at most `limit` characters, ending in '...' when cut."""
    s = str(text or "")
    if len(s) <= limit:
        return s
    if limit <= 3:
        return s[:limit]
    return s[: limit - 3].rstrip() + "..."


def short_ts(ts: str | None) -> str:
    """`2026-11-16T12:34:56Z` -> `2026-11-16 12:34:56` (empty for missing values)."""
    if not ts:
        return ""
    s = str(ts).replace("T", " ")
    if s.endswith("Z"):
        s = s[:-1]
    return s[:19]


def render_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    """Render a plain-text table with dynamically sized columns."""
    cells = [[str(c) for c in row] for row in rows]
    widths = [len(str(h)) for h in headers]
    for row in cells:
        for i, cell in enumerate(row[: len(widths)]):
            widths[i] = max(widths[i], len(cell))
    lines = ["  ".join(str(h).ljust(widths[i]) for i, h in enumerate(headers)).rstrip()]
    for row in cells:
        lines.append("  ".join(c.ljust(widths[i]) for i, c in enumerate(row)).rstrip())
    return "\n".join(lines)


def parse_slash(line: str) -> tuple[str, str] | None:
    """Parse a slash line into (command, argument); None means plain message text."""
    if not line.startswith("/"):
        return None
    parts = line[1:].split(None, 1)
    if not parts:
        return None
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    return cmd, arg


def format_bird_line(b: dict[str, Any]) -> str:
    """One-line bird summary for the REPL `/status` command."""
    state = str(b.get("state") or "?")
    if b.get("paused") and state != "paused":
        state += " (paused)"
    parts = [
        f"{b.get('name') or b.get('id') or '?'} [{b.get('id') or '?'}]",
        f"role={b.get('role') or '-'}",
        f"model={b.get('model') or '-'}",
        f"state={state}",
    ]
    intent = truncate(b.get("intent"), 100)
    line = "  ".join(parts)
    if intent:
        line += f"  doing: {intent}"
    return line


def format_status_text(info: dict[str, Any]) -> str:
    """The REPL `/status` output: room name/mode/paused/running + per-bird one-liners."""
    lines = [
        f"Roost '{info.get('name', '?')}'  mode={info.get('mode', '?')}  "
        f"paused={bool(info.get('paused_all'))}  running={bool(info.get('running'))}"
    ]
    birds = info.get("birds") or []
    if not birds:
        lines.append("  (no birds)")
    for b in birds:
        if isinstance(b, dict):
            lines.append("  - " + format_bird_line(b))
    return "\n".join(lines)


def format_tasks_text(tasks: list[dict[str, Any]]) -> str:
    """The REPL `/tasks` output: id, status, priority, assignee, title."""
    if not tasks:
        return "no tasks"
    rows = [
        [
            str(t.get("id") if t.get("id") is not None else "-"),
            str(t.get("status") or "-"),
            f"p{t.get('priority', 2)}",
            str(t.get("assignee") or "-"),
            truncate(t.get("title"), 80),
        ]
        for t in tasks
        if isinstance(t, dict)
    ]
    if not rows:
        return "no tasks"
    return render_table(["ID", "STATUS", "PRI", "ASSIGNEE", "TITLE"], rows)


# --- remote REPL ------------------------------------------------------------------------


def _response_error(r: Any) -> str | None:
    """None for a 2xx response, otherwise a clear one-line error message."""
    if 200 <= r.status_code < 300:
        return None
    text = getattr(r, "text", "") or ""
    return f"[error {r.status_code}] {text[:200]}"


async def _get_text(client: httpx.AsyncClient, url: str, headers: dict[str, str],
                    render: Any) -> str:
    """GET `url` and render the JSON payload, or return a clear error message."""
    try:
        r = await client.get(url, headers=headers, timeout=10.0)
    except Exception as exc:
        return f"[error] {exc}"
    err = _response_error(r)
    if err:
        return err
    try:
        return str(render(r.json()))
    except Exception as exc:
        return f"[error] bad response: {exc}"


async def _post_control(client: httpx.AsyncClient, base: str, headers: dict[str, str],
                        action: str) -> str:
    """POST /api/<action> (pause/resume) and return a confirmation or error message."""
    try:
        r = await client.post(f"{base}/api/{action}", headers=headers, timeout=10.0)
    except Exception as exc:
        return f"[error] {exc}"
    err = _response_error(r)
    if err:
        return err
    return CONTROL_ACTIONS.get(action, f"{action}: ok")


async def repl_remote(url: str, token: str | None, channel: str = "general",
                      *, poll_interval: float = 0.8) -> int:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    base = url.rstrip("/")
    # per-channel watermarks so switching channels does not skip the new channel's feed
    watermarks: dict[str, int] = {}

    async def poll(client: httpx.AsyncClient):
        while True:
            ch = channel
            last_id = watermarks.get(ch, 0)
            try:
                params: dict[str, Any] = {"channel": ch, "limit": 50}
                if last_id:
                    params["since_id"] = last_id
                r = await client.get(f"{base}/api/messages", params=params,
                                     headers=headers, timeout=10.0)
                if 200 <= r.status_code < 300:
                    for m in r.json().get("messages", []):
                        mid = int(m.get("id") or 0)
                        if mid > last_id:
                            last_id = mid
                            watermarks[ch] = mid
                            print(f"\n[{m['ts']}] {m['author_name']}: {m['text']}", flush=True)
            except Exception:
                pass
            await asyncio.sleep(poll_interval)

    loop = asyncio.get_running_loop()
    async with httpx.AsyncClient() as client:
        task = asyncio.create_task(poll(client))
        try:
            while True:
                line = await loop.run_in_executor(None, sys.stdin.readline)
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                slash = parse_slash(line)
                if slash is not None:
                    cmd, arg = slash
                    if cmd in ("quit", "exit"):
                        break
                    if cmd == "help":
                        print(REPL_HELP, flush=True)
                    elif cmd == "channel":
                        if not arg:
                            print(f"channel: {channel}  (usage: /channel <name>)", flush=True)
                        else:
                            channel = arg
                            print(f"channel: {channel}", flush=True)
                    elif cmd == "status":
                        print(await _get_text(client, f"{base}/api/roost", headers,
                                              format_status_text), flush=True)
                    elif cmd == "tasks":
                        print(await _get_text(client, f"{base}/api/tasks", headers,
                                              lambda d: format_tasks_text(d.get("tasks") or [])),
                              flush=True)
                    elif cmd in CONTROL_ACTIONS:
                        print(await _post_control(client, base, headers, cmd), flush=True)
                    else:
                        print(f"unknown command /{cmd} — try /help", flush=True)
                    continue
                try:
                    r = await client.post(f"{base}/api/messages", headers=headers,
                                          json={"text": line, "channel": channel}, timeout=30.0)
                    err = _response_error(r)
                    if err:
                        print(err, flush=True)
                    else:
                        out = r.json()
                        if out.get("reply"):
                            print(f"[roost] {out['reply']}", flush=True)
                except Exception as exc:
                    print(f"[error] {exc}", flush=True)
        finally:
            task.cancel()
    return 0
