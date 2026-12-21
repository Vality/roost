"""Team builder: a one-off interview agent (the "steward") that helps set up a roost.

The steward is a single conversation with the roost's model. The operator answers its
questions; when enough is known it emits a draft `roost.yaml` in a fenced ```yaml block.
The draft is validated with `validate_config_dict`, the validation errors are fed back to
the steward so it can fix them, and `save_config_dict` writes the (validated) result with a
timestamped backup of any previous file.

Two front doors use the same session:

- `roost setup` — an interactive terminal interview (reads lines from stdin, prints the
  steward's replies, saves on /save or when the steward finishes and the user confirms).
- `!setup ...` — the same interview from the chat room (`!setup <answer>`, `!setup show`,
  `!setup save`, `!setup cancel`), with the session state kept in the sqlite kv store.

The manual route (dropping in a `roost.yaml` yourself) is unaffected; this is an assistant.
"""

from __future__ import annotations

import json
import logging
import re
import shlex
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from .config import RoostConfig, config_from_dict, default_config
from .models import ChatMessage, ModelRequest

log = logging.getLogger("roost.setup")

SCHEMA_FIELDS = (
    "name (str), mission (str), providers (map name -> {kind: openai|anthropic, base_url, "
    "api_key_env, context_size, max_output_tokens, default}), default_provider, default_model, "
    "channels (list of {id, name, description, cwd}), birds (list of {id, name, role, prompt, "
    "channel, model, thinking: off|low|medium|high|max, tools, skills, permissions, nudge: "
    "{interval}, enabled}), humans (list of names), sandbox ({profile: none|bwrap|nspawn|host, "
    "network, workdir_root}), classifier ({enabled, model}), run ({mode: timer|concurrent|"
    "alternating|time_blocked, default_interval_seconds, activation_seconds}), auth ({admins, "
    "os_users}), shifts ({enabled, policy: rotate|vote|election|scheduled, rotate_seconds, "
    "shifts: [{id, name, birds, length_seconds}]}), ssh ({enabled, hosts: [{name, host, user, "
    "port, key_path, description}]}), blog ({enabled, interval_seconds, output_dir, "
    "generator_command, site_url}), store_path"
)

SETUP_SYSTEM_PROMPT = f"""You are the setup steward for a Roost team — a persistent, self-directed \
team of LLM agents ("birds") that share a chat room.

Your job is to interview the operator and produce a valid roost.yaml that matches what they \
actually want. Ask one or two focused questions at a time, in plain language. Do not overwhelm \
them with a wall of fields.

Important rules
- Accept "whatever you think is best" gracefully: propose sensible defaults and confirm once.
- It is fine for the operator to drop in a config manually; if they say they already have one, \
ask them to paste it and you will validate and improve it.
- The team should usually have 2-5 birds with distinct roles (builders, scouts, critics, ...), \
each with a clear prompt and a nudge interval. Every bird has an `id` (lowercase letters, digits, \
- or _), a name, a role, a prompt, and a home channel.
- Ask about: the team's mission, what the birds should work on, how many birds and what they \
should be like, which models/providers they may use (default provider/model; per-bird models are \
optional), whether they want model "shifts" (only one set of birds/models loaded at a time, e.g. \
for home inference), whether the sandbox should allow network access, and whether they want a \
shared blog or SSH borrowing enabled.
- When you are ready, output the complete draft config in a fenced ```yaml block (a whole \
roost.yaml, not a fragment). You may keep it short: omitted fields take sensible defaults.
- If the operator sends you a config or a partial config to check, validate it mentally against \
this schema and output a corrected complete config block.
- Available config fields: {SCHEMA_FIELDS}.
- Type notes: `nudge.interval` is a NUMBER of seconds (e.g. 30 or 900 — not "15m"); \
`auth.os_users` and `auth.admins` are maps/lists of strings; `permissions` and `tools` are \
lists; a bird's `channel` must be one of the declared channel ids (declare a `general` \
channel if unsure).

Reply with only your question or your final message plus the yaml block. Keep replies under \
about 150 words before the yaml block."""


def empty_draft() -> dict[str, Any]:
    """A minimal, valid draft config to start from (defaults filled in)."""
    base = default_config()
    data = base.model_dump(mode="json", exclude_none=True)
    return data


# config fields that are mappings; models sometimes emit an empty YAML list for them
_MAPPING_FIELDS = ("permissions", "nudge", "extra_headers")


def normalize_config_dict(data: dict[str, Any]) -> dict[str, Any]:
    """Coerce common model slips in a config draft (copies the dict, does not mutate).

    - `permissions: []` / `null` -> `{}` on a bird; a list of category names
      (`[read, write]`) -> `{read: true, write: true}`; `nudge: []` -> `{}`; similarly
      for a provider's `extra_headers` and `auth.os_users` (list of pairs is not
      accepted).
    - `auth.os_users: []` / `null` -> `{}`; `auth.admins: null` -> `[]`.
    - `model: ""` -> dropped (falls back to default_model).
    """
    import copy

    out = copy.deepcopy(data) if isinstance(data, dict) else data
    if not isinstance(out, dict):
        return out
    birds = out.get("birds")
    if isinstance(birds, list):
        for b in birds:
            if not isinstance(b, dict):
                continue
            for f in _MAPPING_FIELDS:
                if f in b and (b[f] is None or b[f] == []):
                    b[f] = {}
            # a model may write `permissions: [read, write]` (a list of allowed
            # categories) instead of the mapping form -> coerce to {category: true}
            perms = b.get("permissions")
            if isinstance(perms, list):
                coerced: dict[str, Any] = {}
                for item in perms:
                    if isinstance(item, str) and item.strip():
                        coerced[item.strip()] = True
                    elif isinstance(item, dict):
                        for k, v in item.items():
                            coerced[str(k)] = bool(v)
                    elif isinstance(item, (list, tuple)) and len(item) == 2:
                        coerced[str(item[0])] = bool(item[1])
                b["permissions"] = coerced
            if b.get("model") == "":
                b.pop("model", None)
    auth = out.get("auth")
    if isinstance(auth, dict):
        ou = auth.get("os_users")
        if ou is None:
            auth["os_users"] = {}
        elif isinstance(ou, list):
            # a list of bare account names -> map each to the default role ("member"),
            # or a list of {user, role} / [user, role] pairs -> a mapping
            coerced: dict[str, str] = {}
            for item in ou:
                if isinstance(item, str) and item.strip():
                    coerced[item.strip()] = "member"
                elif isinstance(item, dict) and item.get("user"):
                    coerced[str(item["user"])] = str(item.get("role") or "member")
                elif isinstance(item, (list, tuple)) and len(item) == 2:
                    coerced[str(item[0])] = str(item[1])
            auth["os_users"] = coerced
        if auth.get("admins") is None:
            auth["admins"] = []
    provs = out.get("providers")
    if isinstance(provs, dict):
        for pv in provs.values():
            if isinstance(pv, dict) and ("extra_headers" in pv and
                                         (pv["extra_headers"] is None or pv["extra_headers"] == [])):
                pv["extra_headers"] = {}
        # a model may set `default_provider: openai` while naming the single provider
        # entry something generic (`default`, `main`) or its kind -> point it at the key
        dp = out.get("default_provider")
        if isinstance(dp, str) and dp and len(provs) == 1 and dp not in provs:
            (only_key, only_val), = provs.items()
            kind = only_val.get("kind") if isinstance(only_val, dict) else None
            if only_key in ("default", "main", "primary", "llm") or kind == dp:
                out["default_provider"] = only_key
    return out


def extract_config_block(text: str) -> dict[str, Any] | None:
    """Pull a draft config out of the steward's reply: a fenced ```yaml/```json block,
    or a bare line-delimited JSON object. Returns None if there is no complete block."""
    blocks = re.findall(r"```(?:yaml|yml|json)?\s*\n(.*?)```", text, flags=re.S | re.I)
    candidates = list(reversed(blocks))  # last complete block wins
    # a bare JSON object (last {...} spanning newlines) when there is no fence
    if not candidates:
        m = re.search(r"\{.*\}", text, flags=re.S)
        if m:
            candidates.append(m.group(0))
    for raw in candidates:
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = yaml.safe_load(raw)
        except Exception:
            continue
        if isinstance(obj, dict) and obj:
            return obj
    return None


def validate_config_dict(data: dict[str, Any]) -> list[str]:
    """Validate a config dict. Returns a list of human-readable problems (empty = valid)."""
    problems: list[str] = []
    if not isinstance(data, dict):
        return ["the config must be a YAML mapping at the top level"]
    data = normalize_config_dict(data)
    if not str(data.get("name") or "").strip():
        problems.append("`name` is required (the roost's name)")
    birds = data.get("birds")
    if not isinstance(birds, list) or not birds:
        problems.append("`birds` must be a non-empty list of birds")
        birds = []
    channels = data.get("channels")
    channel_ids: set[str] = set()
    if channels is not None and not isinstance(channels, list):
        problems.append("`channels` must be a list")
        channels = []
    for c in channels or []:
        if not isinstance(c, dict) or not c.get("id"):
            problems.append("every channel needs an `id`")
            continue
        channel_ids.add(str(c["id"]))
    # `general` is always available (config_from_dict inserts it when missing)
    channel_ids.add("general")
    providers = data.get("providers")
    provider_names = set(providers) if isinstance(providers, dict) else set()
    if providers is not None and not isinstance(providers, dict):
        problems.append("`providers` must be a mapping of name -> provider config")
    seen_ids: set[str] = set()
    for i, b in enumerate(birds):
        if not isinstance(b, dict):
            problems.append(f"bird #{i + 1} must be a mapping")
            continue
        bid = str(b.get("id") or "")
        if not bid:
            problems.append(f"bird #{i + 1} has no `id`")
        elif bid in seen_ids:
            problems.append(f"duplicate bird id `{bid}`")
        else:
            seen_ids.add(bid)
        if not str(b.get("prompt") or "").strip():
            problems.append(f"bird `{bid or i + 1}` has no `prompt` (its character/instructions)")
        ch = str(b.get("channel") or "general")
        if channel_ids and ch not in channel_ids:
            problems.append(f"bird `{bid or i + 1}` uses channel `{ch}` which is not declared")
        nudge = b.get("nudge") or {}
        if isinstance(nudge, dict) and nudge.get("interval") is not None:
            try:
                float(nudge["interval"])
            except (TypeError, ValueError):
                problems.append(f"bird `{bid or i + 1}` has nudge.interval `{nudge['interval']}`; "
                                "it must be a number of seconds (e.g. 30 or 600)")
        thinking = str(b.get("thinking") or "off")
        if thinking not in ("off", "low", "medium", "high", "max"):
            problems.append(f"bird `{bid or i + 1}` has invalid thinking level `{thinking}`")
        if provider_names and b.get("model"):
            ref = str(b["model"])
            head = ref.split("/", 1)[0]
            routes = data.get("model_routes") or {}
            if "/" in ref and head not in provider_names and head not in routes:
                problems.append(f"bird `{bid or i + 1}` references unknown provider `{head}` in model `{ref}`")
    if data.get("default_provider") and provider_names and data["default_provider"] not in provider_names:
        problems.append(f"default_provider `{data['default_provider']}` is not in `providers`")
    shifts = data.get("shifts")
    if isinstance(shifts, dict) and shifts.get("enabled"):
        slist = shifts.get("shifts") or []
        if not slist:
            problems.append("shifts are enabled but `shifts.shifts` is empty")
        for s in slist:
            if not isinstance(s, dict) or not s.get("id"):
                problems.append("each shift needs an `id`")
                continue
            sb = s.get("birds") or []
            if not sb:
                problems.append(f"shift `{s['id']}` has no birds")
            for bid in sb:
                if bid not in seen_ids:
                    problems.append(f"shift `{s['id']}` references unknown bird `{bid}`")
        if shifts.get("policy") not in (None, "rotate", "vote", "election", "scheduled"):
            problems.append(f"shifts.policy `{shifts.get('policy')}` is not one of rotate/vote/election/scheduled")
    blog = data.get("blog")
    if isinstance(blog, dict) and blog.get("generator_command"):
        gen = str(blog["generator_command"])
        # M7: no shell operators / redirects / subshells; a simple argv command only
        bad = [ch for ch in (";", "|", "&", "`", "$", ">", "<", "\n") if ch in gen]
        if bad:
            problems.append("blog.generator_command must be a simple command (no shell "
                            f"operators {', '.join(repr(c) for c in bad)}); got {gen!r}")
        elif len(shlex.split(gen)) > 12:
            problems.append("blog.generator_command is too long (max 12 argv elements)")
    ssh = data.get("ssh")
    if isinstance(ssh, dict) and ssh.get("enabled"):
        hosts = ssh.get("hosts") or []
        if not hosts:
            problems.append("ssh is enabled but no hosts are configured")
        for h in hosts:
            if not isinstance(h, dict) or not h.get("host"):
                problems.append("every ssh host needs a `host` (and usually `name`, `user`, `key_path`)")
    # full structural validation through pydantic (channel/bird defaults etc. included)
    try:
        config_from_dict(data)
    except Exception as exc:  # pydantic ValidationError or similar
        errs = getattr(exc, "errors", None)
        if callable(errs):
            try:
                details = []
                for e in errs()[:5]:
                    loc = ".".join(str(x) for x in e.get("loc", ()))
                    details.append(f"schema error at `{loc}`: {str(e.get('msg', ''))[:200]}")
                problems.extend(details or [f"schema error: {str(exc).splitlines()[0][:300]}"])
            except Exception:
                problems.append(f"schema error: {str(exc).splitlines()[0][:300]}")
        else:
            problems.append(f"schema error: {str(exc).splitlines()[0][:300]}")
    return problems


def save_config_dict(data: dict[str, Any], path: str | Path, *, overwrite: bool = True) -> Path:
    """Write a config dict as YAML. Backs up any existing file first (`.bak.<timestamp>`).

    The caller is expected to have run `validate_config_dict` and seen no problems.
    """
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        if not overwrite:
            raise FileExistsError(f"{p} already exists")
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        backup = p.with_name(p.name + f".bak.{stamp}")
        shutil.copy2(p, backup)
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(p)
    return p


class StewardSession:
    """State of one setup interview: message history, latest draft, validation."""

    def __init__(self, router: Any, cfg: RoostConfig, history: list[dict[str, str]] | None = None,
                 draft: dict[str, Any] | None = None):
        self.router = router
        self.cfg = cfg
        self.history: list[dict[str, str]] = list(history or [])
        self.draft: dict[str, Any] | None = draft
        self.model_ref = cfg.setup.model or cfg.default_model
        self.max_tokens = 1600

    async def send(self, text: str) -> str:
        """Send the operator's message; return the steward's reply.

        If the reply contains a config block it is stored as `draft` and validated; the
        returned text gets an appended validation note when there are problems."""
        self.history.append({"role": "user", "content": text})
        # keep the interview bounded
        if len(self.history) > 60:
            self.history = self.history[-60:]
        req = ModelRequest(
            model=self.model_ref,
            system=SETUP_SYSTEM_PROMPT,
            messages=[ChatMessage(role=m["role"], content=m["content"]) for m in self.history],
            max_tokens=self.max_tokens,
            temperature=0.3,
        )
        turn = await self.router.turn(req)
        reply = (turn.text or "").strip() or "(the steward had nothing to say)"
        self.history.append({"role": "assistant", "content": reply})
        block = extract_config_block(reply)
        if block is not None:
            block = normalize_config_dict(block)
            self.draft = block
            problems = validate_config_dict(block)
            if problems:
                reply += "\n\n[roost] The draft config has problems:\n- " + "\n- ".join(problems)
                reply += "\nAsk the steward to fix them (send the list), or fix and send another block."
            else:
                reply += "\n\n[roost] The draft config validates. Use `/save` to write it."
        return reply

    async def fix(self) -> str:
        """Ask the steward to repair the current draft given its validation problems."""
        if self.draft is None:
            return "There is no draft config yet."
        problems = validate_config_dict(self.draft)
        prompt = ("Please return a corrected, complete roost.yaml in a ```yaml block. "
                  "Problems to fix:\n- " + "\n- ".join(problems)
                  if problems else
                  "The draft looks valid. Please return it again in a ```yaml block, or say it is fine.")
        return await self.send(prompt)

    def to_dict(self) -> dict[str, Any]:
        return {"history": self.history, "draft": self.draft, "model": self.model_ref}

    @classmethod
    def from_dict(cls, router: Any, cfg: RoostConfig, data: dict[str, Any]) -> StewardSession:
        return cls(router, cfg, history=data.get("history"), draft=data.get("draft"))

    def summary(self) -> str:
        if self.draft is None:
            return "No draft config yet."
        problems = validate_config_dict(self.draft)
        head = yaml.safe_dump(self.draft, sort_keys=False, allow_unicode=True)
        if len(head) > 4000:
            head = head[:4000] + "\n... (truncated; /save writes the full config)"
        if problems:
            return head + "\n\nProblems:\n- " + "\n- ".join(problems)
        return head + "\n\nThe draft config validates."


class SetupManager:
    """Holds the active setup interview in the kv store and writes the resulting config."""

    KV_KEY = "setup:session"

    def __init__(self, store: Any, cfg: RoostConfig, router: Any, config_path: str | None = None):
        self.store = store
        self.cfg = cfg
        self.router = router
        self.config_path = config_path or "roost.yaml"

    def active(self) -> bool:
        return bool(self.store.kv_get(self.KV_KEY))

    def session(self) -> StewardSession:
        raw = self.store.kv_get(self.KV_KEY)
        if raw:
            try:
                return StewardSession.from_dict(self.router, self.cfg, json.loads(raw))
            except Exception:
                log.debug("could not restore setup session; starting fresh", exc_info=True)
        s = StewardSession(self.router, self.cfg)
        self._persist(s)
        return s

    def _persist(self, s: StewardSession) -> None:
        self.store.kv_set(self.KV_KEY, json.dumps(s.to_dict(), default=str))

    async def ask(self, text: str) -> str:
        s = self.session()
        try:
            reply = await s.send(text)
        except Exception as exc:
            log.warning("steward call failed: %s", exc)
            return f"The setup steward could not be reached ({exc})."
        self._persist(s)
        return reply

    async def fix(self) -> str:
        s = self.session()
        if s.draft is None:
            return "There is no draft config yet — answer the steward's questions first."
        try:
            reply = await s.fix()
        except Exception as exc:
            return f"The setup steward could not be reached ({exc})."
        self._persist(s)
        return reply

    def show(self) -> str:
        if not self.active():
            return "No setup interview is active. Start one with `!setup`."
        return self.session().summary()

    def save(self, path: str | None = None) -> tuple[bool, str]:
        s = self.session()
        if s.draft is None:
            return False, "No draft config yet — answer the steward's questions first."
        problems = validate_config_dict(s.draft)
        if problems:
            return False, "The draft has problems, not saving:\n- " + "\n- ".join(problems)
        out = path or self.cfg.setup.output_path or self.config_path
        try:
            saved = save_config_dict(s.draft, out)
        except Exception as exc:
            return False, f"Could not write {out}: {exc}"
        self.store.kv_set(self.KV_KEY, "")
        self.store.add_event("setup_saved", None, path=str(saved))
        return True, f"Saved config to {saved} (restart the roost to load it)."

    def cancel(self) -> None:
        self.store.kv_set(self.KV_KEY, "")
