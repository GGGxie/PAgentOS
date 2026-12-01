"""In-memory stand-in for the part of the Paperclip API that `pagentos apply` uses.

It reproduces the behaviors apply depends on, measured on Paperclip 2026.1117.0 (2026-12-01):

- PATCH /agents/:id merges adapterConfig unless `replaceAdapterConfig` is true; the instruction-bundle keys
  are kept either way, and an adapter change restarts the harness check;
- a codex_local agent with an OPENAI_API_KEY secret gets a server-chosen CODEX_HOME, and secret
  references are stored with extra projection fields;
- a new agent has a managed AGENTS.md with default content; revision ids derive from the content hash and
  a PUT with a stale base revision is a conflict.

It is not a Paperclip simulator; tests/test_live_apply.py runs apply against a real server.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Any

import httpx

DEFAULT_INSTRUCTIONS = "You are an agent in a Paperclip company.\n"
INSTRUCTION_KEYS = ("instructionsBundleMode", "instructionsRootPath", "instructionsEntryFile", "instructionsFilePath")


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _revision_id(content: str) -> str:
    return str(uuid.UUID(_hash(content)[:32]))


class FakePaperclip:
    def __init__(self, *, mode: str = "local_trusted"):
        self.mode = mode
        self.companies: list[dict[str, Any]] = []
        self.experimental: dict[str, bool] = {"enableIsolatedWorkspaces": False, "enablePublicMcp": False}
        self.secrets: dict[str, dict[str, Any]] = {}
        self.agents: dict[str, dict[str, Any]] = {}
        self.instructions: dict[str, str] = {}
        self.projects: dict[str, dict[str, Any]] = {}
        self.workspaces: dict[str, list[dict[str, Any]]] = {}
        self.writes: list[tuple[str, str]] = []
        self.harness_checks: list[str] = []
        self._n = 0

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def _id(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}-{self._n}"

    # -- helpers for tests ---------------------------------------------------------------------
    def agent_named(self, name: str) -> dict[str, Any]:
        return next(a for a in self.agents.values() if a["name"] == name)

    def edit_instructions(self, agent_id: str, content: str) -> None:
        """An edit made in the Paperclip UI (or by the agent itself)."""
        self.instructions[agent_id] = content

    # -- adapter configuration as Paperclip stores it ------------------------------------------
    def _store_config(self, agent_id: str, adapter_type: str, config: dict[str, Any]) -> dict[str, Any]:
        config = json.loads(json.dumps(config))
        env = config.get("env")
        if isinstance(env, dict):
            for binding in env.values():
                if isinstance(binding, dict) and binding.get("type") == "secret_ref":
                    binding.setdefault("projectionClass", "unclassified")
                    binding.setdefault("projectionAllowlistKey", None)
            if adapter_type == "codex_local" and "OPENAI_API_KEY" in env and "CODEX_HOME" not in env:
                env["CODEX_HOME"] = {"type": "plain", "value": f"/paperclip/codex-homes/{agent_id}"}
        return config

    @staticmethod
    def _redacted(row: dict[str, Any]) -> dict[str, Any]:
        out = json.loads(json.dumps(row))
        env = out["adapterConfig"].get("env")
        if isinstance(env, dict) and isinstance(env.get("CODEX_HOME"), dict):
            env["CODEX_HOME"] = {"type": "plain", "value": "***REDACTED***"}
        return out

    def _restore_redacted(self, agent_id: str, config: dict[str, Any]) -> dict[str, Any]:
        env = config.get("env")
        stored = (self.agents[agent_id]["adapterConfig"].get("env") or {})
        if isinstance(env, dict) and env.get("CODEX_HOME", {}).get("value") == "***REDACTED***" and "CODEX_HOME" in stored:
            env["CODEX_HOME"] = stored["CODEX_HOME"]
        return config

    # -- routes ----------------------------------------------------------------------------------
    def handle(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path.removeprefix("/api")
        body = json.loads(request.content) if request.content else None
        if method != "GET":
            self.writes.append((method, path))

        if path == "/health":
            return httpx.Response(200, json={"status": "ok", "deploymentMode": self.mode, "version": "2026.1117.0"})
        if path == "/companies":
            if method == "POST":
                row = {"id": self._id("co"), "status": "active", **body}
                self.companies.append(row)
                return httpx.Response(201, json=row)
            return httpx.Response(200, json=self.companies)
        if path == "/instance/settings/experimental":
            if method == "PATCH":
                self.experimental.update(body)
            return httpx.Response(200, json=self.experimental)

        if m := re.fullmatch(r"/companies/([^/]+)/secrets", path):
            if method == "POST":
                row = {"id": self._id("secret"), "companyId": m.group(1), "status": "active", **body}
                self.secrets[row["id"]] = row
                return httpx.Response(201, json={k: v for k, v in row.items() if k != "value"})
            return httpx.Response(200, json=[{k: v for k, v in s.items() if k != "value"} for s in self.secrets.values()
                                             if s["companyId"] == m.group(1)])
        if m := re.fullmatch(r"/secrets/([^/]+)/rotate", path):
            self.secrets[m.group(1)]["value"] = body["value"]
            return httpx.Response(200, json={"id": m.group(1)})

        if m := re.fullmatch(r"/companies/([^/]+)/agents", path):
            if method == "POST":
                agent_id = self._id("agent")
                config = self._store_config(agent_id, body["adapterType"], body.get("adapterConfig") or {})
                config.update({"instructionsBundleMode": "managed", "instructionsEntryFile": "AGENTS.md",
                               "instructionsRootPath": f"/i/{agent_id}", "instructionsFilePath": f"/i/{agent_id}/AGENTS.md"})
                row = {"id": agent_id, "companyId": m.group(1), "status": "idle", "lifecycleState": "ready",
                       "lifecycleError": None, "metadata": body.get("metadata") or {}, "runtimeConfig": body.get("runtimeConfig") or {},
                       **{k: body.get(k) for k in ("name", "role", "title", "capabilities", "adapterType", "runner")},
                       "adapterConfig": config}
                self.agents[agent_id] = row
                self.instructions[agent_id] = DEFAULT_INSTRUCTIONS
                self.harness_checks.append(agent_id)
                return httpx.Response(201, json=self._redacted(row))
            return httpx.Response(200, json=[self._redacted(a) for a in self.agents.values() if a["companyId"] == m.group(1)])

        if m := re.fullmatch(r"/agents/([^/]+)/lifecycle/retry", path):
            self.harness_checks.append(m.group(1))
            return httpx.Response(200, json={})

        if m := re.fullmatch(r"/agents/([^/]+)/instructions-bundle", path):
            row = self.agents[m.group(1)]
            row["adapterConfig"]["instructionsBundleMode"] = body["mode"]
            return httpx.Response(200, json={"mode": body["mode"]})

        if m := re.fullmatch(r"/agents/([^/]+)/instructions-bundle/file", path):
            agent_id = m.group(1)
            current = self.instructions[agent_id]
            if method == "PUT":
                if body.get("baseRevisionId") != _revision_id(current):
                    return httpx.Response(409, json={"error": "Instructions changed since the base revision.",
                                                     "code": "INSTRUCTION_REVISION_CONFLICT"})
                self.instructions[agent_id] = body["content"]
                current = body["content"]
            return httpx.Response(200, json={"path": "AGENTS.md", "content": current, "contentHash": _hash(current),
                                             "revision": {"id": _revision_id(current), "contentHash": _hash(current)}})

        if m := re.fullmatch(r"/agents/([^/]+)", path):
            row = self.agents[m.group(1)]
            if method == "PATCH":
                if "adapterConfig" in body:
                    incoming = self._restore_redacted(row["id"], body["adapterConfig"])
                    base = {} if body.get("replaceAdapterConfig") else row["adapterConfig"]
                    kept = {k: row["adapterConfig"][k] for k in INSTRUCTION_KEYS if k in row["adapterConfig"]}
                    row["adapterConfig"] = {**self._store_config(row["id"], row["adapterType"], {**base, **incoming}), **kept}
                    self.harness_checks.append(row["id"])
                for key in ("name", "role", "title", "capabilities", "runtimeConfig", "metadata"):
                    if key in body:
                        row[key] = body[key]
            return httpx.Response(200, json=self._redacted(row))

        if m := re.fullmatch(r"/companies/([^/]+)/projects", path):
            if method == "POST":
                project_id = self._id("project")
                row = {"id": project_id, "companyId": m.group(1), "archivedAt": None,
                       **{k: v for k, v in body.items() if k != "workspace"}}
                self.projects[project_id] = row
                self.workspaces[project_id] = [{"id": self._id("ws"), **body["workspace"]}] if body.get("workspace") else []
                return httpx.Response(201, json=row)
            return httpx.Response(200, json=[p for p in self.projects.values() if p["companyId"] == m.group(1)])
        if m := re.fullmatch(r"/projects/([^/]+)/workspaces", path):
            if method == "POST":
                row = {"id": self._id("ws"), **body}
                self.workspaces[m.group(1)].append(row)
                return httpx.Response(201, json=row)
            return httpx.Response(200, json=self.workspaces[m.group(1)])
        if m := re.fullmatch(r"/projects/([^/]+)/workspaces/([^/]+)", path):
            row = next(w for w in self.workspaces[m.group(1)] if w["id"] == m.group(2))
            row.update(body)
            return httpx.Response(200, json=row)
        if m := re.fullmatch(r"/projects/([^/]+)", path):
            self.projects[m.group(1)].update(body)
            return httpx.Response(200, json=self.projects[m.group(1)])

        return httpx.Response(404, json={"error": f"fake: no route {method} {path}"})
