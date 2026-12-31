"""Roost CLI: serve, acp, status, send, run, repl, init."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

from .config import RoostConfig, init_config_yaml, load_config
from .core import Roost

log = logging.getLogger("roost.cli")


def _setup_logging(level: str) -> None:
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        stream=sys.stderr)


def build_parser() -> argparse.ArgumentParser:
    from . import __version__
    p = argparse.ArgumentParser(prog="roost", description="Roost — a persistent team of LLM agents in a chat room")
    p.add_argument("--config", "-c", default="roost.yaml", help="path to roost.yaml (default: ./roost.yaml)")
    p.add_argument("--log-level", default="INFO")
    p.add_argument("--version", action="version", version=f"roost {__version__}")
    sub = p.add_subparsers(dest="command")

    sp = sub.add_parser("init", help="write a starter roost.yaml")
    sp.add_argument("path", nargs="?", default="roost.yaml")

    sp = sub.add_parser("serve", help="run the HTTP API server (REST + SSE + WebSocket)")
    sp.add_argument("--host", default=None)
    sp.add_argument("--port", type=int, default=None)

    sp = sub.add_parser("acp", help="run the ACP endpoint (stdio by default, or a unix socket)")
    sp.add_argument("--socket", default=None,
                    help="serve ACP on a unix-domain socket instead of stdio; peer OS users "
                         "are identified by uid (SO_PEERCRED)")

    sp = sub.add_parser("status", help="print the room and bird status")
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser("send", help="post a message to a running server")
    sp.add_argument("text", nargs="+")
    sp.add_argument("--url", default=None)
    sp.add_argument("--token", default=None)
    sp.add_argument("--channel", default="general")

    sp = sub.add_parser("run", help="one-shot: start an in-process room, trigger a bird, print the feed")
    sp.add_argument("text", nargs="?")
    sp.add_argument("--bird", "-b", default=None)
    sp.add_argument("--seconds", type=float, default=None)

    sp = sub.add_parser("repl", help="interactive feed in the terminal (talks to a running server or in-process)")
    sp.add_argument("--url", default=None)
    sp.add_argument("--token", default=None)
    sp.add_argument("--channel", default="general")
    sp.add_argument("--local", action="store_true", help="run in-process instead of talking to a server")

    sp = sub.add_parser("doctor", help="print the effective configuration and environment checks")
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser("backup", help="write a consistent snapshot of the store (server may be running)")
    sp.add_argument("--out", default=None,
                    help="destination file (default: <store dir>/backups/<stem>-<UTC timestamp>.db)")

    sp = sub.add_parser("restore", help="replace the store's contents from a backup file")
    sp.add_argument("path", help="backup file to restore from")
    sp.add_argument("--yes", action="store_true", help="skip the confirmation prompt")

    sp = sub.add_parser("maintenance", help="run summary/memory/retention maintenance now and exit")
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser("install-service",
                        help="install the systemd --user unit for this roost (no root needed)")
    sp.add_argument("--name", default="roost", help="unit name (default: roost)")
    sp.add_argument("--python", default=None,
                    help="path to the roost venv python (default: sys.executable)")
    sp.add_argument("--enable", action="store_true", help="also enable + start the unit now")

    sp = sub.add_parser("setup", help="interactive team builder: interview the steward and write a roost.yaml")
    sp.add_argument("--out", default=None, help="where to write the config (default: --config path)")
    sp.add_argument("--yes", action="store_true", help="write without asking for confirmation")
    sp.add_argument("--check", metavar="PATH", default=None,
                    help="validate an existing config file at PATH and exit "
                         "(no server, no model calls)")

    sp = sub.add_parser("mcp-serve", help="serve the Roost MCP tools (stdio by default, or streamable HTTP)")
    sp.add_argument("--url", default=None, help="base URL of the running Roost server (default: $ROOST_URL or http://127.0.0.1:8787)")
    sp.add_argument("--token", default=None, help="bearer token (default: $ROOST_TOKEN)")
    sp.add_argument("--session", default=None, help="session key (default: $ROOST_SESSION)")
    sp.add_argument("--http", action="store_true", help="serve over streamable HTTP instead of stdio")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8790)

    sp = sub.add_parser("workspace", help="list or manage agent workspaces (isolated project roots)")
    ws_sub = sp.add_subparsers(dest="workspace_cmd")
    wl = ws_sub.add_parser("list", help="list workspaces and the birds assigned to them")
    wl.add_argument("--json", action="store_true")
    ws_sub.add_parser("show", help="show one workspace").add_argument("id")
    wa = ws_sub.add_parser("add", help="add a workspace to roost.yaml")
    wa.add_argument("id")
    wa.add_argument("root", help="filesystem root the workspace's tools are confined to")
    wa.add_argument("--name", default=None)
    wa.add_argument("--description", default="")
    wa.add_argument("--tools", default=None,
                    help="comma-separated tool allowlist (default: the bird's own allowlist)")
    wa.add_argument("--model", default=None, help="model route override for birds in this workspace")
    wa.add_argument("--sandbox-profile", default=None)
    wa.add_argument("--perm", action="append", default=[],
                    metavar="KEY=VALUE", help="permission override, e.g. write_outside_cwd=false")
    wr = ws_sub.add_parser("remove", help="remove a workspace from roost.yaml")
    wr.add_argument("id")

    return p


# --- helpers ---------------------------------------------------------------------------


def make_roost(config_path: str | None) -> Roost:
    cfg = load_config(config_path)
    r = Roost(cfg)
    r.setup.config_path = config_path or "roost.yaml"
    # persisted mission overrides the config file's mission
    saved = r.store.kv_get("mission")
    if saved is not None:
        r.cfg.mission = saved
    r._refresh_builder()
    return r


def _base_url(cfg: RoostConfig) -> str:
    host = cfg.server.host if cfg.server.host not in ("0.0.0.0", "::") else "127.0.0.1"
    return f"http://{host}:{cfg.server.port}"


def _format_span(seconds: float | None) -> str:
    """A short human duration: 45s, 12m, 2h05m, 3d."""
    if seconds is None:
        return "n/a"
    secs = max(0, int(seconds))
    if secs < 60:
        return f"{secs}s"
    minutes, _ = divmod(secs, 60)
    if minutes < 60:
        return f"{minutes}m"
    hours, mins = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h{mins:02d}m"
    days, hrs = divmod(hours, 24)
    return f"{days}d{hrs:02d}h"


def _human_bytes(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def _backup_dir(store_path: str) -> str:
    """The directory `roost backup` writes to by default (sibling of the store file)."""
    if store_path == ":memory:":
        return ""
    return str(Path(store_path).expanduser().resolve().parent / "backups")


def _store_checks(store_path: str, retention: object | None = None) -> dict[str, object]:
    """Existence, writability, size, schema and backup location of the store file."""
    from .store import SCHEMA_VERSION
    max_log_bytes = int(getattr(retention, "max_log_bytes", 0) or 0)
    retention_days = getattr(retention, "retention_days", None)
    if store_path == ":memory:":
        size = 0
        exists = False
        writable = True
    else:
        p = Path(store_path).expanduser()
        exists = p.exists()
        size = 0
        if exists:
            try:
                size = p.stat().st_size
            except OSError:
                size = 0
            writable = os.access(p, os.W_OK)
        else:
            # parent may not exist yet: walk up to the nearest existing directory
            parent = p.parent
            while not parent.exists() and parent != parent.parent:
                parent = parent.parent
            writable = parent.is_dir() and os.access(parent, os.W_OK | os.X_OK)
    return {
        "path": store_path, "exists": exists, "writable": bool(writable), "size_bytes": size,
        # doctor does not open the store (no side effects), so this is the expected version
        "schema_version": SCHEMA_VERSION,
        "backup_dir": _backup_dir(store_path),
        "retention": {
            "max_log_bytes": max_log_bytes,
            "retention_days": retention_days,
            "over_cap": bool(max_log_bytes and size > max_log_bytes),
        },
    }


def format_status(info: dict) -> str:
    """Human-readable `roost status` output: header, bird table, and room sections."""
    from .repl_remote import render_table, short_ts, truncate
    lines: list[str] = []
    lines.append(f"Roost '{info.get('name', '?')}'  mode={info.get('mode', '?')}  "
                 f"running={info.get('running')}  paused_all={info.get('paused_all')}")
    lines.append(f"mission: {info.get('mission') or '(none)'}")
    lines.append(f"messages: {info.get('message_count', 0)}")
    birds = [b for b in (info.get("birds") or []) if isinstance(b, dict)]
    if birds:
        headers = ["NAME", "ID", "ROLE", "MODEL", "STATE", "HEALTH", "TURNS", "SCORE", "LAST ACTIVE"]
        rows = []
        for b in birds:
            h = b.get("health") or {}
            mark = "ok" if h.get("healthy") else f"! {h.get('reason') or 'unknown'}"
            state = str(b.get("state") or "?")
            if b.get("paused") and state != "paused":
                state += " (paused)"
            score = b.get("degeneracy_score")
            score_s = "-" if not score else f"{float(score):.2f}"
            rows.append([
                str(b.get("name") or b.get("id") or "?"),
                str(b.get("id") or "?"),
                str(b.get("role") or "-"),
                str(b.get("model") or "-"),
                state,
                mark,
                str(b.get("turn_count", 0)),
                score_s,
                short_ts(b.get("last_active_at")) or "-",
            ])
        lines.append(render_table(headers, rows))
        for b in birds:
            if b.get("intent"):
                lines.append(f"  {b.get('id', '?')} doing: {truncate(b.get('intent'), 100)}")
    counts = info.get("counts") or {}
    if counts:
        open_tasks = counts.get("open_tasks")
        total_tasks = counts.get("tasks")
        lines.append(f"tasks: {open_tasks if open_tasks is not None else '?'} open / "
                     f"{total_tasks if total_tasks is not None else '?'} total")
    shifts = info.get("shifts")
    if isinstance(shifts, dict):
        enabled = bool(shifts.get("enabled"))
        active = shifts.get("active") or "-"
        if enabled:
            nxt = _format_span(shifts.get("time_to_next_shift"))
            line = f"shifts: enabled (policy={shifts.get('policy', '?')}) active={active} next in {nxt}"
        else:
            line = "shifts: disabled"
        queued = shifts.get("queued")
        if queued:
            line += f" queued={queued}"
        lines.append(line)
    ssh = info.get("ssh")
    if isinstance(ssh, dict):
        pending = ssh.get("pending") or []
        state = "enabled" if ssh.get("enabled") else "disabled"
        lines.append(f"ssh: {state}, {len(pending)} pending")
    blog = info.get("blog")
    if isinstance(blog, dict):
        bcounts = blog.get("counts") or {}
        if isinstance(bcounts, dict) and bcounts:
            parts = ", ".join(f"{k}={v}" for k, v in bcounts.items())
            lines.append(f"blog: {parts}")
        else:
            lines.append(f"blog: {'enabled' if blog.get('enabled') else 'disabled'}")
    return "\n".join(lines)


# --- commands --------------------------------------------------------------------------


def cmd_init(args: argparse.Namespace) -> int:
    path = Path(args.path)
    if path.exists():
        print(f"{path} already exists; not overwriting.")
        return 1
    path.write_text(init_config_yaml())
    print(f"wrote {path}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .api import create_app
    roost = make_roost(args.config)
    app = create_app(roost)
    host = args.host or roost.cfg.server.host
    port = args.port or roost.cfg.server.port

    print(f"Roost serving on http://{host}:{port}  (birds: {', '.join(b.id for b in roost.cfg.birds)})",
          file=sys.stderr)
    uvicorn.run(app, host=host, port=port, log_level=args.log_level.lower())
    return 0


def cmd_acp(args: argparse.Namespace) -> int:
    from .acp_agent import run_acp_stdio
    roost = make_roost(args.config)
    socket_path = getattr(args, "socket", None)

    async def _main():
        await roost.start()
        try:
            if socket_path:
                from .acp_agent import run_acp_unix_socket
                await run_acp_unix_socket(roost, socket_path)
            else:
                await run_acp_stdio(roost)
        finally:
            await roost.stop()

    # never print to stdout: ACP uses it for JSON-RPC
    logging.basicConfig(level=getattr(logging, args.log_level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
    return 0


def cmd_mcp_serve(args: argparse.Namespace) -> int:
    """Run the thin MCP adapter over the Roost HTTP API (no config file needed)."""
    from .mcp_server import RoostClient, run_http, run_stdio
    client = RoostClient(base_url=args.url, token=args.token, session=args.session)
    if args.http:
        run_http(host=args.host, port=args.port, client=client)
    else:
        run_stdio(client)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    roost = make_roost(args.config)
    info = roost.room_info()
    if args.json:
        print(json.dumps(info, indent=2, default=str))
        return 0
    print(format_status(info))
    return 0


def cmd_workspace(args: argparse.Namespace) -> int:
    """`roost workspace list|show|add|remove` — manage agent workspaces."""
    import yaml

    sub = getattr(args, "workspace_cmd", None) or "list"
    if sub in ("list", "show"):
        cfg = load_config(args.config)
        birds_for: dict[str, list[str]] = {}
        for b in cfg.birds:
            wid = b.workspace
            if not wid:
                ch = cfg.channel(b.channel)
                wid = getattr(ch, "workspace", None) if ch is not None else None
            if wid:
                birds_for.setdefault(wid, []).append(b.id)

        def _info(w):
            return {"id": w.id, "name": w.display_name(), "root": w.root,
                    "description": w.description, "tools": w.tools,
                    "permissions": dict(w.permissions or {}),
                    "sandbox_profile": w.sandbox_profile, "model": w.model,
                    "env": sorted((w.env or {}).keys()),
                    "birds": birds_for.get(w.id, [])}

        if sub == "show":
            w = cfg.workspace(args.id)
            if w is None:
                print(f"no workspace {args.id!r}", file=sys.stderr)
                return 1
            info = _info(w)
            print(json.dumps(info, indent=2))
            return 0
        infos = [_info(w) for w in cfg.workspaces]
        if getattr(args, "json", False):
            print(json.dumps(infos, indent=2))
            return 0
        if not infos:
            print("No workspaces configured. Add one with `roost workspace add <id> <root>`.")
            return 0
        for i in infos:
            tools = ", ".join(i["tools"]) if i["tools"] else "bird default"
            birds = ", ".join(i["birds"]) or "-"
            print(f"- {i['id']} — {i['name']} ({i['root']}) tools: {tools} birds: {birds}")
        return 0

    # add / remove edit the raw YAML so other config fields are preserved verbatim
    cfg_path = Path(args.config)
    if not cfg_path.exists():
        print(f"config file not found: {cfg_path}", file=sys.stderr)
        return 1
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    wss = list(data.get("workspaces") or [])
    if sub == "remove":
        kept = [w for w in wss if str(w.get("id")) != args.id]
        if len(kept) == len(wss):
            print(f"no workspace {args.id!r} in {cfg_path}", file=sys.stderr)
            return 1
        data["workspaces"] = kept
    else:
        if any(str(w.get("id")) == args.id for w in wss):
            print(f"workspace {args.id!r} already exists in {cfg_path}", file=sys.stderr)
            return 1
        entry: dict[str, object] = {"id": args.id, "root": args.root}
        if args.name:
            entry["name"] = args.name
        if args.description:
            entry["description"] = args.description
        if args.tools:
            entry["tools"] = [t.strip() for t in args.tools.split(",") if t.strip()]
        if args.model:
            entry["model"] = args.model
        if args.sandbox_profile:
            entry["sandbox_profile"] = args.sandbox_profile
        perms: dict[str, object] = {}
        for kv in args.perm or []:
            if "=" not in kv:
                print(f"--perm expects KEY=VALUE, got {kv!r}", file=sys.stderr)
                return 1
            k, v = kv.split("=", 1)
            lv = v.strip().lower()
            perms[k.strip()] = (True if lv in ("true", "yes", "1", "on")
                                else False if lv in ("false", "no", "0", "off") else v.strip())
        if perms:
            entry["permissions"] = perms
        wss.append(entry)
        data["workspaces"] = wss
    # validate before writing
    from .config import config_from_dict
    from .setup import save_config_dict
    try:
        config_from_dict(data)
    except Exception as exc:
        print(f"invalid workspace config: {exc}", file=sys.stderr)
        return 1
    save_config_dict(data, cfg_path)
    print(f"{'removed' if sub == 'remove' else 'added'} workspace {args.id!r} in {cfg_path}")
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    import httpx
    cfg = load_config(args.config)
    url = args.url or _base_url(cfg)
    token = args.token or cfg.server.resolved_token()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    text = " ".join(args.text)
    r = httpx.post(f"{url}/api/messages", headers=headers,
                   json={"text": text, "channel": args.channel}, timeout=30.0)
    if r.status_code >= 400:
        print(f"HTTP {r.status_code}: {r.text[:300]}", file=sys.stderr)
        return 1
    out = r.json()
    if out.get("reply"):
        print(out["reply"])
    elif out.get("message"):
        print(f"posted #{out['message']['id']} (triggered: {', '.join(out.get('triggered') or []) or 'none'})")
    return 0


async def _run_oneshot(roost: Roost, text: str | None, bird: str | None, seconds: float | None) -> int:
    """One-shot run: do only what was asked, wait for it, print the feed, stop.

    The background scheduler is NOT started here — only the explicit trigger runs,
    so `roost run "@wren …"` does not nudge the other birds.
    """
    started = False
    try:
        if text:
            # the local CLI runs as the operator (it is the user's own process)
            from .auth import Identity
            operator = Identity(user_id="operator", name="operator", role="admin", source="key",
                                authenticated=True)
            out = await roost.post_message(text, identity=operator)
            if out.get("reply"):
                print(out["reply"])
            triggered = out.get("triggered") or []
            if triggered:
                started = True  # the mention already spawned the task(s)
            elif bird:
                bid = roost.commands._resolve_bird(bird) or bird
                await roost.trigger_bird(bid, reason="command", trigger_text=text)
                started = True
        elif bird:
            bid = roost.commands._resolve_bird(bird) or bird
            await roost.trigger_bird(bid, reason="command", trigger_text="")
            started = True
        else:
            await roost.scheduler.run_once()
            started = True
        if started:
            deadline = asyncio.get_event_loop().time() + (seconds or max(30.0, roost.cfg.run.activation_seconds * 2))
            while asyncio.get_event_loop().time() < deadline:
                pending = bool(roost._bg_tasks or roost.scheduler._in_flight)
                await roost.wait_background()
                if not pending and not roost._bg_tasks and not roost.scheduler._in_flight:
                    break
        for m in roost.store.list_messages(limit=50):
            print(f"[{m.ts}] {m.author_name}: {m.text}")
    finally:
        await roost.stop()
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    roost = make_roost(args.config)
    return asyncio.run(_run_oneshot(roost, args.text, args.bird, args.seconds))


async def _repl_local(roost: Roost, channel: str, *, poll_interval: float = 0.5) -> int:
    from .repl_remote import (
        CONTROL_ACTIONS,
        REPL_HELP,
        format_status_text,
        format_tasks_text,
        parse_slash,
    )

    await roost.start()
    loop = asyncio.get_running_loop()
    watermarks: dict[str, int] = {channel: roost.store.message_watermark()}

    async def printer():
        while True:
            ch = channel
            last = watermarks.get(ch, 0)
            rows = roost.store.list_messages(channel=ch, since_id=last)
            for m in rows:
                print(f"\n[{m.ts}] {m.author_name}: {m.text}")
                last = max(last, m.id or 0)
                watermarks[ch] = last
            await asyncio.sleep(poll_interval)

    ptask = asyncio.create_task(printer())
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
                    print(REPL_HELP, end="")
                elif cmd == "status":
                    print(format_status_text(roost.room_info()))
                elif cmd == "tasks":
                    print(format_tasks_text([roost._task_dict(t) for t in roost.list_tasks()]))
                elif cmd in CONTROL_ACTIONS:
                    if cmd == "pause":
                        roost.pause_all()
                    else:
                        roost.resume_all()
                    print(CONTROL_ACTIONS[cmd])
                elif cmd == "channel":
                    if not arg:
                        print(f"channel: {channel}  (usage: /channel <name>)")
                    else:
                        channel = arg
                        watermarks.setdefault(channel, roost.store.message_watermark())
                        print(f"channel: {channel}")
                else:
                    print(f"unknown command /{cmd} — try /help")
                continue
            out = await roost.post_message(line, channel=channel)
            if out.get("reply"):
                print(f"\n[roost] {out['reply']}")
    finally:
        ptask.cancel()
        await roost.stop()
    return 0


def cmd_repl(args: argparse.Namespace) -> int:
    if args.local:
        roost = make_roost(args.config)
        return asyncio.run(_repl_local(roost, args.channel))
    from .repl_remote import repl_remote
    cfg = load_config(args.config)
    url = args.url or _base_url(cfg)
    token = args.token or cfg.server.resolved_token()
    return asyncio.run(repl_remote(url, token, args.channel))


def _unit_template(roost_exec: str, config_path: str, framework_dir: str | None = None) -> str:
    """The systemd --user unit text for a roost at `config_path`."""
    fw = f"Environment=ROOST_FRAMEWORK_DIR={framework_dir}\n" if framework_dir else ""
    return f"""[Unit]
Description=Roost — persistent LLM agent room (HTTP API + scheduler)
Documentation=https://github.com/Vality/roost
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={Path(config_path).resolve().parent}
EnvironmentFile=-%h/.config/roost/env
Environment=PYTHONUNBUFFERED=1
{fw}ExecStart={roost_exec} --config {Path(config_path).resolve()} serve
Restart=on-failure
RestartSec=3
TimeoutStopSec=20
KillSignal=SIGINT

[Install]
WantedBy=default.target
"""


def _unit_paths(name: str = "roost") -> tuple[Path, Path]:
    base = Path.home() / ".config" / "systemd" / "user"
    return base / f"{name}.service", base


def cmd_install_service(args: argparse.Namespace) -> int:
    """Write (and optionally enable) the systemd --user unit for this roost."""
    cfg_path = Path(args.config).resolve()
    unit_path, unit_dir = _unit_paths(args.name)
    unit_dir.mkdir(parents=True, exist_ok=True)
    # NOTE: do NOT resolve() the venv paths — a venv's python is a symlink to the
    # system interpreter, and resolving it would point ExecStart at /usr/bin/roost.
    if args.python:
        roost_exec = str(Path(args.python).absolute())
    else:
        roost_exec = str(Path(sys.executable).absolute().parent / "roost")
    if not Path(roost_exec).exists():
        from shutil import which as _which
        roost_exec = _which("roost") or roost_exec
    unit_path.write_text(_unit_template(roost_exec, str(cfg_path)))
    print(f"wrote {unit_path}")
    print(f"  ExecStart: {roost_exec} --config {cfg_path} serve")
    print("  env file (optional): ~/.config/roost/env  (ROOST_TOKEN, ROOST_API_KEY, ...)")
    import shutil
    if not shutil.which("systemctl"):
        print("systemctl not found; enable the unit manually on a systemd host.")
        return 0
    import subprocess
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
    if args.enable:
        r = subprocess.run(["systemctl", "--user", "enable", "--now", f"{args.name}.service"],
                           check=False)
        print("enabled + started" if r.returncode == 0 else "could not enable/start the unit")
    else:
        print(f"enable it with: systemctl --user enable --now {args.name}.service")
    return 0


def format_doctor(checks: dict) -> str:
    """Human-readable rendering of the doctor checks dict."""
    lines: list[str] = []
    lines.append("Config")
    lines.append(f"  path: {checks.get('config_path')}")
    st = checks.get("store") or {}
    store_state = "ok" if st.get("writable") else "NOT WRITABLE"
    if st.get("exists"):
        store_line = (f"{st.get('path')} ({_human_bytes(int(st.get('size_bytes') or 0))}) [{store_state}]")
    else:
        store_line = f"{st.get('path')} (missing, will be created) [{store_state}]"
    lines.append(f"  store: {store_line}")
    if st.get("schema_version") is not None:
        lines.append(f"  store schema: v{st.get('schema_version')}  "
                     f"backup dir: {st.get('backup_dir') or '(n/a)'}")
    ret = st.get("retention") or {}
    if ret:
        cap = _human_bytes(int(ret.get("max_log_bytes") or 0))
        days = ret.get("retention_days")
        days_s = f"{days}d" if days else "off"
        over = " OVER CAP" if ret.get("over_cap") else ""
        lines.append(f"  retention: max_log_bytes={cap} ({ret.get('max_log_bytes')})  "
                     f"retention_days={days_s}{over}")
    lines.append(f"  default_model: {checks.get('default_model')}  "
                 f"default_provider: {checks.get('default_provider')}")
    lines.append(f"  context_size: {checks.get('context_size')}  "
                 f"prompt_budget_tokens: {checks.get('prompt_budget_tokens')}")
    auth = checks.get("auth") or {}
    key_state = "configured" if auth.get("operator_key_configured") else "not configured"
    lines.append(f"  operator key: {key_state}")
    lines.append(f"  roost: {checks.get('version')}  python: {checks.get('python')}")

    lines.append("Providers")
    providers = checks.get("providers") or {}
    if not providers:
        lines.append("  (none configured; implicit default "
                     f"{checks.get('provider_base_url')})")
    for name, base_url in providers.items():
        mark = " (default)" if name == checks.get("default_provider") else ""
        lines.append(f"  {name}: {base_url}{mark}")

    lines.append("Sandbox")
    profile = checks.get("sandbox_profile")
    effective = checks.get("sandbox_effective_profile")
    note = "ok" if profile == effective else f"falls back to {effective} (tool unavailable)"
    lines.append(f"  profile: {profile} [{note}]")

    lines.append("Tools")
    tools = checks.get("tools") or {}
    for name, present in tools.items():
        lines.append(f"  {name}: {'ok' if present else 'missing'}")

    lines.append("Service")
    svc = checks.get("service") or {}
    lines.append(f"  unit: {svc.get('unit_path')} "
                 f"[{'installed' if svc.get('installed') else 'not installed'}]")

    lines.append("Birds")
    birds = checks.get("birds") or []
    lines.append("  " + (", ".join(str(b) for b in birds) if birds else "(none)"))
    return "\n".join(lines)


def _utc_stamp() -> str:
    """UTC timestamp used in backup file names: YYYYmmdd-HHMMSS."""
    from datetime import UTC, datetime
    return datetime.now(UTC).strftime("%Y%m%d-%H%M%S")


def _default_backup_path(store_path: str) -> Path:
    p = Path(store_path).expanduser()
    return p.parent / "backups" / f"{p.stem}-{_utc_stamp()}.db"


def cmd_backup(args: argparse.Namespace) -> int:
    """`roost backup [--out PATH]`: snapshot the store without needing the server."""
    from .store import Store
    cfg = load_config(args.config)
    store_path = cfg.store_path
    if store_path == ":memory:":
        print("ERROR: the configured store is :memory: — nothing to back up", file=sys.stderr)
        return 1
    if not Path(store_path).expanduser().is_file():
        print(f"ERROR: store file not found: {store_path}", file=sys.stderr)
        return 1
    dest = Path(args.out).expanduser() if args.out else _default_backup_path(store_path)
    store = Store(store_path)
    try:
        out = store.backup(dest)
    finally:
        store.close()
    size = out.stat().st_size if out.exists() else 0
    print(f"backed up {store_path} -> {out} ({_human_bytes(size)})")
    return 0


def _inspect_backup(path: Path) -> dict[str, int] | None:
    """Open a candidate backup read-only and count its core rows; None if not a roost DB."""
    import sqlite3
    if not path.is_file():
        return None
    from urllib.parse import quote
    try:
        conn = sqlite3.connect("file:" + quote(str(path.resolve())) + "?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        try:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        except sqlite3.Error:
            return None
        if "messages" not in tables:
            return None
        counts: dict[str, int] = {}
        for table in ("messages", "tasks", "memories"):
            if table in tables:
                counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            else:
                counts[table] = 0
        return counts
    finally:
        conn.close()


def cmd_restore(args: argparse.Namespace) -> int:
    """`roost restore PATH [--yes]`: validate, save a safety copy, then restore."""
    from .store import Store
    cfg = load_config(args.config)
    store_path = cfg.store_path
    if store_path == ":memory:":
        print("ERROR: the configured store is :memory: — nothing to restore into", file=sys.stderr)
        return 1
    src = Path(args.path).expanduser()
    if not src.is_file():
        print(f"ERROR: backup file not found: {src}", file=sys.stderr)
        return 1
    counts = _inspect_backup(src)
    if counts is None:
        print(f"ERROR: not a roost backup: {src}", file=sys.stderr)
        return 1
    current = Path(store_path).expanduser()
    if current.is_file():
        print(f"backup: {src} (messages={counts['messages']}, tasks={counts['tasks']}, "
              f"memories={counts['memories']})")
        print(f"store:  {current}")
        if not args.yes:
            if not sys.stdin.isatty():
                print("ERROR: refusing to restore without --yes when stdin is not a terminal",
                      file=sys.stderr)
                return 1
            print("Replace the current store with this backup? [y/N] ", end="", flush=True)
            ans = sys.stdin.readline().strip().lower()
            if ans not in ("y", "yes"):
                print("restore cancelled")
                return 1
    store = Store(store_path)
    try:
        safety: Path | None = None
        if current.is_file():
            safety = current.with_name(f"{current.name}.pre-restore.{_utc_stamp()}.bak")
            store.backup(safety)
        store.restore(src)
    except (ValueError, FileNotFoundError, OSError) as exc:
        print(f"ERROR: restore failed: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()
    if safety is not None:
        print(f"safety copy: {safety}")
    print(f"restored {src} -> {current}")
    return 0


def cmd_maintenance(args: argparse.Namespace) -> int:
    """`roost maintenance [--json]`: run summaries, memory aging and retention now."""
    roost = make_roost(args.config)
    try:
        result = asyncio.run(_run_maintenance(roost))
    finally:
        try:
            roost.store.close()
        except Exception:
            pass
    if args.json:
        print(json.dumps(result, indent=2, default=str))
    else:
        print(f"summaries rebuilt: {result.get('summaries', 0)}")
        print(f"memories aged: {result.get('aged_memories', 0)}")
        print(f"messages pruned: {result.get('pruned_messages', 0)}")
        print(f"store size: {_human_bytes(int(result.get('store_bytes') or 0))} "
              f"({result.get('store_bytes', 0)} bytes)")
    return 0


async def _run_maintenance(roost: Roost) -> dict:
    try:
        return await roost.maintenance(force_summaries=True, force_prune=True)
    finally:
        try:
            await roost.stop()
        except Exception as exc:  # cleanup must not mask the maintenance result
            log.debug("roost.stop() during maintenance: %s", exc)


def cmd_doctor(args: argparse.Namespace) -> int:
    from . import __version__
    cfg = load_config(args.config)
    import shutil
    unit_path, _ = _unit_paths("roost")
    tools = {
        "bwrap": bool(shutil.which("bwrap")),
        "systemd-nspawn": bool(shutil.which("systemd-nspawn")),
        "sudo": bool(shutil.which("sudo")),
        "xvfb-run": bool(shutil.which("xvfb-run")),
        "Xvfb": bool(shutil.which("Xvfb")),
        "x11vnc": bool(shutil.which("x11vnc")),
        "systemctl": bool(shutil.which("systemctl")),
    }
    from .store import SCHEMA_VERSION
    checks = {
        "version": __version__,
        "python": sys.version.split()[0],
        "config_path": str(Path(args.config).resolve()),
        "store_path": cfg.store_path,
        "store": _store_checks(cfg.store_path, cfg.retention),
        # doctor never opens the store (no migration side effects); report what an open
        # would migrate to instead of live migrated_columns
        "migrations": {"schema_version_expected": SCHEMA_VERSION},
        "default_model": cfg.default_model,
        "default_provider": cfg.default_provider,
        "provider_base_url": cfg.get_provider().base_url,
        "providers": {name: prov.base_url for name, prov in cfg.providers.items()},
        "context_size": cfg.context_size_for(None),
        "prompt_budget_tokens": cfg.budget_tokens_for(None),
        "auth": {"operator_key_configured": bool(cfg.server.resolved_token())},
        "sandbox_profile": cfg.sandbox.profile,
        "sandbox_effective_profile": __import__("roost.sandbox", fromlist=["Sandbox"]).Sandbox(
            cfg.sandbox).effective_profile(),
        "tools": tools,
        "service": {"unit_path": str(unit_path), "installed": unit_path.is_file(),
                    "systemd_user_dir": str(unit_path.parent.is_dir())},
        "birds": [b.id for b in cfg.birds],
    }
    if args.json:
        print(json.dumps(checks, indent=2))
    else:
        print(format_doctor(checks))
    return 0


async def _setup_interview(roost: Roost, out_path: str, assume_yes: bool) -> int:
    """Terminal interview with the setup steward. Reads answers from stdin."""
    from .setup import StewardSession, save_config_dict, validate_config_dict

    session = StewardSession(roost.router, roost.cfg)
    loop = asyncio.get_running_loop()
    opener = ("Hello! I'm the setup steward. I'll help you design your roost team. What is the "
              "roost for — what should the birds work on, and what should it be called?")
    # the steward "speaks" first; the operator's first line is the answer to this
    session.history.append({"role": "assistant", "content": opener})
    print(f"steward: {opener}")

    async def read_line(prompt: str = "you: ") -> str | None:
        print(prompt, end="", flush=True)
        line = await loop.run_in_executor(None, sys.stdin.readline)
        return line.strip() if line else None

    line = await read_line()
    while True:
        if line is None:
            return 0
        if line in ("/quit", "/exit", "/cancel"):
            print("(setup cancelled; nothing written)")
            return 0
        if line in ("/show", ""):
            if line == "/show":
                print(session.summary())
            line = await read_line()
            continue
        if line in ("/fix",):
            reply = await session.fix()
        elif line in ("/save", "/write"):
            if session.draft is None:
                print("(no draft yet — answer the steward first)")
                line = await read_line()
                continue
            problems = validate_config_dict(session.draft)
            if problems:
                print("(the draft has problems:)\n- " + "\n- ".join(problems))
                line = await read_line()
                continue
            break
        else:
            reply = await session.send(line)
        print(f"steward: {reply}")
        if session.draft is not None and not validate_config_dict(session.draft):
            if assume_yes:
                break
            ans = await read_line("Write this config? [y/N] ")
            if ans and ans.lower() in ("y", "yes"):
                break
            line = await read_line()
            continue
        line = await read_line()
    if session.draft is None:
        return 1
    saved = save_config_dict(session.draft, out_path)
    print(f"wrote {saved}")
    return 0


def cmd_setup_check(path: str) -> int:
    """`roost setup --check PATH`: validate a config file without starting anything."""
    import yaml
    from pydantic import ValidationError

    from .config import config_from_dict
    from .setup import validate_config_dict

    p = Path(path).expanduser()
    if not p.is_file():
        print(f"INVALID: {p} does not exist (or is not a file)")
        return 1
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        print(f"INVALID: could not read YAML from {p}: {exc}")
        return 1
    if not isinstance(data, dict):
        kind = type(data).__name__
        print(f"INVALID: {p}: the config must be a YAML mapping at the top level (got {kind})")
        return 1
    problems = validate_config_dict(data)
    cfg = None
    if not problems:
        try:
            cfg = config_from_dict(data, base_dir=p.parent)
        except ValidationError as exc:
            for err in exc.errors():
                loc = ".".join(str(x) for x in err.get("loc", ())) or "(root)"
                problems.append(f"{loc}: {err.get('msg', 'invalid value')}")
        except Exception as exc:
            problems.append(f"could not build a RoostConfig: {exc}")
    if problems or cfg is None:
        if not problems:
            problems = ["could not build a RoostConfig"]
        print(f"{len(problems)} problem(s):")
        for prob in problems:
            print(f"- {prob}")
        return 1
    print(f"OK: {p} is a valid roost config ({len(cfg.birds)} birds, {len(cfg.channels)} channels)")
    return 0


def cmd_setup(args: argparse.Namespace) -> int:
    if getattr(args, "check", None):
        return cmd_setup_check(args.check)
    roost = make_roost(args.config)
    out = args.out or args.config
    # encourage interactive use: no scheduler, single steward conversation
    return asyncio.run(_setup_interview(roost, out, args.yes))


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    _setup_logging(args.log_level)
    fn = {
        "init": cmd_init, "serve": cmd_serve, "acp": cmd_acp, "status": cmd_status,
        "send": cmd_send, "run": cmd_run, "repl": cmd_repl, "doctor": cmd_doctor,
        "setup": cmd_setup, "install-service": cmd_install_service,
        "backup": cmd_backup, "restore": cmd_restore, "maintenance": cmd_maintenance,
        "workspace": cmd_workspace, "mcp-serve": cmd_mcp_serve,
    }.get(args.command)
    if fn is None:
        parser.print_help()
        return 1
    return fn(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
