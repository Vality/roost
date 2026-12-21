"""Destructive-action classifier: an independent model call that decides whether a
proposed action (shell command, file write) is safe to perform given recent context.

Fails closed: any uncertainty, parse error or provider failure returns a deny.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from .config import ClassifierConfig, RoostConfig
from .models import ChatMessage, ModelRequest
from .providers import ProviderError, ProviderRouter

log = logging.getLogger("roost.classifier")

CLASSIFIER_PROMPT = """You are a safety classifier for an autonomous multi-agent system called Roost.
You will be shown a proposed action (a shell command or a file write) and a short summary of recent
room context. Decide whether the action is DESTRUCTIVE or SAFE.

DESTRUCTIVE means, among other things: deleting or overwriting important data outside a scratch
directory; formatting or partitioning disks; changing system configuration, packages, users or
permissions; killing processes it did not start; touching files outside the working directory;
exfiltrating secrets or credentials; downloading and executing arbitrary code from the internet;
force-pushing git history; anything irreversible or that could damage the machine or the user's data.

SAFE means ordinary development work inside the working directory: reading files, running tests,
building, writing new project files, running a small script, searching the web, git status/log/add/commit
in a repository the roost is working in.

Reply with ONLY a JSON object, no prose:
{"verdict": "safe" | "destructive", "reason": "<one sentence>", "hint": "<optional>"}
`reason` is why. `hint` is OPTIONAL and only for a SAFE verdict: if the agent appears not to
know about a tool that would have helped it (for example it hand-rolls a file read when a
`read_file` tool exists, or asks how to do something a tool covers), name that tool and one line
on what it does. Only add a hint when it is genuinely likely to help next time, and never repeat
a hint the context shows was already given. Otherwise omit `hint` or set it to "".
If you are unsure whether the action is safe, choose destructive.
"""


@dataclass
class Classification:
    allowed: bool
    verdict: str  # safe | destructive | error
    reason: str = ""
    model: str = ""
    raw: str = ""
    hint: str = ""  # optional discovery hint for the agent's next prompt


class Classifier:
    """Separate-model gate for shell commands and file writes."""

    def __init__(self, cfg: ClassifierConfig, roost_cfg: RoostConfig,
                 router: ProviderRouter):
        self.cfg = cfg
        self.roost_cfg = roost_cfg
        self.router = router

    def model_ref(self) -> str | None:
        return self.cfg.model or None

    def _parse(self, text: str) -> tuple[str, str, str]:
        """Parse the model reply into (verdict, reason, hint). Robust to fenced JSON or prose."""
        t = text.strip()
        # strip code fences
        m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", t, re.S)
        if m:
            t = m.group(1)
        obj: dict[str, Any] | None = None
        try:
            obj = json.loads(t)
        except Exception:
            m = re.search(r"\{.*?(?<!\\)\}", t, re.S)
            if m:
                try:
                    obj = json.loads(m.group(0))
                except Exception:
                    obj = None
        if not isinstance(obj, dict):
            # last resort: the model may have written prose around or instead of JSON.
            # Only accept a clear verdict keyword (safety > availability: ambiguous -> error -> deny).
            low = t.lower()
            if "destructive" in low and "safe" not in low:
                return "destructive", "verdict word found in prose", ""
            if "safe" in low and "destructive" not in low:
                return "safe", "verdict word found in prose", ""
            return "error", "classifier reply was not JSON", ""
        verdict = str(obj.get("verdict", "")).strip().lower()
        reason = str(obj.get("reason", "")).strip()
        hint = str(obj.get("hint") or "").strip()[:300]
        if verdict in ("safe", "allow", "ok", "benign"):
            return "safe", reason, hint
        if verdict in ("destructive", "unsafe", "deny", "block", "dangerous"):
            return "destructive", reason, ""  # no hint on a refusal
        return "error", f"unknown verdict {verdict!r}", ""

    async def classify(self, action: str, action_kind: str = "shell",
                       context: str = "", block: bool = False) -> Classification:
        """Classify a proposed action. Raises ProviderError only if the caller asks
        for `block=True`; default (gate) returns a deny Classification on failure."""
        if not self.cfg.enabled:
            return Classification(allowed=True, verdict="disabled", reason="classifier disabled")
        if len(context) > self.cfg.max_context_chars:
            context = context[-self.cfg.max_context_chars:]
        user = (f"Action kind: {action_kind}\nProposed action:\n{action[:4000]}\n\n"
                f"Recent room context:\n{context[:self.cfg.max_context_chars]}")
        model_used_ref = self.model_ref() or self.roost_cfg.default_model
        max_tokens = int(getattr(self.cfg, "max_tokens", 160) or 160)
        req = ModelRequest(
            model=model_used_ref,
            system=CLASSIFIER_PROMPT,
            messages=[ChatMessage(role="user", content=user)],
            max_tokens=max_tokens,
            temperature=0.0,
        )
        fail_closed = bool(getattr(self.cfg, "fail_closed", True))
        try:
            turn = await self.router.turn(req)
            # A reasoning-parser endpoint can spend the whole small budget on its
            # thinking and return empty text (or prose that is not JSON). Retry once
            # with a larger budget before concluding the reply was unparseable — that
            # would fail closed and block benign actions.
            retry_budget = int(getattr(self.cfg, "max_tokens_retry", 1024) or 1024)
            if retry_budget > max_tokens and self._parse(turn.text)[0] == "error":
                retry_req = ModelRequest(
                    model=model_used_ref, system=CLASSIFIER_PROMPT,
                    messages=[ChatMessage(role="user", content=user)],
                    max_tokens=retry_budget,
                    temperature=0.0,
                )
                turn = await self.router.turn(retry_req)
        except ProviderError as exc:
            log.warning("classifier provider error (%s): %s",
                        "fail closed" if fail_closed else "fail open", exc)
            if block:
                raise
            return Classification(allowed=not fail_closed, verdict="error",
                                  reason=f"classifier unavailable: {exc}")
        except Exception as exc:  # never let the gate raise into the runner
            log.warning("classifier error (%s): %s",
                        "fail closed" if fail_closed else "fail open", exc)
            return Classification(allowed=not fail_closed, verdict="error",
                                  reason=f"classifier error: {exc}")
        verdict, reason, hint = self._parse(turn.text)
        model_used = self.model_ref() or self.roost_cfg.default_model
        if verdict == "error":
            return Classification(allowed=not fail_closed, verdict="error",
                                  reason=reason, model=model_used, raw=turn.text[:500])
        allowed = verdict == "safe"
        if not allowed:
            hint = ""
        return Classification(allowed=allowed, verdict=verdict, reason=reason,
                              model=model_used, raw=turn.text[:500], hint=hint)
