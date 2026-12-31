"""Local settings of this machine (ADR-0008).

Two places, on purpose:

- `.runtime/pagentos.env` in the checkout (mode 0600, never committed, not backed up): the
  Paperclip address and the board API key of this machine. Agents never see it: the Docker
  deployment does not mount the checkout into the Paperclip container.
- The data directory (default `~/pagentos-data`, backed up and migrated): Paperclip's instance on a
  host install, the repositories, worktrees and the pinned Codex, and `pagentos.yaml` with private
  projects and the model gateway (no keys).

Values come from the process environment first, then the env file.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_API_URL = "http://127.0.0.1:3100"
COMPOSE_ENV = Path("deploy") / "docker" / ".env"


class ConfigError(RuntimeError):
    pass


def project_root() -> Path:
    env = os.environ.get("PAGENTOS_HOME")
    if env:
        return Path(env).expanduser().resolve()
    # src/pagentos/config.py -> repository root
    return Path(__file__).resolve().parents[2]


def default_env_file() -> Path:
    return Path(os.environ.get("PAGENTOS_ENV_FILE") or project_root() / ".runtime" / "pagentos.env")


def check_api_url(url: str) -> str:
    """Validate a Paperclip address given by the user; returns it without a trailing slash."""
    value = url.strip()
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError(f"invalid Paperclip URL {url!r}: expected http(s)://host:port")
    return value.rstrip("/")


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}")
# sandbox: Codex Engineer and QA Reviewer keep Codex's own sandbox (host install, and the Docker
# deployment when its container can start the sandbox).
# container: only for the Docker deployment of deploy/docker when the sandbox cannot start in the
# container; the container is then the only boundary (ADR-0007, choice B).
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
    return parse_env_text(path.read_text(encoding="utf-8")) if path.is_file() else {}


def parse_env_text(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in text.splitlines():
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
    lines = ["# Written by bin/pagentos. Contains credentials: keep mode 0600, never commit."]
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
    # Kept out of repr so test failures and tracebacks do not print the key.
    board_api_key: str | None = field(default=None, repr=False)
    company_id: str | None = None
    data_dir: str | None = None
    # See ISOLATION_MODES; unset means "sandbox".
    isolation: str | None = None

    _KEYS = {
        "PAPERCLIP_API_URL": "api_url",
        "PAGENTOS_BOARD_API_KEY": "board_api_key",
        "PAGENTOS_COMPANY_ID": "company_id",
        "PAGENTOS_DATA_DIR": "data_dir",
        "PAGENTOS_ISOLATION": "isolation",
    }

    @classmethod
    def load(cls, env_file: Path | None = None, environ: dict[str, str] | None = None) -> "Settings":
        environ = dict(os.environ if environ is None else environ)
        file_values = parse_env_file(env_file or default_env_file())
        merged = {**file_values, **{k: v for k, v in environ.items() if k in cls._KEYS}}
        return cls(**{attr: merged[key] for key, attr in cls._KEYS.items() if merged.get(key)})

    def as_env(self) -> dict[str, str]:
        return {key: str(getattr(self, attr)) for key, attr in self._KEYS.items() if getattr(self, attr)}


def within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def docker_data_dir(root: Path) -> Path | None:
    """Docker deployment: the data directory deploy/docker mounts into the Paperclip container
    (PAGENTOS_DATA_DIR of the .env that scripts/docker-setup.sh writes). None for a host install."""
    values = parse_env_file(root / COMPOSE_ENV)
    value = values.get("PAGENTOS_DATA_DIR") or values.get("PAGENT_DATA_DIR")
    return Path(value).expanduser().resolve() if value else None


def resolve_data_dir(settings: Settings, root: Path) -> Path:
    """The data directory of this machine; a dedicated directory outside the checkout."""
    docker = docker_data_dir(root)
    chosen = Path(settings.data_dir).expanduser().resolve() if settings.data_dir else None
    if docker and chosen and chosen != docker:
        raise ConfigError(f"PAGENTOS_DATA_DIR {chosen} differs from {docker} in {root / COMPOSE_ENV}, "
                          "the directory mounted into the Paperclip container")
    data_dir = docker or chosen or (Path.home() / "pagentos-data").resolve()
    if within(data_dir, root):
        raise ConfigError(f"data directory {data_dir} is inside the checkout {root}; use a directory such as ~/pagentos-data")
    for inner in (Path.home().resolve(), root):
        if within(inner, data_dir):
            raise ConfigError(f"data directory {data_dir} contains {inner}; use a dedicated directory such as ~/pagentos-data")
    return data_dir
