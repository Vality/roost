"""E006 docs/deploy/credits checks: files exist and the systemd unit is sane."""

from __future__ import annotations

import configparser
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_required_docs_exist_and_nonempty():
    for rel in ["README.md", "docs/user.md", "docs/architecture.md", "docs/api.md",
                "docs/acp.md", "docs/deploy.md", "docs/live-validation.md",
                "LICENSE", "CREDITS.md", "CHANGELOG.md"]:
        p = ROOT / rel
        assert p.is_file(), f"missing {rel}"
        assert p.stat().st_size > 200, f"{rel} looks empty"


def test_readme_mentions_every_key_surface():
    text = (ROOT / "README.md").read_text()
    for token in ["roost serve", "roost acp", "roost status", "roost repl", "Paseo plugin",
                  "OpenAI-compatible", "Anthropic", "MIT"]:
        assert token.lower() in text.lower(), token


def test_systemd_unit_is_parsable_and_sane():
    unit = (ROOT / "deploy" / "roost.service").read_text()
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.read_string(unit)
    assert "Unit" in cp and "Service" in cp and "Install" in cp
    svc = cp["Service"]
    assert "roost" in svc["ExecStart"] and "serve" in svc["ExecStart"]
    assert svc["Restart"] in ("on-failure", "always", "on-abnormal")
    assert svc.get("WorkingDirectory")


def test_credits_lists_upstream_protocols_and_libs():
    text = (ROOT / "CREDITS.md").read_text()
    for token in ["Agent Client Protocol", "Model Context Protocol", "Agent Skills",
                  "opencode", "tiktoken", "FastAPI"]:
        assert token.lower() in text.lower(), token


def test_changelog_has_v010_entry():
    text = (ROOT / "CHANGELOG.md").read_text()
    assert re.search(r"##\s+\[?0\.1\.0", text)


def test_docs_commands_match_implemented_commands():
    """Every !command documented in docs/user.md exists on the CommandHandler."""
    from roost.commands import CommandHandler
    doc = (ROOT / "docs" / "user.md").read_text()
    # NB: this regex treats ANY `!word` in user.md as a documented command, so prose
    # placeholders like "!command" fail the assert below. Write `!help` or a bare
    # "chat command" instead (this bit #198: a891c39 had to reword user.md).
    cmds = set(re.findall(r"!([a-z_]+)", doc))
    for c in cmds:
        if c in ("help",):
            pass
        assert hasattr(CommandHandler, f"cmd_{c}"), f"documented command !{c} has no handler"
