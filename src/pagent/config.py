"""Configuration loading.

Values come from the process environment, falling back to a KEY=VALUE env file
(default: $PAGENTOS_HOME/.runtime/pagent.env). The file is written by
`pagent bootstrap` with mode 0600 and is never committed.

pagent, Paperclip and the agents run on the same machine: bootstrap writes
paths of this machine into the agent configuration, and the verifier runs
checks in the task's worktree on this machine. In the Docker deployment
(deploy/docker, ADR-0007) Paperclip and the agents run in a container that
mounts the checkout and the data directory at the same paths, so these paths
are valid on both sides.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_API_URL = "http://127.0.0.1:3100"


def project_root() -> Path:
    env = os.environ.get("PAGENTOS_HOME")
    if env:
        return Path(env).expanduser().resolve()
    # src/pagent/config.py -> repo root
    return Path(__file__).resolve().parents[2]


def default_env_file() -> Path:
    return project_root() / ".runtime" / "pagent.env"


def check_api_url(url: str) -> str:
    """Validate a Paperclip address given by the user; returns it without a trailing slash."""
    value = url.strip()
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError(f"invalid Paperclip URL {url!r}: expected http(s)://host:port")
    return value.rstrip("/")


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}")
# sandbox: Codex uses its own sandbox and checks run in `codex sandbox` (host install, and the
# Docker deployment when its container can start the sandbox).
# container: only for the Docker deployment of deploy/docker when the sandbox cannot start in the
# container; the container is the only boundary, Codex runs without its sandbox and checks run
# directly (ADR-0007).
ISOLATION_MODES = ("sandbox", "container")


def check_isolation(value: str) -> str:
    if value not in ISOLATION_MODES:
        raise ConfigError(f"invalid isolation {value!r}: expected one of {', '.join(ISOLATION_MODES)}")
    return value


def check_gateway_url(url: str) -> str:
    """A model gateway address. HTTPS is required unless the host is loopback: the key travels with every request."""
    value = check_api_url(url)
    if any(c in value for c in '"\\') or any(c.isspace() or ord(c) < 32 for c in value):
        raise ConfigError(f"invalid gateway URL {url!r}: quotes, backslashes and whitespace are not allowed")
    parts = urlsplit(value)
    if parts.scheme != "https" and parts.hostname not in LOOPBACK_HOSTS:
        raise ConfigError(f"gateway URL {url!r} must use https (plain http is accepted only for loopback hosts)")
    return value


def check_model_id(model: str) -> str:
    value = model.strip()
    if not MODEL_ID_RE.fullmatch(value):
        raise ConfigError(f"invalid model id {model!r}")
    return value


def read_key_file(path: str | Path) -> str:
    """Read a credential from a file only its owner can read. The value is never logged."""
    file = Path(path).expanduser()
    try:
        st = file.stat()
    except OSError as exc:
        raise ConfigError(f"cannot read key file {file}: {exc.strerror}") from None
    if not file.is_file():
        raise ConfigError(f"key file {file} is not a regular file")
    if st.st_mode & 0o077:
        raise ConfigError(f"key file {file} is readable by other users (mode {st.st_mode & 0o777:o}); run: chmod 600 {file}")
    value = file.read_text(encoding="utf-8").strip()
    if not value or any(c.isspace() for c in value):
        raise ConfigError(f"key file {file} must contain only the key, on one line")
    return value


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse simple KEY=VALUE lines. No shell expansion, no export keyword."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def write_env_file(path: Path, values: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Written by `pagent bootstrap`. Contains credentials: keep mode 0600, never commit."]
    lines += [f"{key}={value}" for key, value in sorted(values.items())]
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.replace(tmp, path)
    os.chmod(path, 0o600)


@dataclass
class Settings:
    api_url: str = DEFAULT_API_URL
    # Kept out of repr so test failures and tracebacks do not print keys.
    api_key: str | None = field(default=None, repr=False)
    board_api_key: str | None = field(default=None, repr=False)
    company_id: str | None = None
    project_id: str | None = None
    goal_id: str | None = None
    hermes_agent_id: str | None = None
    codex_agent_id: str | None = None
    verifier_agent_id: str | None = None
    repo_path: str | None = None
    worktree_root: str | None = None
    codex_bin: str | None = None
    # OpenAI-compatible gateway (Responses API) the Codex Engineer uses instead
    # of a ChatGPT login. Its key is a Paperclip secret, never stored here.
    codex_base_url: str | None = None
    codex_model: str | None = None
    # See ISOLATION_MODES; unset means "sandbox".
    isolation: str | None = None

    _KEYS = {
        "PAPERCLIP_API_URL": "api_url",
        "PAGENT_API_KEY": "api_key",
        "PAGENT_BOARD_API_KEY": "board_api_key",
        "PAGENT_COMPANY_ID": "company_id",
        "PAGENT_PROJECT_ID": "project_id",
        "PAGENT_GOAL_ID": "goal_id",
        "PAGENT_HERMES_AGENT_ID": "hermes_agent_id",
        "PAGENT_CODEX_AGENT_ID": "codex_agent_id",
        "PAGENT_VERIFIER_AGENT_ID": "verifier_agent_id",
        "PAGENT_REPO_PATH": "repo_path",
        "PAGENT_WORKTREE_ROOT": "worktree_root",
        "PAGENT_CODEX_BIN": "codex_bin",
        "PAGENT_CODEX_BASE_URL": "codex_base_url",
        "PAGENT_CODEX_MODEL": "codex_model",
        "PAGENT_ISOLATION": "isolation",
    }

    @classmethod
    def load(cls, env_file: Path | None = None, environ: dict[str, str] | None = None) -> "Settings":
        environ = dict(os.environ if environ is None else environ)
        file_values = parse_env_file(env_file or Path(environ.get("PAGENT_ENV_FILE") or default_env_file()))
        merged = {**file_values, **{k: v for k, v in environ.items() if k in cls._KEYS}}
        return cls(**{attr: merged[key] for key, attr in cls._KEYS.items() if merged.get(key)})

    def as_env(self) -> dict[str, str]:
        out = {}
        for key, attr in self._KEYS.items():
            value = getattr(self, attr)
            if value:
                out[key] = str(value)
        return out

    def require(self, *attrs: str) -> None:
        missing = [a for a in attrs if not getattr(self, a)]
        if missing:
            names = [k for k, v in self._KEYS.items() if v in missing]
            raise ConfigError(f"missing configuration: {', '.join(names)} (run `pagent bootstrap`)")


class ConfigError(RuntimeError):
    pass
