"""Roost CLI: serve, acp, status, send, run, repl, init."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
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

    sp = sub.add_parser("install-service",
                        help="install the systemd --user unit for this roost (no root needed)")
    sp.add_argument("--name", default="roost", help="unit name (default: roost)")
    sp.add_argument("--python", default=None,
                    help="path to the roost venv python (default: sys.executable)")
    sp.add_argument("--enable", action="store_true", help="also enable + start the unit now")

    sp = sub.add_parser("setup", help="interactive team builder: interview the steward and write a roost.yaml")
    sp.add_argument("--out", default=None, help="where to write the config (default: --config path)")
    sp.add_argument("--yes", action="store_true", help="write without asking for confirmation")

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


def cmd_status(args: argparse.Namespace) -> int:
    roost = make_roost(args.config)
    info = roost.room_info()
    if args.json:
        print(json.dumps(info, indent=2, default=str))
        return 0
    print(f"Roost '{info['name']}'  mode={info['mode']}  running={info['running']}  "
          f"paused_all={info['paused_all']}")
    print(f"mission: {info['mission'] or '(none)'}")
    print(f"messages: {info['message_count']}")
    for b in info["birds"]:
        h = b.get("health") or {}
        mark = "ok" if h.get("healthy") else f"! {h.get('reason')}"
        print(f"  - {b['name']:<10} [{b['id']:<10}] role={b['role']:<8} model={b['model']:<24} "
              f"state={b['state']:<9} {mark}")
        if b.get("intent"):
            print(f"      doing: {b['intent']}")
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


async def _repl_local(roost: Roost, channel: str) -> int:
    await roost.start()
    loop = asyncio.get_running_loop()
    last = roost.store.message_watermark()

    async def printer():
        nonlocal last
        while True:
            rows = roost.store.list_messages(channel=channel, since_id=last)
            for m in rows:
                print(f"\n[{m.ts}] {m.author_name}: {m.text}")
                last = max(last, m.id or 0)
            await asyncio.sleep(0.5)

    ptask = asyncio.create_task(printer())
    try:
        while True:
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            if line in ("/quit", "/exit"):
                break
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


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    import shutil
    unit_path, _ = _unit_paths("roost")
    checks = {
        "config_path": str(Path(args.config).resolve()),
        "store_path": cfg.store_path,
        "default_model": cfg.default_model,
        "default_provider": cfg.default_provider,
        "provider_base_url": cfg.get_provider().base_url,
        "context_size": cfg.context_size_for(None),
        "prompt_budget_tokens": cfg.budget_tokens_for(None),
        "sandbox_profile": cfg.sandbox.profile,
        "sandbox_effective_profile": __import__("roost.sandbox", fromlist=["Sandbox"]).Sandbox(
            cfg.sandbox).effective_profile(),
        "tools": {
            "bwrap": bool(shutil.which("bwrap")),
            "systemd-nspawn": bool(shutil.which("systemd-nspawn")),
            "sudo": bool(shutil.which("sudo")),
            "xvfb-run": bool(shutil.which("xvfb-run")),
            "Xvfb": bool(shutil.which("Xvfb")),
            "x11vnc": bool(shutil.which("x11vnc")),
            "systemctl": bool(shutil.which("systemctl")),
        },
        "service": {"unit_path": str(unit_path), "installed": unit_path.is_file(),
                    "systemd_user_dir": str(unit_path.parent.is_dir())},
        "birds": [b.id for b in cfg.birds],
    }
    print(json.dumps(checks, indent=2))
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


def cmd_setup(args: argparse.Namespace) -> int:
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
    }.get(args.command)
    if fn is None:
        parser.print_help()
        return 1
    return fn(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
