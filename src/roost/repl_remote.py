"""Remote REPL: talks to a running Roost server over HTTP (poll feed, POST messages)."""

from __future__ import annotations

import asyncio
import sys

import httpx


async def repl_remote(url: str, token: str | None, channel: str = "general") -> int:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    base = url.rstrip("/")
    last_id = 0

    async def poll(client: httpx.AsyncClient):
        nonlocal last_id
        while True:
            try:
                r = await client.get(f"{base}/api/messages",
                                     params={"channel": channel, "limit": 50, **({"since_id": last_id} if last_id else {})},
                                     headers=headers, timeout=10.0)
                if r.status_code == 200:
                    for m in r.json().get("messages", []):
                        mid = int(m.get("id") or 0)
                        if mid > last_id:
                            last_id = mid
                            print(f"\n[{m['ts']}] {m['author_name']}: {m['text']}", flush=True)
            except Exception:
                pass
            await asyncio.sleep(0.8)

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
                if line in ("/quit", "/exit"):
                    break
                try:
                    r = await client.post(f"{base}/api/messages", headers=headers,
                                          json={"text": line, "channel": channel}, timeout=30.0)
                    if r.status_code == 200:
                        out = r.json()
                        if out.get("reply"):
                            print(f"[roost] {out['reply']}", flush=True)
                    else:
                        print(f"[error {r.status_code}] {r.text[:200]}", flush=True)
                except Exception as exc:
                    print(f"[error] {exc}", flush=True)
        finally:
            task.cancel()
    return 0
