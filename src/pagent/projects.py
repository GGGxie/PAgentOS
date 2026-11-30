"""Project lookup.

Paperclip owns projects. pagent keeps only the default project id in its
config and resolves every other project by name on demand, so there is no
local project registry to drift out of sync.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .config import ConfigError, Settings
from .paperclip import PaperclipClient, items


def summarize_project(row: dict[str, Any], default_id: str | None) -> dict[str, Any]:
    workspace = row.get("primaryWorkspace") or {}
    strategy = (row.get("executionWorkspacePolicy") or {}).get("workspaceStrategy") or {}
    repo_path = workspace.get("cwd")
    return {
        "id": row["id"],
        "name": row.get("name"),
        "repo_path": repo_path,
        # False when the source's Paperclip runs on another machine: the path
        # is on that machine and cannot be read from here.
        "repo_local": bool(repo_path) and Path(repo_path).is_dir(),
        "base_ref": strategy.get("baseRef") or workspace.get("repoRef"),
        "default": row["id"] == default_id,
    }


def list_projects(client: PaperclipClient, settings: Settings) -> list[dict[str, Any]]:
    settings.require("company_id")
    rows = items(client.get(f"/companies/{settings.company_id}/projects"))
    return [summarize_project(r, settings.project_id) for r in rows if not r.get("archivedAt")]


def resolve_project(client: PaperclipClient, settings: Settings, name: str | None) -> dict[str, Any]:
    """Project by exact name (then case-insensitive), or the default project when name is None."""
    projects = list_projects(client, settings)
    if name is None:
        matches = [p for p in projects if p["default"]]
    else:
        matches = [p for p in projects if p["name"] == name] or \
                  [p for p in projects if (p["name"] or "").casefold() == name.strip().casefold()]
    if len(matches) != 1:
        available = ", ".join(sorted(str(p["name"]) for p in projects)) or "none"
        raise ConfigError(f"project not found: {name or '(default)'}; available projects: {available}")
    return matches[0]
