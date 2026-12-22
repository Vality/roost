#!/usr/bin/env python3
"""Long-context probe: needle-in-a-haystack against any OpenAI-compatible endpoint.

Built for the question "does the 128k / 500k / 1M context path actually work?" —
works against the cloud LiteLLM endpoint (DeepSeek-Flash advertises 1M input), a
local vLLM endpoint, or anything OpenAI-compatible.

Usage:
    scripts/long_context_probe.py --base-url http://127.0.0.1:4000 \
        --model DeepSeek-Flash --contexts 32768,131072 --depths 0.25,0.75

    # cluster Qwen3 endpoint, thinking off
    scripts/long_context_probe.py --base-url http://192.168.0.67:8093 \
        --model /home/vality/models/Qwen3-32B-W4A16 --no-thinking \
        --contexts 8192,32768

Each trial puts one random hex code at a depth fraction of a ~N-token haystack built
from code-corpus filler lines, then asks for the code at temperature 0. The code is
random, so a hit cannot be a lucky guess. Reports per-point HIT/MISS, wall time, prompt
and completion tokens, and a summary table. The code is also checked against the
`reasoning` field when the endpoint sends one (never concatenated into content).

The haystack is ~3.5 chars/token, so the actual prompt token count reported by the
endpoint is the reliable size; the requested N is approximate.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
import urllib.error
import urllib.request

FILLER_LINES = [
    "The system reads the configuration, validates its fields, and writes the result to the log.",
    "A function returns early when the input is empty; otherwise it iterates the list and accumulates a sum.",
    "Each record carries an identifier, a timestamp and a status flag; the status is updated on every transition.",
    "If the cache is cold the request is forwarded to the backend, which computes the value and stores it.",
    "The scheduler picks the next task from the queue, runs it to completion and records its duration.",
    "Errors are logged with a stack trace and the caller receives a typed failure value.",
    "The parser consumes tokens until it reaches a delimiter, then emits the parsed node.",
    "On shutdown the worker drains the pending queue, closes the socket and marks itself unready.",
    "A retry loop backs off exponentially, capped at thirty seconds, before giving up.",
    "The serializer walks the object graph depth first and writes each field in a stable order.",
    "The queue manager compares the arrival timestamp with the deadline and drops expired entries.",
    "A worker pool sizes itself from the number of cores unless an explicit limit is configured.",
]
NEEDLE = ("IMPORTANT NOTE: the secret access code for this document is {code}. "
          "Remember this code; you will be asked for it at the end.")
QUERY = ("What is the secret access code for this document? "
         "Answer with the code only, nothing else.")


def build_haystack(n_tokens: int, depth: float, code: str, rng: random.Random) -> str:
    target_chars = int(n_tokens * 3.5)
    needle = NEEDLE.format(code=code)
    at = int(target_chars * depth)
    out: list[str] = []
    total = 0
    placed = False
    while total < target_chars:
        if not placed and total >= at:
            out.append(needle)
            total += len(needle) + 1
            placed = True
        line = rng.choice(FILLER_LINES)
        out.append(line)
        total += len(line) + 1
    if not placed:
        out.append(needle)
    return "\n".join(out)


def ask(base_url: str, model: str, prompt: str, max_tokens: int, timeout: float,
        no_thinking: bool, api_key: str = "sk-local") -> dict:
    body: dict = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0,
    }
    if no_thinking:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        base_url.rstrip("/") + "/v1/chat/completions", data=data,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {api_key}"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.load(r)
    dt = time.time() - t0
    c = (d.get("choices") or [{}])[0]
    m = c.get("message") or {}
    u = d.get("usage") or {}
    return {
        "seconds": round(dt, 2),
        "content": m.get("content") or "",
        "reasoning": m.get("reasoning_content") or m.get("reasoning") or "",
        "completion_tokens": u.get("completion_tokens", 0),
        "prompt_tokens": u.get("prompt_tokens", 0),
        "finish_reason": c.get("finish_reason"),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base-url", default="http://127.0.0.1:4000")
    ap.add_argument("--model", default="DeepSeek-Flash")
    ap.add_argument("--api-key", default="sk-local")
    ap.add_argument("--contexts", default="32768,131072",
                    help="comma-separated approximate haystack sizes in tokens")
    ap.add_argument("--depths", default="0.25,0.75",
                    help="comma-separated depth fractions (0.0 = start, 0.95 = near end)")
    ap.add_argument("--max-tokens", type=int, default=64)
    ap.add_argument("--timeout", type=float, default=1800.0)
    ap.add_argument("--no-thinking", action="store_true",
                    help="send chat_template_kwargs.enable_thinking=false (Qwen3 local)")
    ap.add_argument("--label", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--md-out", default=None)
    args = ap.parse_args()

    label = args.label or f"{args.model}@{args.base_url}"
    rng = random.Random(1234)
    out: dict = {"label": label, "base_url": args.base_url, "model": args.model,
                 "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                 "results": []}
    lines: list[str] = [f"## long-context probe — {label}", "",
                        f"- base: {args.base_url}  model: {args.model}  "
                        f"no_thinking={args.no_thinking}", "",
                        "| requested ctx | depth | result | prompt tok | comp tok | sec |",
                        "|---|---|---|---|---|---|"]
    hits = 0
    total = 0
    for ctx in [int(x) for x in args.contexts.split(",") if x.strip()]:
        for depth in [float(x) for x in args.depths.split(",") if x.strip()]:
            code = f"{rng.getrandbits(24):06x}"
            prompt = build_haystack(ctx, depth, code, rng) + "\n\n" + QUERY
            total += 1
            try:
                res = ask(args.base_url, args.model, prompt, args.max_tokens,
                          args.timeout, args.no_thinking, args.api_key)
                found_c = code in res["content"]
                found_r = code in res["reasoning"]
                found = found_c or found_r
                hits += int(found)
                row = {"ctx": ctx, "depth": depth, "code": code, "found": found,
                       "found_in_content": found_c, "found_in_reasoning": found_r,
                       **{k: res[k] for k in ("seconds", "prompt_tokens",
                                              "completion_tokens", "finish_reason")},
                       "content": res["content"][:200],
                       "reasoning_tail": res["reasoning"][-200:]}
                lines.append(f"| {ctx} | {depth:.2f} | {'HIT' if found else 'MISS'} | "
                             f"{res['prompt_tokens']} | {res['completion_tokens']} | "
                             f"{res['seconds']} |")
                print(f"[{label}] ctx={ctx:<8} depth={depth:.2f} "
                      f"{'HIT ' if found else 'MISS'} code={code} "
                      f"prompt={res['prompt_tokens']} comp={res['completion_tokens']} "
                      f"{res['seconds']}s finish={res['finish_reason']}", flush=True)
            except Exception as exc:  # noqa: BLE001 - report and keep going
                row = {"ctx": ctx, "depth": depth, "code": code, "found": False,
                       "error": repr(exc)[:200]}
                lines.append(f"| {ctx} | {depth:.2f} | ERROR | | | |")
                print(f"[{label}] ctx={ctx:<8} depth={depth:.2f} ERROR {exc!r}",
                      flush=True)
            out["results"].append(row)
    out["hits"] = hits
    out["total"] = total
    out["finished"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    lines += ["", f"**{hits}/{total} HIT**"]
    md = "\n".join(lines) + "\n"
    print(md)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=1)
    if args.md_out:
        with open(args.md_out, "w", encoding="utf-8") as f:
            f.write(md)
    return 0 if hits == total else 1


if __name__ == "__main__":
    sys.exit(main())
