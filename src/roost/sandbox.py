"""Sandbox runner: execute a shell command in a configured isolation profile.

Profiles:
- `none`    — run with the current user, cwd = the branch dir (dev/testing)
- `host`    — run via `sudo -u <host_user>` when a host user is configured, else same as none
- `bwrap`   — bubblewrap: unprivileged filesystem/pid/network isolation (default; present on this box)
- `nspawn`  — systemd-nspawn container (needs root); falls back to bwrap when unavailable
- `user`    — run as a dedicated OS account (the birds' shared account) via
              `sudo -n -u <user>`; a bird may pick its own account with `bird.os_user`.
              The account should be configured with NOPASSWD sudo for the roost user.
- `desktop` — `user` (or none) wrapped in a virtual display: `xvfb-run -a` when available,
              with an x11vnc server on `localhost:<desktop_vnc_port>` when
              `sandbox.desktop_vnc` is true and x11vnc is installed.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import signal
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import SandboxConfig

log = logging.getLogger("roost.sandbox")


@dataclass
class SandboxResult:
    ok: bool
    stdout: str = ""
    stderr: str = ""
    exit_code: int | None = None
    error: str | None = None
    timed_out: bool = False
    profile: str = "none"


class Sandbox:
    """Runs commands according to the configured profile."""

    def __init__(self, cfg: SandboxConfig):
        self.cfg = cfg

    def effective_profile(self) -> str:
        """The profile actually usable on this machine (falls back when a tool is missing)."""
        p = (self.cfg.profile or "none").lower()
        if p == "bwrap" and not shutil.which("bwrap"):
            return "none"
        if p == "nspawn" and (not shutil.which("systemd-nspawn") or os.geteuid() != 0):
            return "bwrap" if shutil.which("bwrap") else "none"
        if p == "host":
            if self.cfg.host_user and shutil.which("sudo"):
                return "host"
            return "none"
        if p == "user":
            if self.cfg.user and shutil.which("sudo"):
                return "user"
            return "none"
        if p == "desktop":
            if not shutil.which("xvfb-run"):
                return "none"
            # a display with a dedicated account is still a desktop
            return "desktop"
        if p not in ("none", "bwrap", "nspawn", "host", "user", "desktop"):
            return "none"
        return p

    def _user_prefix(self, os_user: str | None) -> list[str]:
        """`sudo -n -u <account>` when an account is configured, else nothing."""
        acct = os_user or self.cfg.user
        if acct and shutil.which("sudo"):
            return ["sudo", "-n", "-u", acct]
        return []

    def build_command(self, command: str, cwd: str | None,
                      os_user: str | None = None,
                      extra_env: dict[str, str] | None = None) -> tuple[list[str], dict[str, str]]:
        """Return (argv, env) for the profile. `os_user` overrides the account for `user`;
        `extra_env` (e.g. a workspace's env vars) is merged over the defaults."""
        profile = self.effective_profile()
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": cwd or "/var/tmp",
               "LANG": "C.UTF-8", "TERM": "dumb"}
        if extra_env:
            env.update({str(k): str(v) for k, v in extra_env.items()})
        if profile == "none":
            return ["bash", "-lc", command], env
        if profile == "host":
            user = self.cfg.host_user or "nobody"
            return ["sudo", "-n", "-u", user, "bash", "-lc", command], env
        if profile == "user":
            prefix = self._user_prefix(os_user)
            return prefix + ["bash", "-lc", command], env
        if profile == "desktop":
            screen = self.cfg.desktop_screen
            if self.cfg.desktop_no_glx and "-extension" not in screen:
                screen += " -extension GLX"
            argv = ["xvfb-run", "-a", "-s", f"-screen 0 {screen}"]
            if self.cfg.desktop_vnc and shutil.which("x11vnc") and command.strip() != "true":
                # start x11vnc on localhost for the life of the command, after the display is
                # up; `-localhost` keeps it off the network and `-forever -shared` lets a
                # client reconnect. x11vnc exits when xvfb-run tears the display down.
                vnc = (f"x11vnc -display \"$DISPLAY\" -localhost -rfbport {int(self.cfg.desktop_vnc_port)} "
                       f"-forever -shared -bg >/dev/null 2>&1 || true; ")
                command = vnc + command
            prefix = self._user_prefix(os_user)
            inner = prefix + ["bash", "-lc", command] if prefix else ["bash", "-lc", command]
            argv += inner
            return argv, env
        if profile == "bwrap":
            wd = cwd or self.cfg.workdir_root
            argv = ["bwrap", "--ro-bind", "/usr", "/usr", "--ro-bind", "/bin", "/bin",
                    "--ro-bind", "/lib", "/lib", "--ro-bind", "/lib64", "/lib64",
                    "--ro-bind", "/etc", "/etc", "--proc", "/proc", "--dev", "/dev",
                    "--tmpfs", "/tmp", "--tmpfs", "/var/tmp", "--bind", wd, "/work"]
            for p in self.cfg.bind_paths:
                if p and Path(p).exists():
                    argv += ["--bind", str(p), str(p)]
            argv += ["--chdir", "/work", "--unshare-pid", "--die-with-parent"]
            if not self.cfg.network:
                argv.append("--unshare-net")
            argv += ["bash", "-lc", command]
            return argv, env
        # nspawn
        wd = cwd or self.cfg.workdir_root
        image = self.cfg.nspawn_image or "/var/lib/machines/roost"
        argv = ["systemd-nspawn", "-q", "--directory", image, "--bind", wd, "/work"]
        for p in self.cfg.bind_paths:
            if p and Path(p).exists():
                argv += ["--bind", str(p), str(p)]
        argv += ["--chdir", "/work", "/bin/bash", "-lc", command]
        return argv, env

    async def run(self, command: str, cwd: str | None = None,
                  timeout: float | None = None, os_user: str | None = None,
                  extra_env: dict[str, str] | None = None) -> SandboxResult:
        profile = self.effective_profile()
        timeout = timeout or self.cfg.timeout_seconds
        workdir = cwd or self.cfg.workdir_root
        try:
            Path(workdir).mkdir(parents=True, exist_ok=True)
        except OSError:
            workdir = "/var/tmp"
        argv, env = self.build_command(command, workdir, os_user=os_user, extra_env=extra_env)
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                cwd=workdir if profile in ("none", "host", "user", "desktop") else None,
                env={**os.environ, **env},
                start_new_session=True)
        except FileNotFoundError as exc:
            return SandboxResult(ok=False, error=f"cannot start sandbox ({profile}): {exc}",
                                 profile=profile)
        try:
            out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            timed_out = False
        except TimeoutError:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
            try:
                out_b, err_b = await proc.communicate()
            except Exception:
                out_b, err_b = b"", b""
            timed_out = True
        cap = self.cfg.max_output_chars
        stdout = (out_b or b"").decode("utf-8", "replace")
        stderr = (err_b or b"").decode("utf-8", "replace")
        if len(stdout) > cap:
            stdout = stdout[: cap - 20] + f"\n...[truncated {len(stdout) - cap} chars]"
        if len(stderr) > cap:
            stderr = stderr[: cap - 20] + f"\n...[truncated {len(stderr) - cap} chars]"
        return SandboxResult(ok=(not timed_out and proc.returncode == 0), stdout=stdout,
                             stderr=stderr, exit_code=proc.returncode if not timed_out else None,
                             error="timed out" if timed_out else None, timed_out=timed_out,
                             profile=profile)

    async def start_background(self, command: str, cwd: str | None = None,
                               on_exit: Any = None, os_user: str | None = None,
                               extra_env: dict[str, str] | None = None) -> int | None:
        """Start a command in the background and return its pid.

        The process is detached from the activation (new session) so it keeps running
        while the bird sleeps. An asyncio watcher waits for it to finish and calls
        `on_exit(returncode, output_tail)` when the roost provides one (used to update
        the background_tasks row with status + output). The output is captured into a
        bounded tail rather than a pipe nobody reads (which would block a chatty
        command once the pipe buffer fills).
        """
        workdir = cwd or self.cfg.workdir_root
        Path(workdir).mkdir(parents=True, exist_ok=True)
        argv, env = self.build_command(command, workdir, os_user=os_user, extra_env=extra_env)
        profile = self.effective_profile()
        # capture output into a temp file next to the workdir so the process never blocks
        out_path = Path(workdir) / f".roost-bg-{os.getpid()}-{int(time.time() * 1000)}.log"
        try:
            out_f = open(out_path, "wb")
        except OSError:
            out_f = None
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=out_f if out_f is not None else asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.STDOUT if out_f is not None else asyncio.subprocess.DEVNULL,
            stdin=asyncio.subprocess.DEVNULL,
            cwd=workdir if profile in ("none", "host", "user", "desktop") else None,
            env={**os.environ, **env},
            start_new_session=True)
        if out_f is not None:
            out_f.close()
        pid = proc.pid
        if on_exit is not None:
            async def _watch():
                try:
                    rc = await proc.wait()
                    tail = ""
                    try:
                        data = out_path.read_bytes()
                        tail = data[-4000:].decode("utf-8", "replace")
                    except OSError:
                        pass
                    try:
                        out_path.unlink()
                    except OSError:
                        pass
                    await on_exit(rc, tail)
                except Exception:
                    log.debug("bg watcher failed", exc_info=True)
            asyncio.create_task(_watch())
        else:
            # reap the child so it does not become a zombie
            asyncio.create_task(_reaper(proc))
        return pid

    def describe(self) -> str:
        return f"profile={self.cfg.profile} (effective={self.effective_profile()}), timeout={self.cfg.timeout_seconds}s"


async def _reaper(proc: asyncio.subprocess.Process) -> None:
    try:
        await proc.wait()
    except Exception:
        pass
