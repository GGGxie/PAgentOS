"""Configuration loading.

A *source* is one Paperclip instance together with the IDs and keys that
`pagent bootstrap` created in it. Each source is a KEY=VALUE file (mode 0600,
never committed):

  default   $PAGENT_ENV_FILE, else $PAGENTOS_HOME/.runtime/pagent.env
  <name>    $PAGENTOS_HOME/.runtime/sources/<name>.env

The source is chosen by `--source`, then $PAGENT_SOURCE, then `default`.
Only the default source lets environment variables override values in its
file (the behaviour before named sources existed). A named source is exactly
its file, so the address of one Paperclip is never combined with the keys of
another. An unknown name is an error; there is no fallback to `default`.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_API_URL = "http://127.0.0.1:3100"
DEFAULT_SOURCE = "default"
# Lowercase only: macOS file systems are case-insensitive, so `Devbox` and
# `devbox` would silently share one file.
SOURCE_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


def project_root() -> Path:
    env = os.environ.get("PAGENTOS_HOME")
    if env:
        return Path(env).expanduser().resolve()
    # src/pagent/config.py -> repo root
    return Path(__file__).resolve().parents[2]


def runtime_dir() -> Path:
    return project_root() / ".runtime"


def default_env_file() -> Path:
    return runtime_dir() / "pagent.env"


def sources_dir() -> Path:
    return runtime_dir() / "sources"


def validate_source_name(name: str) -> str:
    if not SOURCE_NAME_RE.fullmatch(name):
        raise ConfigError(f"invalid source name {name!r}: use 1-40 lowercase letters, digits or '-', starting with a letter or digit")
    return name


def check_api_url(url: str) -> str:
    """Validate a Paperclip address given by the user; returns it without a trailing slash."""
    value = url.strip()
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError(f"invalid Paperclip URL {url!r}: expected http(s)://host:port")
    return value.rstrip("/")


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}")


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


@dataclass(frozen=True)
class Source:
    name: str
    env_file: Path

    @property
    def is_default(self) -> bool:
        return self.name == DEFAULT_SOURCE

    def exists(self) -> bool:
        return self.env_file.is_file()

    # Two Paperclip instances on one machine both number their tasks PER-1,
    # PER-2, ...; separate repositories and worktree roots keep their
    # `agent/PER-N-*` branches and worktrees apart.
    def default_repo_path(self) -> Path:
        name = "sample-app" if self.is_default else f"sample-app-{self.name}"
        return runtime_dir() / "repos" / name

    def default_worktree_root(self) -> Path:
        return runtime_dir() / ("worktrees" if self.is_default else f"worktrees-{self.name}")


def resolve_source(name: str | None = None, environ: Mapping[str, str] | None = None) -> Source:
    """The selected source: `name` (from --source), else $PAGENT_SOURCE, else `default`. Existence is not checked."""
    environ = os.environ if environ is None else environ
    chosen = (name or environ.get("PAGENT_SOURCE") or DEFAULT_SOURCE).strip()
    if chosen == DEFAULT_SOURCE:
        return Source(DEFAULT_SOURCE, Path(environ.get("PAGENT_ENV_FILE") or default_env_file()))
    validate_source_name(chosen)
    return Source(chosen, sources_dir() / f"{chosen}.env")


def list_sources(environ: Mapping[str, str] | None = None) -> list[Source]:
    """`default` first, then every named source file, sorted by name."""
    named = []
    if sources_dir().is_dir():
        for path in sorted(sources_dir().glob("*.env")):
            if SOURCE_NAME_RE.fullmatch(path.stem) and path.stem != DEFAULT_SOURCE:
                named.append(Source(path.stem, path))
    return [resolve_source(DEFAULT_SOURCE, environ), *named]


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
    lines = ["# Written by pagent (bootstrap / source add). Contains credentials: keep mode 0600, never commit."]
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
    # Where the values came from; not stored in the file.
    source: str = DEFAULT_SOURCE
    env_file: Path | None = None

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
    }

    @classmethod
    def load(cls, source: str | None = None, environ: Mapping[str, str] | None = None, *,
             allow_new: bool = False) -> "Settings":
        """Settings of the selected source. `allow_new` permits a named source whose file does not exist yet."""
        environ = os.environ if environ is None else environ
        src = resolve_source(source, environ)
        if not src.is_default and not src.exists() and not allow_new:
            known = ", ".join(s.name for s in list_sources(environ))
            raise ConfigError(
                f"unknown Paperclip source {src.name!r}: {src.env_file} does not exist (known sources: {known}). "
                f"Import one with `pagent source add`, or create it on the Paperclip host with "
                f"`pagent --source {src.name} bootstrap --url URL`"
            )
        values = parse_env_file(src.env_file)
        if src.is_default:
            values.update({k: v for k, v in environ.items() if k in cls._KEYS})
        fields = {attr: values[key] for key, attr in cls._KEYS.items() if values.get(key)}
        return cls(**fields, source=src.name, env_file=src.env_file)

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
            if self.source == DEFAULT_SOURCE:
                hint = "run `pagent bootstrap`"
            else:
                hint = (f"source {self.source} ({self.env_file}) is incomplete: re-import it with `pagent source add`, "
                        f"or run `pagent --source {self.source} bootstrap` on its Paperclip host")
            raise ConfigError(f"missing configuration: {', '.join(names)} ({hint})")


class ConfigError(RuntimeError):
    pass
