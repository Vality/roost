"""Harness benchmark: measure a model endpoint raw and inside a live Roost room.

Two layers, independent so either can be re-run alone:

1. `raw` — OpenAI-compatible endpoint throughput: sequential latency and aggregate
   tokens/s at concurrency 1..N (default cap 4), plus a tool-call round trip so a
   backend without tool-call support is caught up front.
2. `room` — a fresh in-memory Roost with 3 birds (wren/sparrow/magpie) pointed at the
   endpoint: seeds one task, triggers each bird, and records per-activation wall time,
   turns, tool calls, prompt/completion tokens, estimated tok/s, cache-hit ratio,
   outcome, each bird's degeneracy score, task-board progress and the feed.

Writes JSON (`--out`) with everything measured and a concise markdown summary.

Usage:
    .venv/bin/python scripts/bench_harness.py \
        --base-url http://192.168.0.67:8093/v1 \
        --model /home/vality/models/Qwen3-32B-W4A16 \
        --label cluster-qwen3-32b --concurrency 1,2,4 --nudges 2 \
        --out /var/tmp/bench-cluster.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

RAW_PROMPT = "Explain in three short sentences why write-ahead logging helps a database survive a crash."


def _post(base_url: str, payload: dict, timeout: float) -> tuple[dict | None, float, str | None]:
    import httpx

    t = time.time()
    try:
        r = httpx.post(f"{base_url.rstrip('/')}/v1/chat/completions", json=payload, timeout=timeout)
        dt = time.time() - t
        if r.status_code >= 400:
            return None, dt, f"HTTP {r.status_code}: {r.text[:200]}"
        return r.json(), dt, None
    except Exception as exc:  # noqa: BLE001
        return None, time.time() - t, f"{type(exc).__name__}: {exc}"[:200]


def raw_bench(base_url: str, model: str, concurrencies: list[int], per_conc: int,
              max_tokens: int, timeout: float, no_thinking: bool = False) -> dict:
    """Sequential and concurrent chat completions; returns tokens/s and latencies."""
    base = {"model": model, "messages": [{"role": "user", "content": RAW_PROMPT}],
            "max_tokens": max_tokens, "temperature": 0.2}
    if no_thinking:
        base["chat_template_kwargs"] = {"enable_thinking": False}

    # probe: does the endpoint accept tools at all?
    tools = [{"type": "function", "function": {
        "name": "say", "description": "Post a message to the room",
        "parameters": {"type": "object", "properties": {"text": {"type": "string"}},
                       "required": ["text"]}}}]
    probe_payload = {"model": model, "messages": [{"role": "user", "content": "Use the say tool to say hello."}],
                     "tools": tools, "max_tokens": 120, "temperature": 0.0}
    if no_thinking:
        probe_payload["chat_template_kwargs"] = {"enable_thinking": False}
    probe, pdt, perr = _post(base_url, probe_payload, timeout)
    tool_probe: dict = {"ok": False, "seconds": round(pdt, 2), "error": perr}
    if probe is not None:
        msg = ((probe.get("choices") or [{}])[0]).get("message") or {}
        calls = msg.get("tool_calls") or []
        tool_probe["ok"] = bool(calls)
        tool_probe["tool_call"] = [c.get("function", {}).get("name") for c in calls]
        tool_probe["content_head"] = (msg.get("content") or "")[:120]

    out: dict = {"tool_probe": tool_probe, "concurrency": []}
    for c in concurrencies:
        n = c * per_conc

        def one(_i: int) -> dict:
            data, dt, err = _post(base_url, base, timeout)
            if err:
                return {"ok": False, "dt": dt, "err": err}
            u = (data or {}).get("usage") or {}
            return {"ok": True, "dt": dt, "prompt_tokens": u.get("prompt_tokens", 0),
                    "completion_tokens": u.get("completion_tokens", 0),
                    "cached_tokens": (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0)}

        async def run_batch(conc: int = c, total: int = n) -> list[dict]:
            sem = asyncio.Semaphore(conc)

            async def guarded(i: int) -> dict:
                async with sem:
                    return await asyncio.to_thread(one, i)

            return await asyncio.gather(*(guarded(i) for i in range(total)))

        t0 = time.time()
        try:
            results = asyncio.run(run_batch())
        except RuntimeError:
            # already inside a loop (should not happen in this script)
            results = [one(i) for i in range(n)]
        wall = time.time() - t0
        ok = [r for r in results if r["ok"]]
        errs: dict[str, int] = {}
        for r in results:
            if not r["ok"]:
                errs[str(r.get("err"))[:80]] = errs.get(str(r.get("err"))[:80], 0) + 1
        entry: dict = {"concurrency": c, "requests": n, "ok": len(ok), "wall_seconds": round(wall, 2),
                       "errors": errs}
        if ok:
            lats = sorted(r["dt"] for r in ok)
            comp = sum(r["completion_tokens"] for r in ok)
            prompt = sum(r["prompt_tokens"] for r in ok)
            entry.update({
                "latency_p50": round(statistics.median(lats), 2),
                "latency_max": round(lats[-1], 2),
                "completion_tokens": comp, "prompt_tokens": prompt,
                "aggregate_tok_s": round(comp / wall, 1),
                "per_request_tok_s": round(comp / wall / c, 1),
            })
        out["concurrency"].append(entry)
    return out


async def room_bench(base_url: str, model: str, nudges: int, out_path: str | None,
                     tool_calls_limit: int, turns_limit: int, activation_seconds: int,
                     context_size: int, max_output_tokens: int,
                     birds: list[str] | None = None, no_thinking: bool = False,
                     sampling: dict | None = None) -> dict:
    """Run a small live Roost trial and return structured metrics."""
    from roost.config import ClassifierConfig, SandboxConfig, default_config
    from roost.core import Roost

    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.providers["local"].base_url = base_url
    cfg.providers["local"].context_size = context_size
    cfg.providers["local"].max_output_tokens = max_output_tokens
    if no_thinking:
        # match the deployed local-inference setup (Qwen3 on vLLM): turn reasoning off
        cfg.providers["local"].extra_body = {"chat_template_kwargs": {"enable_thinking": False}}
    if sampling:
        # extra request-body fields (e.g. temperature / top_p / top_k / repetition_penalty);
        # merged into the provider's extra_body so they apply to every room turn
        eb = dict(cfg.providers["local"].extra_body or {})
        eb.update(sampling)
        cfg.providers["local"].extra_body = eb
    cfg.default_model = model
    cfg.classifier = ClassifierConfig(enabled=False)
    wd = tempfile.mkdtemp(prefix="roost-bench-", dir="/var/tmp")
    cfg.sandbox = SandboxConfig(profile="none", timeout_seconds=20, workdir_root=wd)
    cfg.channels[0].cwd = wd
    cfg.run.default_interval_seconds = 3600
    cfg.run.activation_seconds = activation_seconds
    # a slow long-context endpoint needs more than the 180 s default per turn;
    # the activation budget already bounds the whole run
    cfg.run.turn_timeout_seconds = float(activation_seconds)
    cfg.run.max_turns_per_activation = turns_limit
    cfg.run.max_tool_calls_per_activation = tool_calls_limit
    cfg.mission = ("Keep the roost's task board honest: pick one small concrete task from the board, "
                   "do it or make real progress on it, and post one short, specific report to the room. "
                   "Do not repeat yourself; prefer acting over talking.")
    chosen = birds or ["wren", "sparrow", "magpie"]
    cfg.birds = [b for b in cfg.birds if b.id in chosen]
    for b in cfg.birds:
        b.nudge = {}
        b.model = model

    r = Roost(cfg)
    activations: list[dict] = []
    try:
        # the same two seeded tasks for every configuration; in a solo room both go to
        # the one bird so the comparison is like-for-like
        solo = len(chosen) == 1
        await r.add_task(
            "Write a one-line haiku about a bird and add it as a note on this task",
            description="Use task_update to mark in_progress, then add your haiku as a note and mark done.",
            assignee=chosen[0] if solo else "wren", priority=1, labels=["bench", "writing"],
            due_at="24h", author_id="operator")
        await r.add_task(
            "Find one concrete improvement to this task description and append it as a note",
            description="Short and original; one note is enough.",
            assignee=chosen[0] if solo else "sparrow", priority=2, labels=["bench"],
            author_id="operator")

        for i in range(nudges):
            for bird in chosen:
                t0 = time.time()
                res = await r.trigger_bird(bird, reason="nudge")
                # a mention from another bird may have spawned a background activation of
                # this bird already; let it finish, then retry the nudge once if skipped.
                await r.wait_background()
                if res.outcome == "skipped":
                    res = await r.trigger_bird(bird, reason="nudge")
                    await r.wait_background()
                dt = time.time() - t0
                usage = res.usage
                rec = {
                    "round": i + 1, "bird": bird, "outcome": res.outcome,
                    "turns": getattr(res, "turns", 0), "tool_calls": getattr(res, "tool_calls", 0),
                    "wall_seconds": round(dt, 2),
                    "prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens,
                    "cached_tokens": usage.cached_tokens,
                    "completion_tok_s": round(usage.completion_tokens / dt, 2) if dt > 0 else None,
                    "final_text": (res.text or "")[:200],
                }
                activations.append(rec)

        feed = r.store.list_messages()
        bird_posts = [m for m in feed if m.author_type == "bird"]
        texts = [m.text.strip() for m in bird_posts if m.text.strip()]
        board = []
        for task in r.list_tasks():
            board.append({
                "id": task.id, "title": task.title, "status": task.status,
                "assignee": task.assignee, "notes": [n["text"][:200] for n in task.notes],
            })
        health = {}
        for b in chosen:
            h = r.bird_health(b)
            if h is not None:
                health[b] = {"state": h.state, "healthy": h.healthy, "score": round(h.score, 2),
                             "turns": h.turn_count, "errors": h.error_count}
        usage_agg = r.store.usage_summary()
        result = {
            "model": model, "base_url": base_url, "nudges": nudges,
            "activations": activations,
            "totals": {
                "activations": len(activations),
                "turns": sum(a["turns"] for a in activations),
                "tool_calls": sum(a["tool_calls"] for a in activations),
                "wall_seconds": round(sum(a["wall_seconds"] for a in activations), 1),
                "prompt_tokens": sum(a["prompt_tokens"] for a in activations),
                "completion_tokens": sum(a["completion_tokens"] for a in activations),
                "cached_tokens": sum(a["cached_tokens"] for a in activations),
                "bird_posts": len(bird_posts),
                "distinct_posts": len(set(texts)),
                "tokens_per_post": round(
                    sum(a["completion_tokens"] for a in activations) / max(len(bird_posts), 1), 1),
            },
            "feed": [{"ts": m.ts, "author": m.author_name, "type": m.author_type,
                      "trigger": m.trigger, "text": m.text[:400]} for m in feed],
            "board": board,
            "health": health,
            "usage_summary": usage_agg,
        }
    finally:
        await r.stop()
    if out_path:
        Path(out_path).write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    return result


def render_markdown(label: str, raw: dict | None, room: dict | None) -> str:
    lines = [f"## {label}", ""]
    if raw:
        tp = raw["tool_probe"]
        lines.append(f"- tool-call probe: ok={tp['ok']} in {tp['seconds']}s "
                     f"{'' if tp['ok'] else '— ' + str(tp.get('error'))[:160]}")
        if tp["ok"]:
            lines.append(f"  - tool calls returned: {tp.get('tool_call')}")
        lines.append("")
        lines.append("| concurrency | requests | ok | wall s | p50 s | max s | agg tok/s | per-req tok/s | prompt tok | completion tok |")
        lines.append("|---|---|---|---|---|---|---|---|---|---|")
        for c in raw["concurrency"]:
            lines.append(
                f"| {c['concurrency']} | {c['requests']} | {c['ok']} | {c['wall_seconds']} | "
                f"{c.get('latency_p50', '-')} | {c.get('latency_max', '-')} | "
                f"{c.get('aggregate_tok_s', '-')} | {c.get('per_request_tok_s', '-')} | "
                f"{c.get('prompt_tokens', '-')} | {c.get('completion_tokens', '-')} |")
        lines.append("")
    if room:
        tot = room["totals"]
        lines.append(f"- room trial: {tot['activations']} activations, {tot['turns']} turns, "
                     f"{tot['tool_calls']} tool calls, {tot['bird_posts']} posts "
                     f"({tot['distinct_posts']} distinct), {tot['wall_seconds']}s total")
        lines.append(f"- tokens: prompt {tot['prompt_tokens']}, completion {tot['completion_tokens']}, "
                     f"cached {tot['cached_tokens']}, completion tokens per bird post "
                     f"{tot['tokens_per_post']}")
        lines.append("")
        lines.append("| round | bird | outcome | turns | tools | wall s | prompt tok | completion tok | cached tok | comp tok/s |")
        lines.append("|---|---|---|---|---|---|---|---|---|---|")
        for a in room["activations"]:
            lines.append(
                f"| {a['round']} | {a['bird']} | {a['outcome']} | {a['turns']} | {a['tool_calls']} | "
                f"{a['wall_seconds']} | {a['prompt_tokens']} | {a['completion_tokens']} | "
                f"{a['cached_tokens']} | {a['completion_tok_s']} |")
        lines.append("")
        lines.append("Board:")
        for b in room["board"]:
            lines.append(f"- #{b['id']} [{b['status']}] {b['title']} @{b['assignee']} — notes: {len(b['notes'])}")
        lines.append("")
        lines.append("Health: " + ", ".join(f"{k} {v['state']} score={v['score']}"
                                              for k, v in room["health"].items()))
        lines.append("")
        lines.append("Feed:")
        for m in room["feed"]:
            lines.append(f"- [{m['ts']}] {m['author']} ({m['type']}/{m['trigger']}): {m['text'][:240]}")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base-url", default=os.environ.get("ROOST_LIVE_BASE_URL", "http://127.0.0.1:4000"))
    p.add_argument("--model", default=os.environ.get("ROOST_LIVE_MODEL", "DeepSeek-Flash"))
    p.add_argument("--label", default=None)
    p.add_argument("--concurrency", default="1,2,4")
    p.add_argument("--per-conc", type=int, default=2)
    p.add_argument("--raw-max-tokens", type=int, default=160)
    p.add_argument("--raw-timeout", type=float, default=180.0)
    p.add_argument("--skip-raw", action="store_true")
    p.add_argument("--skip-room", action="store_true")
    p.add_argument("--nudges", type=int, default=1)
    p.add_argument("--birds", default="wren,sparrow,magpie",
                   help="comma-separated bird ids to include in the room trial")
    p.add_argument("--turns", type=int, default=10)
    p.add_argument("--tool-calls", type=int, default=12)
    p.add_argument("--activation-seconds", type=int, default=180)
    p.add_argument("--context-size", type=int, default=8192)
    p.add_argument("--max-output-tokens", type=int, default=1024)
    p.add_argument("--no-thinking", action="store_true",
                   help="send chat_template_kwargs.enable_thinking=false (Qwen3 local endpoints)")
    p.add_argument("--temp", type=float, default=None,
                   help="room trial sampling temperature (merged into extra_body)")
    p.add_argument("--top-p", type=float, default=None, help="room trial top_p")
    p.add_argument("--top-k", type=int, default=None, help="room trial top_k")
    p.add_argument("--repetition-penalty", type=float, default=None,
                   help="room trial repetition_penalty")
    p.add_argument("--out", default=None)
    p.add_argument("--md-out", default=None)
    a = p.parse_args()

    label = a.label or f"{a.model} @ {a.base_url}"
    raw = None
    if not a.skip_raw:
        conc = [int(x) for x in a.concurrency.split(",") if x.strip()]
        raw = raw_bench(a.base_url, a.model, conc, a.per_conc, a.raw_max_tokens, a.raw_timeout,
                        no_thinking=a.no_thinking)
    room = None
    if not a.skip_room:
        sampling = {}
        if a.temp is not None:
            sampling["temperature"] = a.temp
        if a.top_p is not None:
            sampling["top_p"] = a.top_p
        if a.top_k is not None:
            sampling["top_k"] = a.top_k
        if a.repetition_penalty is not None:
            sampling["repetition_penalty"] = a.repetition_penalty
        room = asyncio.run(room_bench(a.base_url, a.model, a.nudges, None, a.tool_calls,
                                      a.turns, a.activation_seconds, a.context_size,
                                      a.max_output_tokens,
                                      birds=[x.strip() for x in a.birds.split(",") if x.strip()],
                                      no_thinking=a.no_thinking,
                                      sampling=sampling or None))
    payload = {"label": label, "base_url": a.base_url, "model": a.model,
               "raw": raw, "room": room}
    md = render_markdown(label, raw, room)
    print(md)
    if a.out:
        Path(a.out).write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        print(f"\nwrote {a.out}")
    if a.md_out:
        Path(a.md_out).write_text(md + "\n", encoding="utf-8")
        print(f"wrote {a.md_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
