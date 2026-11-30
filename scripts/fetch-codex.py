"""Install the Codex CLI that Paperclip pins, without npm (Linux; for the Docker deployment).

    .venv/bin/python scripts/fetch-codex.py DATA_DIR

Reads the version, tarball URL and sha512 integrity of `@openai/codex-linux-<arch>`
that `@paperclipai/server` depends on from deploy/paperclip/package-lock.json (the
same build `scripts/paperclip.sh link-codex` links on a host install), downloads
the tarball and checks the integrity. The package's vendor directory (bin/codex,
statically linked, plus codex-resources/bwrap, the bubblewrap its Linux sandbox
needs next to the executable) goes to DATA_DIR/codex-<version>, and
DATA_DIR/bin/codex links to it. Nothing is downloaded when that version is installed.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

LOCKFILE = Path(__file__).resolve().parents[1] / "deploy" / "paperclip" / "package-lock.json"
SERVER = "node_modules/@paperclipai/server"
# Platform package suffix and Rust target triple (same table as the @openai/codex wrapper).
TARGETS = {"x86_64": ("x64", "x86_64-unknown-linux-musl"), "aarch64": ("arm64", "aarch64-unknown-linux-musl")}


def pinned(packages: dict, arch: str) -> tuple[str, dict]:
    """(version, lockfile entry of the platform package) resolved the way Node resolves it from the server."""
    codex = packages.get(f"{SERVER}/node_modules/@openai/codex") or packages["node_modules/@openai/codex"]
    version = codex["version"]
    for key in (f"{SERVER}/node_modules/@openai/codex-linux-{arch}", f"node_modules/@openai/codex-linux-{arch}"):
        entry = packages.get(key)
        if entry and entry.get("version") == f"{version}-linux-{arch}":
            return version, entry
    raise SystemExit(f"{LOCKFILE} has no @openai/codex-linux-{arch} {version}")


def reported_version(binary: Path) -> str | None:
    """Version printed by `codex --version` ("codex-cli 0.160.0"); None for anything else."""
    try:
        out = subprocess.run([str(binary), "--version"], capture_output=True, text=True, timeout=30).stdout.split()
    except OSError:
        return None
    return out[1] if len(out) == 2 and out[0] == "codex-cli" else None


def download(entry: dict) -> bytes:
    algorithm, expected = entry["integrity"].split("-", 1)
    with urllib.request.urlopen(entry["resolved"], timeout=300) as resp:
        data = resp.read()
    actual = base64.b64encode(hashlib.new(algorithm, data).digest()).decode()
    if actual != expected:
        raise SystemExit(f"integrity check failed for {entry['resolved']}: expected {algorithm}-{expected}, got {algorithm}-{actual}")
    return data


def extract_vendor(data: bytes, triple: str, target: Path) -> None:
    """Unpack package/vendor/<triple>/ into `target`, which must not exist yet."""
    prefix = f"package/vendor/{triple}/"
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        members = []
        for member in tar.getmembers():
            if member.name.startswith(prefix) and member.name != prefix:
                member.name = member.name[len(prefix):]
                members.append(member)
        tar.extractall(target, members=members, filter="data")


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    if sys.platform != "linux" or platform.machine() not in TARGETS:
        raise SystemExit(f"unsupported platform {sys.platform}/{platform.machine()}: this installs the Linux build")
    data_dir = Path(argv[0]).expanduser().resolve()
    arch, triple = TARGETS[platform.machine()]
    version, entry = pinned(json.loads(LOCKFILE.read_text(encoding="utf-8"))["packages"], arch)
    install = data_dir / f"codex-{version}"
    link = data_dir / "bin" / "codex"

    if reported_version(install / "bin" / "codex") != version:
        if install.exists():
            raise SystemExit(f"{install} exists but is not a working codex {version}; move it away and run again")
        package = download(entry)
        staging = Path(tempfile.mkdtemp(prefix=".codex-", dir=data_dir))
        try:
            extract_vendor(package, triple, staging / "vendor")
            if reported_version(staging / "vendor" / "bin" / "codex") != version:
                raise SystemExit(f"{entry['resolved']} does not contain a working codex {version} for {triple}")
            os.rename(staging / "vendor", install)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        print(f"installed codex {version} in {install} ({entry['resolved']}, {entry['integrity'].split('-', 1)[0]} verified)")

    link.parent.mkdir(parents=True, exist_ok=True)
    relative = os.path.relpath(install / "bin" / "codex", link.parent)
    if not (link.is_symlink() and os.readlink(link) == relative):
        tmp = link.with_name(f".codex-link-{os.getpid()}")
        os.symlink(relative, tmp)
        os.replace(tmp, link)
    print(f"{link} -> {relative} (codex {reported_version(link)})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
