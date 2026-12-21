"""Sprint 4 live calibration run: watch the tuned prompt + the task board in action.

Starts an in-memory roost against local LiteLLM (DeepSeek-Flash), gives two birds a
small mission and a seeded task with a due date and a label, lets them take two
nudges each, prints the feed, the board, token usage and each bird's degeneracy
score, and writes a markdown transcript to `--out`.

Usage:
    .venv/bin/python scripts/calibrate.py --out /var/tmp/roost-calibration.md
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

LITELLM = os.environ.get("ROOST_LIVE_BASE_URL", "http://127.0.0.1:4000")
MODEL = os.environ.get("ROOST_LIVE_MODEL", "DeepSeek-Flash")
CONTEXT = int(os.environ.get("ROOST_LIVE_CONTEXT_SIZE", "32768"))
ACTIVATION = int(os.environ.get("ROOST_LIVE_ACTIVATION_SECONDS", "120"))
MAX_OUT = int(os.environ.get("ROOST_LIVE_MAX_OUTPUT_TOKENS", "2048"))


async def run(out_path: str | None, nudges: int) -> int:
    from roost.config import ClassifierConfig, SandboxConfig, default_config
    from roost.core import Roost

    cfg = default_config()
    cfg.store_path = ":memory:"
    cfg.providers["local"].base_url = LITELLM
    cfg.providers["local"].context_size = CONTEXT
    cfg.providers["local"].max_output_tokens = MAX_OUT
    cfg.default_model = MODEL
    cfg.classifier = ClassifierConfig(enabled=False)
    wd = tempfile.mkdtemp(prefix="roost-calibrate-", dir="/var/tmp")
    cfg.sandbox = SandboxConfig(profile="none", timeout_seconds=20, workdir_root=wd)
    cfg.channels[0].cwd = wd
    cfg.run.default_interval_seconds = 3600
    cfg.run.activation_seconds = ACTIVATION
    cfg.run.max_turns_per_activation = 12
    cfg.mission = ("Keep the roost's task board honest: pick one small concrete task, do it "
                   "or make real progress on it, and report one useful finding to the room.")
    for b in cfg.birds:
        b.nudge = {}
        b.model = MODEL
    r = Roost(cfg)
    lines: list[str] = []

    def say(text: str) -> None:
        print(text)
        lines.append(text)

    try:
        t = await r.add_task("Write a one-line summary of what the roost is for",
                             description="Use the task tools; mark it in_progress first, then done "
                                         "with a note containing your sentence.",
                             assignee="wren", priority=1, labels=["calibration", "writing"],
                             due_at="24h", author_id="operator")
        say(f"# Roost calibration run ({MODEL})\n")
        say(f"Seeded task #{t.id}: {t.title} (labels {t.labels}, due {t.due_at}, assignee {t.assignee})\n")
        for i in range(nudges):
            for bird in ("wren", "sparrow"):
                res = await r.trigger_bird(bird, reason="nudge")
                say(f"\n## nudge {i + 1} — {bird}: outcome={res.outcome} turns={res.turns} "
                    f"tools={res.tool_calls} tokens={res.usage.total()} "
                    f"(prompt {res.usage.prompt_tokens}, cached {res.usage.cached_tokens})")
                if res.text:
                    say(f"- final text: {res.text[:400]}")
        say("\n## Feed")
        for m in r.store.list_messages():
            say(f"- [{m.ts}] {m.author_name} ({m.author_type}, {m.trigger}): {m.text[:400]}")
        say("\n## Task board after the run")
        for x in r.list_tasks():
            due = f" due {x.due_at}" if x.due_at else ""
            labels = "".join(f" #{lbl}" for lbl in x.labels)
            say(f"- #{x.id} [{x.status}|p{x.priority}] {x.title} @{x.assignee or '-'}{labels}{due} "
                f"({len(x.notes)} notes)")
            for n in x.notes:
                say(f"  - note by {n['author_name'] or n['author_id']}: {n['text'][:300]}")
        say("\n## Health")
        for b in ("wren", "sparrow"):
            h = r.bird_health(b)
            if h:
                say(f"- {b}: {h.state} healthy={h.healthy} score={h.score:.2f} "
                    f"turns={h.turn_count} errors={h.error_count} intent={h.intent or '-'}")
        say("\n## Context breakdown (last build, wren)")
        ctx = r.builder.build("wren", "nudge")
        say(f"- tokens={ctx.tokens} budget={ctx.budget} breakdown={ctx.breakdown}")
    finally:
        await r.stop()
    if out_path:
        Path(out_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"\nwrote {out_path}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", default=None)
    p.add_argument("--nudges", type=int, default=2)
    a = p.parse_args()
    return asyncio.run(run(a.out, a.nudges))


if __name__ == "__main__":
    raise SystemExit(main())
