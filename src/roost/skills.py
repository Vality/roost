"""Progressive-discovery skills: directories with a SKILL.md file (YAML frontmatter).

Convention (compatible with the common Agent Skills layout):
    <skills_dir>/<skill-name>/SKILL.md
        ---
        name: my-skill
        description: one line — what it is for and when to use it
        ---
        # body: the instructions

Progressive discovery: the prompt carries only the catalogue (name + description);
`skills_list` returns the same; `skill_load` returns the full body on request.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger("roost.skills")


@dataclass
class Skill:
    name: str
    description: str
    body: str
    path: str
    tags: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


def parse_skill_md(path: Path) -> Skill | None:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    fm: dict[str, Any] = {}
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            try:
                fm = yaml.safe_load(parts[1]) or {}
            except yaml.YAMLError:
                fm = {}
            body = parts[2].strip()
    name = str(fm.get("name") or path.parent.name).strip()
    desc = str(fm.get("description") or _first_line(body)).strip()
    tags = fm.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    return Skill(name=name, description=desc, body=body, path=str(path), tags=list(tags),
                 meta={k: v for k, v in fm.items() if k not in ("name", "description", "tags")})


def _first_line(body: str) -> str:
    for line in body.splitlines():
        s = line.strip().lstrip("#").strip()
        if s:
            return s[:200]
    return ""


class SkillManager:
    """Discovers skills from one or more directories and exposes progressive access."""

    def __init__(self, dirs: list[str] | None = None):
        self.dirs = [Path(d) for d in (dirs or [])]
        self._skills: dict[str, Skill] = {}
        self.scan()

    def scan(self) -> dict[str, Skill]:
        self._skills = {}
        for d in self.dirs:
            if not d.exists():
                continue
            # a skill is a directory containing SKILL.md (or a bare .md skill file)
            for p in sorted(d.glob("*/SKILL.md")):
                sk = parse_skill_md(p)
                if sk:
                    self._skills[sk.name] = sk
            for p in sorted(d.glob("*.md")):
                if p.name.lower() == "readme.md":
                    continue
                sk = parse_skill_md(p)
                if sk:
                    self._skills.setdefault(sk.name, sk)
        return dict(self._skills)

    def add_skill(self, skill: Skill) -> None:
        self._skills[skill.name] = skill

    def list(self, names: list[str] | None = None) -> list[Skill]:
        """The catalogue (name+description). When `names` is given, only those (or all if ['*'])."""
        all_skills = list(self._skills.values())
        if not names or "*" in names:
            return all_skills
        want = set(names)
        return [s for s in all_skills if s.name in want]

    def catalogue_text(self, names: list[str] | None = None) -> str:
        skills = self.list(names)
        if not skills:
            return ""
        lines = ["Skills available to you (call `skills_list` for details, `skill_load` to read one):"]
        for s in skills:
            lines.append(f"- {s.name}: {s.description}")
        return "\n".join(lines)

    def get(self, name: str) -> Skill | None:
        return self._skills.get(name)

    def load(self, name: str, names_allowed: list[str] | None = None) -> Skill | None:
        if names_allowed and "*" not in names_allowed and name not in names_allowed:
            return None
        return self._skills.get(name)
