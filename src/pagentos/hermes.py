"""Connect the user's Hermes to Paperclip (ADR-0008).

Merges hermes/config.yaml into a Hermes profile's config.yaml: the `mcp_servers.paperclip` entry is
replaced as a whole (this repository owns it), the repository's skill directory is added to
`skills.external_dirs`, and nothing else changes. The previous file is kept as config.yaml.bak-<time>.
OAuth tokens are not touched: the user signs in once per machine with `hermes mcp login`.

Run by the user: agents working in this repository must not modify ~/.hermes (AGENTS.md).
"""

from __future__ import annotations

import copy
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from .config import ConfigError
from .paperclip import PaperclipClient, PaperclipError

SNIPPET = Path("hermes") / "config.yaml"
SERVER = "paperclip"
# Left by the removed integrations/hermes/setup-profile.sh (ADR-0002).
OLD_SKILL_LINK = Path("skills") / "pagentos" / "pagent-delegate"
RESOURCE_METADATA = "/.well-known/oauth-protected-resource/mcp/paperclip"


def default_hermes_home() -> Path:
    return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()


def discover_mcp_url(client: PaperclipClient) -> str:
    """The Assistant MCP resource Paperclip announces. It is bound to PAPERCLIP_PUBLIC_URL
    (e.g. http://localhost:3100/mcp/paperclip), which may differ from the API address (127.0.0.1)."""
    try:
        metadata = client.request("GET", client.origin + RESOURCE_METADATA)
    except PaperclipError as exc:
        raise ConfigError(
            f"Paperclip at {client.origin} does not offer the Assistant MCP connection ({exc}). It needs the authenticated "
            "deployment with PAPERCLIP_PUBLIC_URL and the experimental setting enablePublicMcp (bin/pagentos apply turns it on)"
        ) from None
    resource = metadata.get("resource") if isinstance(metadata, dict) else None
    if not isinstance(resource, str) or not resource.startswith(("http://", "https://")):
        raise ConfigError(f"{client.origin}{RESOURCE_METADATA} did not name the MCP resource")
    return resource


def render_snippet(root: Path, mcp_url: str) -> dict[str, Any]:
    text = (root / SNIPPET).read_text(encoding="utf-8")
    text = text.replace("{{paperclip_mcp_url}}", mcp_url).replace("{{pagentos_home}}", str(root))
    snippet = yaml.safe_load(text)
    if not isinstance(snippet, dict) or SERVER not in (snippet.get("mcp_servers") or {}):
        raise ConfigError(f"{root / SNIPPET} must define mcp_servers.{SERVER}")
    return snippet


def merge(config: dict[str, Any], snippet: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(config)
    servers = merged.get("mcp_servers") or {}
    if not isinstance(servers, dict):
        raise ConfigError("mcp_servers in the Hermes config.yaml is not a mapping")
    merged["mcp_servers"] = {**servers, SERVER: copy.deepcopy(snippet["mcp_servers"][SERVER])}
    wanted_dirs = (snippet.get("skills") or {}).get("external_dirs") or []
    if wanted_dirs:
        skills = merged.get("skills") or {}
        if not isinstance(skills, dict):
            raise ConfigError("skills in the Hermes config.yaml is not a mapping")
        dirs = list(skills.get("external_dirs") or [])
        dirs += [d for d in wanted_dirs if d not in dirs]
        merged["skills"] = {**skills, "external_dirs": dirs}
    return merged


def configure_hermes(root: Path, hermes_home: Path, mcp_url: str, *, dry_run: bool = False,
                     now: datetime | None = None) -> dict[str, Any]:
    if not hermes_home.is_dir():
        raise ConfigError(f"Hermes home {hermes_home} does not exist: install Hermes first, or pass --hermes-home")
    path = hermes_home / "config.yaml"
    try:
        original = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from None
    config = original or {}
    if not isinstance(config, dict):
        raise ConfigError(f"{path} does not contain a mapping")
    merged = merge(config, render_snippet(root, mcp_url))
    old_link = hermes_home / OLD_SKILL_LINK
    stale_link = old_link.is_symlink() and os.readlink(old_link).startswith(str(root))
    result: dict[str, Any] = {
        "config": str(path),
        "changed": merged != config,
        "mcp_url": mcp_url,
        "skills_dir": str(root / "hermes" / "skills"),
        "removed_old_skill_link": str(old_link) if stale_link else None,
        "dry_run": dry_run,
    }
    if dry_run:
        return result
    if result["changed"]:
        if path.exists():
            stamp = (now or datetime.now()).strftime("%Y%m%d%H%M%S")
            backup = path.with_name(f"config.yaml.bak-{stamp}")
            shutil.copy2(path, backup)
            result["backup"] = str(backup)
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
        tmp = path.with_name(".config.yaml.pagentos-tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            yaml.safe_dump(merged, fh, sort_keys=False, allow_unicode=True, default_flow_style=False)
        os.replace(tmp, path)
    if stale_link:
        old_link.unlink()
        try:
            old_link.parent.rmdir()
        except OSError:
            pass  # the directory holds other skills
    return result
