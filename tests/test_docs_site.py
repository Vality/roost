"""Docs-site tests: the MkDocs Material site config, pages, nav and a strict build.

Skipped cleanly when MkDocs is not installed (it is an optional `docs` extra, not a
runtime dependency): `uv pip install -e ".[docs]"` or
`uv pip install --python .venv/bin/python "mkdocs>=1.6" "mkdocs-material>=9.5"`.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MKDOCS_YML = ROOT / "mkdocs.yml"
HAVE_MKDOCS = importlib.util.find_spec("mkdocs") is not None and \
    importlib.util.find_spec("material") is not None


def _nav_pages() -> list[str]:
    """Page paths listed under `nav:` in mkdocs.yml (simple line scan)."""
    text = MKDOCS_YML.read_text()
    nav = text.split("nav:", 1)[1]
    # stop at the first top-level comment block after nav (the file ends with notes)
    out: list[str] = []
    for line in nav.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            if out and line and not line.startswith(" "):
                break
            continue
        m = re.match(r"-\s+[^:]+:\s+([A-Za-z0-9_./-]+\.md)\s*$", s)
        if m:
            out.append(m.group(1))
    return out


def test_mkdocs_config_exists_and_is_sane():
    assert MKDOCS_YML.is_file()
    text = MKDOCS_YML.read_text()
    for needle in ("site_name: Roost", "name: material", "nav:", "strict: true",
                   "index.md", "getting-started.md", "user.md", "api.md",
                   "architecture.md", "paseo-plugin.md", "website.md"):
        assert needle in text, needle
    # no accidental absolute local paths in the config
    assert "/home/vality" not in text


def test_every_nav_page_exists_and_every_doc_page_is_in_the_nav():
    pages = _nav_pages()
    assert len(pages) >= 12, pages
    for p in pages:
        assert (ROOT / "docs" / p).is_file(), f"nav page missing: docs/{p}"
    # every markdown file under docs/ is either in the nav or is an include/asset
    allowed_unnavved = {"changelog.md", "credits.md"}  # include pages: nav lists them too
    nav_set = set(pages)
    on_disk = {p.relative_to(ROOT / "docs").as_posix() for p in (ROOT / "docs").glob("*.md")}
    missing_from_nav = on_disk - nav_set - allowed_unnavved
    assert not missing_from_nav, f"docs pages not in mkdocs nav: {sorted(missing_from_nav)}"


def test_site_assets_exist():
    logo = (ROOT / "docs" / "assets" / "logo.svg").read_text()
    favicon = (ROOT / "docs" / "assets" / "favicon.svg").read_text()
    assert logo.lstrip().startswith("<svg") and "Roost" in logo
    assert favicon.lstrip().startswith("<svg")
    assert (ROOT / "docs" / "stylesheets" / "extra.css").is_file()


def test_github_pages_workflow_is_wired():
    wf = ROOT / ".github" / "workflows" / "docs.yml"
    assert wf.is_file()
    text = wf.read_text()
    for needle in ("mkdocs build --strict", "actions/upload-pages-artifact",
                   "actions/deploy-pages", "pages: write", "id-token: write"):
        assert needle in text, needle
    assert "site/" in (ROOT / ".gitignore").read_text()


def test_custom_domain_is_wired():
    """#158: the site is pinned to roost.blue via docs/CNAME and site_url."""
    cname = ROOT / "docs" / "CNAME"
    assert cname.is_file()
    assert cname.read_text().strip() == "roost.blue"
    cfg = (ROOT / "mkdocs.yml").read_text()
    assert "site_url: https://roost.blue/" in cfg
    assert "roost.blue" in (ROOT / "docs" / "website.md").read_text()


def test_landing_and_new_guides_have_content():
    for rel, needles in {
        "docs/index.md": ["Roost", "getting-started.md", "user.md", "api.md"],
        "docs/getting-started.md": ["roost init", "roost serve", "roost setup --check",
                                    "user.md"],
        "docs/guide.md": ["user.md#concepts", "user.md#run-modes", "deploy.md"],
        "docs/paseo-plugin.md": ["roost.tasks", "roost.setup", "baseUrl", "npm run typecheck"],
        "docs/website.md": ["mkdocs.yml", "GitHub Pages", "mkdocs build --strict",
                            "AGPL"],
        "docs/0.9.0-notes.md": ["feature-complete", "How to try it"],
    }.items():
        text = (ROOT / rel).read_text()
        for n in needles:
            assert n in text, f"{rel} missing {n!r}"


def test_readme_links_to_the_site_builder_docs():
    text = (ROOT / "README.md").read_text()
    assert "mkdocs.yml" in text or "docs/website.md" in text
    assert "docs/paseo-plugin.md" in text
    assert "docs/getting-started.md" in text


def test_internal_links_in_new_pages_resolve():
    """Every relative markdown link in the site's own pages points at a real file."""
    for rel in ("docs/index.md", "docs/getting-started.md", "docs/guide.md",
                "docs/paseo-plugin.md", "docs/website.md"):
        text = (ROOT / rel).read_text()
        for target in re.findall(r"\]\(([^)#:]+\.md)(?:#[^)]*)?\)", text):
            assert (ROOT / "docs" / target).resolve().is_file(), f"{rel} -> {target}"


@pytest.mark.skipif(not HAVE_MKDOCS, reason="mkdocs + mkdocs-material not installed")
def test_mkdocs_strict_build_succeeds(tmp_path):
    out = tmp_path / "site"
    env = {"NO_MKDOCS_2_WARNING": "1", "PATH": "/usr/bin:/bin"}
    proc = subprocess.run(
        [sys.executable, "-m", "mkdocs", "build", "--strict", "-d", str(out)],
        cwd=str(ROOT), capture_output=True, text=True, env=env, timeout=300)
    assert proc.returncode == 0, f"mkdocs build --strict failed:\n{proc.stdout}\n{proc.stderr}"
    assert (out / "index.html").is_file()
    for page in ("getting-started", "guide", "user", "changelog", "credits",
                 "paseo-plugin", "website", "api"):
        assert (out / page / "index.html").is_file(), page
    # the changelog/credits include pages pulled the root files in
    assert "0.9.0" in (out / "changelog" / "index.html").read_text()
    assert "Agent Client Protocol" in (out / "credits" / "index.html").read_text()
    # the landing page has the cards and the call-to-action buttons
    land = (out / "index.html").read_text()
    assert "md-button--primary" in land and "grid cards" in land
    # the built pages link to each other by relative directory URL
    assert 'href="../user/#concepts"' in (out / "guide" / "index.html").read_text()


# --- #206: pin the Paseo plugin's RPC + tab counts to source -------------------

PASEO_RPC_TS = ROOT / "paseo-plugin" / "shared" / "rpc.ts"
PASEO_PANEL_TSX = ROOT / "paseo-plugin" / "client" / "RoostPanel.tsx"


def _paseo_rpc_names() -> list[str]:
    """The `name: "roost.x"` literals of the defineRpc({...}) blocks in rpc.ts."""
    text = PASEO_RPC_TS.read_text()
    return re.findall(r'defineRpc\(\{[^}]*?\bname:\s*"(roost\.[a-z_]+)"', text, re.S)


def _paseo_doc_rpc_names() -> list[str]:
    """The RPC column of the `| RPC | Calls |` table in docs/paseo-plugin.md."""
    text = (ROOT / "docs" / "paseo-plugin.md").read_text()
    table = text.split("| RPC | Calls |", 1)[1].split("\n\n", 1)[0]
    return re.findall(r"^\|\s*`(roost\.[a-z_]+)`\s*\|", table, re.M)


def _paseo_tab_labels() -> list[str]:
    """The `label: "..."` values of the TABS array in RoostPanel.tsx."""
    text = PASEO_PANEL_TSX.read_text()
    tabs = text.split("const TABS", 1)[1].split("];", 1)[0]
    return re.findall(r'label:\s*"([^"]+)"', tabs)


def test_paseo_rpc_count_and_names_match_source():
    """#206: docs/paseo-plugin.md's RPC table and prose count must match rpc.ts.

    The README/notes drifted to "10 RPCs / six tabs" because nothing tied the prose
    to source; this pins the table to the defineRpc blocks (names and count) and
    the prose number to the same count.
    """
    src = _paseo_rpc_names()
    assert len(src) == len(set(src)), f"duplicate defineRpc names in rpc.ts: {src}"
    doc = _paseo_doc_rpc_names()
    assert sorted(doc) == sorted(src), \
        f"docs/paseo-plugin.md RPC table != rpc.ts: {doc} vs {src}"
    assert len(doc) == len(src), "docs table duplicates/misses an RPC row"
    prose = (ROOT / "docs" / "paseo-plugin.md").read_text()
    assert f"The plugin registers {len(src)} RPCs." in prose, \
        f"docs/paseo-plugin.md:51 prose count is stale (source has {len(src)} RPCs)"
    # every other doc that states the count must agree with source too
    for rel in ("README.md", "docs/0.9.0-notes.md", "docs/reuse-decision.md",
                "docs/requirements-status.md"):
        text = (ROOT / rel).read_text()
        stale = re.findall(r"\b(\d+)\s+RPCs?\b", text)
        for n in stale:
            assert int(n) == len(src), f"{rel} says {n} RPCs, source has {len(src)}"


def test_paseo_tab_count_matches_source():
    """#206: the documented tab count/list must match the TABS array in RoostPanel.tsx."""
    tabs = _paseo_tab_labels()
    assert tabs == ["Room", "Tasks", "Workspaces", "Shifts", "SSH", "Blog", "Setup"]
    words = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six",
             7: "seven", 8: "eight", 9: "nine", 10: "ten"}
    for rel in ("README.md", "docs/0.9.0-notes.md", "docs/reuse-decision.md",
                "docs/requirements-status.md"):
        text = (ROOT / rel).read_text()
        for n, word in words.items():
            if n == len(tabs):
                continue
            assert not re.search(rf"\b{word}\s+tabs\b", text, re.I), \
                f"{rel} still says '{word} tabs', source has {len(tabs)}"
        for m in re.finditer(r"tabs ([A-Z][A-Za-z]+(?: / [A-Z][A-Za-z]+)+)", text):
            listed = [t.strip() for t in m.group(1).split(" / ")]
            if set(listed) <= set(tabs) or set(listed) & set(tabs):
                assert listed == tabs, f"{rel} tab list {listed} != source {tabs}"


def test_tool_count_in_requirements_status_matches_default_tools():
    """docs/requirements-status.md Row 18 quotes a literal tool count (36) that nothing pinned.

    A tool added to `default_tools()` (or removed) left the row stale with the suite green;
    this ties the quoted number to the registry so the prose cannot drift silently.
    """
    from roost.tools import default_tools

    names = default_tools().names()
    assert len(names) == len(set(names)), f"duplicate tool names in default_tools(): {names}"
    row = next(line for line in (ROOT / "docs" / "requirements-status.md").read_text().splitlines()
               if line.startswith("| 18 |"))
    m = re.search(r"(\d+)\s+tools registered by `default_tools\(\)`", row)
    assert m, f"Row 18 no longer quotes a tool count in the pinned wording: {row}"
    assert int(m.group(1)) == len(names), \
        f"Row 18 says {m.group(1)} tools, default_tools() registers {len(names)}"
