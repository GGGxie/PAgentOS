"""Configuration loading.

Values come from the process environment, falling back to a KEY=VALUE env file
(default: $PAGENTOS_HOME/.runtime/pagent.env). The file is written by
`pagent bootstrap` with mode 0600 and is never committed.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_API_URL = "http://127.0.0.1:3100"


def project_root() -> Path:
    env = os.environ.get("PAGENTOS_HOME")
    if env:
        return Path(env).expanduser().resolve()
    # src/pagent/config.py -> repo root
    return Path(__file__).resolve().parents[2]


def default_env_file() -> Path:
    return project_root() / ".runtime" / "pagent.env"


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
    api_key: str | None = None
    board_api_key: str | None = None
    company_id: str | None = None
    project_id: str | None = None
    goal_id: str | None = None
    hermes_agent_id: str | None = None
    codex_agent_id: str | None = None
    verifier_agent_id: str | None = None
    responsible_user_id: str | None = None
    repo_path: str | None = None
    worktree_root: str | None = None
    codex_bin: str | None = None
    extra: dict[str, str] = field(default_factory=dict)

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
        "PAGENT_RESPONSIBLE_USER_ID": "responsible_user_id",
        "PAGENT_REPO_PATH": "repo_path",
        "PAGENT_WORKTREE_ROOT": "worktree_root",
        "PAGENT_CODEX_BIN": "codex_bin",
    }

    @classmethod
    def load(cls, env_file: Path | None = None, environ: dict[str, str] | None = None) -> "Settings":
        environ = dict(os.environ if environ is None else environ)
        file_values = parse_env_file(env_file or Path(environ.get("PAGENT_ENV_FILE") or default_env_file()))
        merged = {**file_values, **{k: v for k, v in environ.items() if k in cls._KEYS}}
        kwargs = {attr: merged[key] for key, attr in cls._KEYS.items() if merged.get(key)}
        settings = cls(**kwargs)
        settings.extra = {k: v for k, v in file_values.items() if k not in cls._KEYS}
        return settings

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
