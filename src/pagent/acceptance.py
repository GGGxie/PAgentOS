"""Acceptance specification and verification evidence documents.

Both live in Paperclip as issue documents (keys `acceptance` and
`verification`). The human-readable part is markdown; the machine-readable part
is one fenced JSON block whose info string identifies it.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

ACCEPTANCE_KEY = "acceptance"
VERIFICATION_KEY = "verification"
ACCEPTANCE_TAG = "pagent-acceptance"
VERIFICATION_TAG = "pagent-verification"


class SpecError(ValueError):
    pass


class Check(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    argv: list[str] = Field(min_length=1, max_length=64)
    timeout_sec: int = Field(default=600, ge=1, le=7200)

    @field_validator("argv")
    @classmethod
    def _argv(cls, value: list[str]) -> list[str]:
        if any(not part or "\x00" in part for part in value):
            raise ValueError("argv entries must be non-empty strings")
        return value


class AcceptanceSpec(BaseModel):
    version: Literal[1] = 1
    criteria: list[str] = Field(min_length=1, max_length=20)
    checks: list[Check] = Field(min_length=1, max_length=10)
    protected_paths: list[str] = Field(default_factory=list, max_length=50)
    require_changes: bool = True
    base_sha: str | None = None
    base_ref: str | None = None

    @field_validator("criteria")
    @classmethod
    def _criteria(cls, value: list[str]) -> list[str]:
        cleaned = [c.strip() for c in value if c and c.strip()]
        if not cleaned:
            raise ValueError("at least one acceptance criterion is required")
        if any(len(c) > 500 for c in cleaned):
            raise ValueError("each criterion must be at most 500 characters")
        return cleaned

    @field_validator("protected_paths")
    @classmethod
    def _paths(cls, value: list[str]) -> list[str]:
        out = []
        for raw in value:
            p = raw.strip()
            if not p:
                continue
            pure = PurePosixPath(p)
            if pure.is_absolute() or ".." in pure.parts:
                raise ValueError(f"protected path must be repo-relative: {raw}")
            out.append(p)
        return out

    def fingerprint(self) -> str:
        """Hash of the parts that define the request. Repository state (base_sha,
        base_ref) is excluded so a replay matches the original task."""
        data = self.model_dump(exclude={"base_sha", "base_ref"})
        canonical = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def render_acceptance(spec: AcceptanceSpec) -> str:
    lines = ["# 验收规格", "", "由 pagent 生成，执行 Agent 不得修改本文档。", "", "## 验收标准", ""]
    lines += [f"{i}. {c}" for i, c in enumerate(spec.criteria, 1)]
    lines += ["", "## 验收命令（全部退出码为 0 才通过）", ""]
    lines += [f"- {c.name}: `{shell_display(c.argv)}`（超时 {c.timeout_sec}s）" for c in spec.checks]
    if spec.protected_paths:
        lines += ["", "## 受保护路径（修改即不通过）", ""]
        lines += [f"- `{p}`" for p in spec.protected_paths]
    lines += ["", "## 机器可读规格", "", f"```json {ACCEPTANCE_TAG}"]
    lines.append(json.dumps(spec.model_dump(), ensure_ascii=False, indent=2))
    lines += ["```", ""]
    return "\n".join(lines)


def parse_tagged_json(body: str, tag: str) -> dict[str, Any]:
    pattern = re.compile(r"```json[ \t]+" + re.escape(tag) + r"[ \t]*\n(.*?)\n```", re.DOTALL)
    matches = pattern.findall(body or "")
    if len(matches) != 1:
        raise SpecError(f"expected exactly one ```json {tag}``` block, found {len(matches)}")
    try:
        data = json.loads(matches[0])
    except json.JSONDecodeError as exc:
        raise SpecError(f"invalid JSON in {tag} block: {exc}") from exc
    if not isinstance(data, dict):
        raise SpecError(f"{tag} block must be a JSON object")
    return data


def parse_acceptance(body: str) -> AcceptanceSpec:
    data = parse_tagged_json(body, ACCEPTANCE_TAG)
    try:
        return AcceptanceSpec.model_validate(data)
    except ValueError as exc:
        raise SpecError(f"invalid acceptance spec: {exc}") from exc


def shell_display(argv: list[str]) -> str:
    import shlex

    return " ".join(shlex.quote(a) for a in argv)
