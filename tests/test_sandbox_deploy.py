"""Sprint 2 tests: user/desktop sandbox profiles, install-service, doctor."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from roost.config import SandboxConfig
from roost.sandbox import Sandbox

# --- Sandbox profiles ------------------------------------------------------------------


def test_user_profile_builds_sudo_command_when_configured():
    sb = Sandbox(SandboxConfig(profile="user", user="roost-birds"))
    assert sb.effective_profile() == "user"
    argv, env = sb.build_command("id -u", "/var/tmp/wd")
    assert argv[:4] == ["sudo", "-n", "-u", "roost-birds"]
    assert argv[-2:] == ["bash", "-lc"] or argv[-3:] == ["bash", "-lc", "id -u"]
    # per-bird account overrides the roost-wide one
    argv2, _ = sb.build_command("id -u", "/var/tmp/wd", os_user="wren-acct")
    assert "sudo" in argv2 and "wren-acct" in argv2
    # no user configured -> falls back to none (no sudo)
    sb2 = Sandbox(SandboxConfig(profile="user", user=None))
    assert sb2.effective_profile() == "none"


def test_desktop_profile_uses_xvfb_run():
    sb = Sandbox(SandboxConfig(profile="desktop", desktop_screen="1024x768x24"))
    eff = sb.effective_profile()
    if eff != "desktop":
        pytest.skip("xvfb-run not available")
    argv, env = sb.build_command("echo $DISPLAY", "/var/tmp/wd")
    assert argv[0] == "xvfb-run" and "-a" in argv
    assert "-screen 0 1024x768x24" in " ".join(argv)
    assert argv[-3:] == ["bash", "-lc", "echo $DISPLAY"]
    assert env["HOME"] == "/var/tmp/wd"


def test_desktop_profile_with_user_account_admin_wraps_sudo():
    sb = Sandbox(SandboxConfig(profile="desktop", user="roost-birds",
                               desktop_screen="800x600x24"))
    if sb.effective_profile() != "desktop":
        pytest.skip("xvfb-run not available")
    argv, _ = sb.build_command("echo hi", "/var/tmp/wd", os_user=None)
    assert argv[0] == "xvfb-run"
    assert "sudo" in argv and "roost-birds" in argv


def test_bwrap_profile_binds_share_paths(tmp_path):
    """bind_paths (e.g. a shared bare git repo) is bound at the same path inside bwrap;
    a missing path is skipped rather than failing the sandbox launch."""
    sb = Sandbox(SandboxConfig(profile="bwrap", bind_paths=[str(tmp_path)]))
    if sb.effective_profile() != "bwrap":
        pytest.skip("bwrap not available")
    argv, _ = sb.build_command("echo hi", "/var/tmp/wd")
    i = argv.index(str(tmp_path))
    assert argv[i - 1] == "--bind"
    sb2 = Sandbox(SandboxConfig(profile="bwrap", bind_paths=["/nonexistent-path-xyz"]))
    argv2, _ = sb2.build_command("echo hi", "/var/tmp/wd")
    assert "/nonexistent-path-xyz" not in argv2


def test_sandbox_config_rejects_unknown_profile_gracefully():
    sb = Sandbox(SandboxConfig(profile="bogus"))
    assert sb.effective_profile() == "none"


@pytest.mark.asyncio
async def test_user_profile_without_sudo_falls_back_to_none_run(tmp_path):
    """When no account is configured the user profile behaves like none and still runs."""
    sb = Sandbox(SandboxConfig(profile="user", user=None, timeout_seconds=5))
    res = await sb.run("echo ok", cwd=str(tmp_path))
    assert res.ok and "ok" in res.stdout


@pytest.mark.asyncio
async def test_desktop_profile_runs_a_command_under_xvfb(tmp_path):
    sb = Sandbox(SandboxConfig(profile="desktop", timeout_seconds=15))
    if sb.effective_profile() != "desktop":
        pytest.skip("xvfb-run not available")
    res = await sb.run("echo display=$DISPLAY", cwd=str(tmp_path))
    assert res.ok, res.stderr
    assert "display=:" in res.stdout


def test_desktop_profile_disables_glx_by_default():
    # Xvfb aborts at teardown on hosts with an NVIDIA EGL stack; -extension GLX avoids it (#191).
    sb = Sandbox(SandboxConfig(profile="desktop", desktop_screen="1024x768x24"))
    argv, _ = sb.build_command("echo hi", "/var/tmp/wd")
    assert argv[0] == "xvfb-run"
    assert argv[argv.index("-s") + 1] == "-screen 0 1024x768x24 -extension GLX"
    # knob off -> plain screen spec
    sb_glx = Sandbox(SandboxConfig(profile="desktop", desktop_screen="1024x768x24",
                                   desktop_no_glx=False))
    argv2, _ = sb_glx.build_command("echo hi", "/var/tmp/wd")
    assert argv2[argv2.index("-s") + 1] == "-screen 0 1024x768x24"
    # suffix already present -> not appended twice
    sb_suf = Sandbox(SandboxConfig(profile="desktop",
                                   desktop_screen="1024x768x24 -extension GLX"))
    argv3, _ = sb_suf.build_command("echo hi", "/var/tmp/wd")
    assert argv3[argv3.index("-s") + 1].count("-extension") == 1


# --- install-service -------------------------------------------------------------------


def test_install_service_writes_a_user_unit(tmp_path, monkeypatch):
    from roost.cli import main
    # point HOME at a scratch dir so we do not touch the real ~/.config/systemd/user
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = tmp_path / "roost.yaml"
    cfg.write_text("name: x\n")
    rc = main(["--config", str(cfg), "install-service"])
    assert rc == 0
    unit = tmp_path / ".config" / "systemd" / "user" / "roost.service"
    assert unit.is_file()
    text = unit.read_text()
    assert "ExecStart=" in text and " serve" in text
    assert str(cfg.resolve()) in text
    assert "Restart=on-failure" in text
    assert "EnvironmentFile=-%h/.config/roost/env" in text
    # a custom name writes that unit
    rc = main(["--config", str(cfg), "install-service", "--name", "roost-dev"])
    assert rc == 0 and (tmp_path / ".config" / "systemd" / "user" / "roost-dev.service").is_file()
    # the venv path is kept verbatim (NOT resolved to the system interpreter)
    import sys
    venv_bin = Path(sys.executable).absolute().parent
    assert f"ExecStart={venv_bin / 'roost'}" in text


def test_install_service_with_enable_calls_systemctl(tmp_path, monkeypatch):
    from roost.cli import main
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = tmp_path / "roost.yaml"
    cfg.write_text("name: x\n")
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    rc = main(["--config", str(cfg), "install-service", "--enable"])
    assert rc == 0
    flat = [" ".join(c) for c in calls]
    assert any("daemon-reload" in c for c in flat)
    assert any("enable --now roost.service" in c for c in flat)


def test_doctor_reports_sandbox_effective_profile_and_service(tmp_path, monkeypatch, capsys):
    from roost.cli import main
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = tmp_path / "roost.yaml"
    cfg.write_text("name: x\n")
    rc = main(["--config", str(cfg), "doctor", "--json"])
    assert rc == 0
    import json
    out = json.loads(capsys.readouterr().out)
    assert "sandbox_effective_profile" in out
    assert out["service"]["installed"] is False
    assert out["service"]["unit_path"].endswith("roost.service")
    assert "xvfb-run" in out["tools"]
