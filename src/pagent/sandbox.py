"""Run acceptance checks inside the Codex seatbelt sandbox.

The code under test was written by an agent, so it is untrusted. Checks run via
`codex sandbox` with `workspace-write` (writes limited to the workspace and temp
dirs) and network disabled. The child environment is rebuilt from scratch so
Paperclip credentials (PAPERCLIP_*) never reach the checked code.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

TAIL_BYTES = 8_000
PASSTHROUGH_ENV = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM")


@dataclass
class CheckResult:
    name: str
    argv: list[str]
    exit_code: int | None
    timed_out: bool
    duration_sec: float
    stdout_tail: str
    stderr_tail: str
    sandboxed: bool
    error: str | None = None

    @property
    def passed(self) -> bool:
        return self.error is None and not self.timed_out and self.exit_code == 0

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "argv": self.argv,
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "duration_sec": round(self.duration_sec, 2),
            "passed": self.passed,
            "sandboxed": self.sandboxed,
            "error": self.error,
            "stdout_tail": self.stdout_tail,
            "stderr_tail": self.stderr_tail,
        }


class SandboxUnavailable(RuntimeError):
    pass


def resolve_codex(codex_bin: str | None) -> str:
    candidates = [codex_bin] if codex_bin else []
    candidates.append(shutil.which("codex") or "")
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    hint = "run scripts/paperclip.sh link-codex, or set PAGENT_CODEX_BIN"
    if codex_bin and os.path.islink(codex_bin):
        raise SandboxUnavailable(f"codex link is broken: {codex_bin} -> {os.readlink(codex_bin)}; {hint}")
    raise SandboxUnavailable(f"codex binary not found ({codex_bin or 'PATH'}); {hint}")


def sandbox_argv(codex: str, argv: list[str]) -> list[str]:
    return [
        codex,
        "sandbox",
        "-c",
        'sandbox_mode="workspace-write"',
        "-c",
        "sandbox_workspace_write.network_access=false",
        "--",
        *argv,
    ]


def _tail(data: bytes) -> str:
    return data[-TAIL_BYTES:].decode("utf-8", errors="replace")


def run_check(
    name: str,
    argv: list[str],
    cwd: str | Path,
    timeout_sec: int,
    *,
    codex_bin: str | None = None,
    allow_unsandboxed: bool = False,
) -> CheckResult:
    sandboxed = True
    try:
        cmd = sandbox_argv(resolve_codex(codex_bin), argv)
    except SandboxUnavailable as exc:
        if not allow_unsandboxed:
            return CheckResult(name, argv, None, False, 0.0, "", "", False, error=str(exc))
        cmd, sandboxed = list(argv), False

    with tempfile.TemporaryDirectory(prefix="pagent-check-") as tmp:
        env = {k: os.environ[k] for k in PASSTHROUGH_ENV if k in os.environ}
        env.update({"HOME": tmp, "TMPDIR": tmp, "CODEX_HOME": os.path.join(tmp, "codex-home"), "PYTHONDONTWRITEBYTECODE": "1"})
        os.makedirs(env["CODEX_HOME"], exist_ok=True)
        start = time.monotonic()
        try:
            proc = subprocess.Popen(
                cmd, cwd=str(cwd), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True
            )
        except OSError as exc:
            return CheckResult(name, argv, None, False, 0.0, "", "", sandboxed, error=f"failed to start: {exc}")
        try:
            out, err = proc.communicate(timeout=timeout_sec)
            timed_out = False
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            out, err = proc.communicate()
            timed_out = True
        duration = time.monotonic() - start
    return CheckResult(name, argv, proc.returncode, timed_out, duration, _tail(out), _tail(err), sandboxed)


def _kill_group(proc: subprocess.Popen) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            continue
