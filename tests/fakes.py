"""In-memory stand-in for the subset of the Paperclip REST API pagent uses.

It models only behavior pagent depends on: idempotent issue creation,
documents with revision authors, the review-stage interception of `done`, and
run lookup. It is not a Paperclip simulator; real behavior is covered by the
integration tests against a live server.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

import httpx


class FakePaperclip:
    def __init__(self, *, actor_agent_id: str = "hermes", company_id: str = "co1"):
        self.company_id = company_id
        self.actor_agent_id = actor_agent_id
        self.issues: dict[str, dict[str, Any]] = {}
        self.keys: dict[str, str] = {}
        self.docs: dict[tuple[str, str], dict[str, Any]] = {}
        self.revisions: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self.runs: dict[str, dict[str, Any]] = {}
        self.comments: dict[str, list[dict[str, Any]]] = {}
        self.projects: dict[str, dict[str, Any]] = {}
        self.add_project("proj1", "sample-app", repo_path=None, base_ref="main")
        self.calls: list[tuple[str, str]] = []
        self.bodies: list[dict[str, Any]] = []
        self.fail_next: list[int] = []
        self.fail_on: dict[tuple[str, str], list[int]] = {}
        self.counter = 0

    # -- helpers -----------------------------------------------------------
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def _resolve(self, ref: str) -> dict[str, Any] | None:
        if ref in self.issues:
            return self.issues[ref]
        for issue in self.issues.values():
            if issue["identifier"] == ref:
                return issue
        return None

    def add_project(self, project_id: str, name: str, *, repo_path: str | None, base_ref: str = "main") -> None:
        self.projects[project_id] = {
            "id": project_id, "name": name, "archivedAt": None,
            "primaryWorkspace": {"cwd": repo_path, "repoRef": base_ref} if repo_path else None,
            "executionWorkspacePolicy": {"workspaceStrategy": {"type": "git_worktree", "baseRef": base_ref}},
        }

    def add_doc_revision(self, issue_id: str, key: str, body: str, *, agent: str | None, user: str | None = None) -> None:
        rev = {"id": str(uuid.uuid4()), "createdByAgentId": agent, "createdByUserId": user, "body": body}
        self.revisions.setdefault((issue_id, key), []).insert(0, rev)
        self.docs[(issue_id, key)] = {"key": key, "body": body, "latestRevisionId": rev["id"]}

    # -- request handling --------------------------------------------------
    def handle(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path.removeprefix("/api")
        self.calls.append((method, path))
        if self.fail_next:
            return httpx.Response(self.fail_next.pop(0), json={"error": "injected"})
        if self.fail_on.get((method, path)):
            return httpx.Response(self.fail_on[(method, path)].pop(0), json={"error": "injected"})
        body = json.loads(request.content) if request.content else None
        if body is not None and method != "GET":
            self.bodies.append(dict(body))
        actor = self.actor_agent_id

        if re.fullmatch(r"/companies/[^/]+/projects", path):
            return httpx.Response(200, json=list(self.projects.values()))

        if m := re.fullmatch(r"/companies/([^/]+)/issues", path):
            if method == "POST":
                key = body.get("idempotencyKey")
                if key and key in self.keys:
                    return httpx.Response(200, json={**self.issues[self.keys[key]], "deduplicated": True, "deduplicationReason": "idempotency_key"})
                self.counter += 1
                issue = {
                    "id": f"issue-{self.counter}", "identifier": f"PER-{self.counter}", "companyId": m.group(1),
                    "createdByAgentId": actor, "createdByUserId": None, "responsibleUserId": "local-board",
                    "executionState": None, **{k: v for k, v in body.items() if k != "idempotencyKey"},
                }
                self.issues[issue["id"]] = issue
                if key:
                    self.keys[key] = issue["id"]
                return httpx.Response(201, json=issue)
            project_id = request.url.params.get("projectId")
            rows = [i for i in self.issues.values() if not project_id or i.get("projectId") == project_id]
            return httpx.Response(200, json=rows)

        if m := re.fullmatch(r"/issues/([^/]+)/documents/([^/]+)/revisions", path):
            issue = self._resolve(m.group(1))
            return httpx.Response(200, json=self.revisions.get((issue["id"], m.group(2)), []))

        if m := re.fullmatch(r"/issues/([^/]+)/documents/([^/]+)", path):
            issue = self._resolve(m.group(1))
            k = (issue["id"], m.group(2))
            if method == "GET":
                return httpx.Response(200, json=self.docs[k]) if k in self.docs else httpx.Response(404, json={"error": "not found"})
            self.add_doc_revision(issue["id"], m.group(2), body["body"], agent=actor)
            return httpx.Response(200, json=self.docs[k])

        if m := re.fullmatch(r"/issues/([^/]+)/heartbeat-context", path):
            issue = self._resolve(m.group(1))
            return httpx.Response(200, json={"currentExecutionWorkspace": issue.get("_workspace")})

        if m := re.fullmatch(r"/issues/([^/]+)/runs", path):
            issue = self._resolve(m.group(1))
            return httpx.Response(200, json=[r for r in self.runs.values() if r.get("issueId") == issue["id"]])

        if m := re.fullmatch(r"/issues/([^/]+)/comments", path):
            issue = self._resolve(m.group(1))
            return httpx.Response(200, json=self.comments.get(issue["id"], []))

        if m := re.fullmatch(r"/issues/([^/]+)", path):
            issue = self._resolve(m.group(1))
            if issue is None:
                return httpx.Response(404, json={"error": "Issue not found"})
            if method == "GET":
                return httpx.Response(200, json=issue)
            comment = body.pop("comment", None)
            if comment:
                self.comments.setdefault(issue["id"], []).insert(0, {"body": comment, "authorAgentId": actor})
            issue.update(body)
            return httpx.Response(200, json=issue)

        if m := re.fullmatch(r"/heartbeat-runs/([^/]+)", path):
            run = self.runs.get(m.group(1))
            return httpx.Response(200, json=run) if run else httpx.Response(404, json={"error": "Run not found"})

        if re.fullmatch(r"/companies/[^/]+/agents", path):
            return httpx.Response(200, json=[{"id": "codex", "name": "Codex Engineer"}, {"id": "verifier", "name": "Acceptance Verifier"},
                                             {"id": "hermes", "name": "Hermes"}])
        return httpx.Response(404, json={"error": f"fake: no route {method} {path}"})
