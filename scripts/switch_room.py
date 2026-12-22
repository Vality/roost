#!/usr/bin/env python3
"""Switch the deployed room's primary endpoint/model and restart the service.

Operator helper for the deployed roost.yaml (~/.config/roost/roost.yaml). It edits the
`node` provider's base_url/context and the `primary` route's model (keeping the
fallback list), writes a timestamped backup first, restarts roost.service when asked,
and runs the room-health check.

Usage:
    scripts/switch_room.py --base-url http://192.168.0.67:8097 \
        --model /mnt/nas/models/DeepSeek-V4.1-Flash-1214-Uncensored-W4A16
    scripts/switch_room.py --base-url http://192.168.0.67:8093 \
        --model /home/vality/models/Qwen3-32B-W4A16 --context-size 32768
    scripts/switch_room.py --show
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

import yaml

DEFAULT_CFG = Path.home() / ".config" / "roost" / "roost.yaml"


def show(cfg: dict) -> None:
    prov = cfg.get("providers", {}).get("node", {})
    route = cfg.get("model_routes", {}).get("primary", {})
    print(f"node provider: base_url={prov.get('base_url')} context_size={prov.get('context_size')} "
          f"context_auto={prov.get('context_auto')} extra_body={prov.get('extra_body')}")
    print(f"primary route: provider={route.get('provider')} model={route.get('model')} "
          f"fallbacks={route.get('fallbacks')}")
    print(f"default: {cfg.get('default_provider')}/{cfg.get('default_model')}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=str(DEFAULT_CFG))
    ap.add_argument("--base-url", help="new base_url for the `node` provider")
    ap.add_argument("--model", help="new model id for the `primary` route")
    ap.add_argument("--context-size", type=int, default=None,
                    help="explicit context_size (None -> keep; use --context-auto to detect)")
    ap.add_argument("--context-auto", action="store_true",
                    help="adopt the endpoint's advertised max_model_len at start")
    ap.add_argument("--no-thinking", action="store_true",
                    help="set extra_body.chat_template_kwargs.enable_thinking=false")
    ap.add_argument("--thinking", action="store_true",
                    help="remove extra_body.chat_template_kwargs.enable_thinking")
    ap.add_argument("--fallback", action="append", default=None,
                    help="replace the primary route's fallback list (repeatable)")
    ap.add_argument("--no-restart", action="store_true")
    ap.add_argument("--show", action="store_true")
    args = ap.parse_args()

    p = Path(args.config)
    cfg = yaml.safe_load(p.read_text())
    if args.show:
        show(cfg)
        return 0
    if not (args.base_url or args.model or args.context_size or args.context_auto
            or args.no_thinking or args.thinking or args.fallback):
        ap.error("nothing to change; give --base-url/--model/... or --show")

    backup = p.with_name(p.name + f".bak.pre-switch-{time.strftime('%H%M%S')}")
    shutil.copy2(p, backup)

    node = cfg.setdefault("providers", {}).setdefault("node", {})
    route = cfg.setdefault("model_routes", {}).setdefault("primary", {})
    route.setdefault("provider", "node")
    if args.base_url:
        node["base_url"] = args.base_url
    if args.context_size is not None:
        node["context_size"] = int(args.context_size)
    if args.context_auto:
        node["context_auto"] = True
    elif args.context_size is not None:
        node["context_auto"] = False
    if args.no_thinking:
        eb = node.setdefault("extra_body", {})
        eb.setdefault("chat_template_kwargs", {})["enable_thinking"] = False
    if args.thinking:
        eb = node.get("extra_body") or {}
        ctk = eb.get("chat_template_kwargs") or {}
        ctk.pop("enable_thinking", None)
        if not ctk:
            eb.pop("chat_template_kwargs", None)
        if not eb:
            node.pop("extra_body", None)
    if args.model:
        route["model"] = args.model
    if args.fallback is not None:
        route["fallbacks"] = list(args.fallback)

    p.write_text(yaml.safe_dump(cfg, sort_keys=False))
    print(f"updated {p} (backup: {backup})")
    show(cfg)

    if not args.no_restart:
        r = subprocess.run(["systemctl", "--user", "restart", "roost.service"],
                           capture_output=True, text=True)
        print("restart:", r.returncode, r.stderr.strip()[:200])
        time.sleep(3)
        h = Path(__file__).with_name("room-health.sh")
        if h.exists():
            subprocess.run(["bash", str(h)])
    return 0


if __name__ == "__main__":
    sys.exit(main())
