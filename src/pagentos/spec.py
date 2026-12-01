"""Desired Paperclip configuration (ADR-0008).

Public part, in the repository: paperclip/company.yaml and paperclip/agents/<slug>/{agent.yaml,AGENTS.md}.
Private part, in the data directory: pagentos.yaml with the model gateway and private projects (no keys).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .config import ConfigError, check_gateway_url, check_model_id

SLUG_RE = r"^[a-z0-9][a-z0-9-]{0,63}$"
NAME_RE = r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,99}$"
PLACEHOLDER_RE = re.compile(r"\{\{\s*agent_id:([a-z0-9][a-z0-9-]*)\s*\}\}")
LOCAL_CONFIG = "pagentos.yaml"
# Machine-specific or managed by Paperclip: apply writes these itself, an agent.yaml must not.
RESERVED_ADAPTER_KEYS = {
    "command", "cwd", "env", "extraArgs", "args", "paperclipSkillSync", "promptTemplate", "bootstrapPromptTemplate",
    "instructionsFilePath", "instructionsBundleMode", "instructionsRootPath", "instructionsEntryFile",
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompanySpec(_Strict):
    name: str = Field(pattern=NAME_RE)
    description: str | None = None


class ProjectSpec(_Strict):
    name: str = Field(pattern=NAME_RE)
    # Relative to the data directory, or absolute.
    repo: str = Field(min_length=1)
    # The branch worktrees start from; default: the repository's current branch.
    baseRef: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
    description: str | None = None


class GatewaySpec(_Strict):
    baseUrl: str
    model: str

    @field_validator("baseUrl")
    @classmethod
    def _url(cls, value: str) -> str:
        return check_gateway_url(value)

    @field_validator("model")
    @classmethod
    def _model(cls, value: str) -> str:
        return check_model_id(value)


class AgentFile(_Strict):
    name: str = Field(pattern=NAME_RE)
    role: str = "general"
    title: str | None = None
    capabilities: str | None = None
    adapterType: str = Field(min_length=1)
    runner: Literal["legacy", "auto", "paperclip"] = "legacy"
    adapterConfig: dict[str, Any] = Field(default_factory=dict)
    runtimeConfig: dict[str, Any] = Field(default_factory=dict)

    @field_validator("adapterConfig")
    @classmethod
    def _no_reserved(cls, value: dict[str, Any]) -> dict[str, Any]:
        reserved = sorted(RESERVED_ADAPTER_KEYS & value.keys())
        if reserved:
            raise ValueError(f"{', '.join(reserved)} are written by apply for this machine; remove them from agent.yaml")
        return value


class CompanyFile(_Strict):
    company: CompanySpec
    experimental: dict[str, Literal[True]] = Field(default_factory=dict)
    agents: list[str] = Field(min_length=1)
    codexGatewaySecret: str = Field(default="pagentos-codex-gateway-key", pattern=r"^[a-z0-9][a-z0-9-]{0,99}$")
    projects: list[ProjectSpec] = Field(default_factory=list)


class LocalFile(_Strict):
    codexGateway: GatewaySpec | None = None
    projects: list[ProjectSpec] = Field(default_factory=list)


@dataclass(frozen=True)
class AgentSpec:
    slug: str
    file: AgentFile
    instructions: str


@dataclass(frozen=True)
class DesiredState:
    company: CompanySpec
    experimental: dict[str, bool]
    agents: list[AgentSpec]
    projects: list[ProjectSpec]
    gateway: GatewaySpec | None
    gateway_secret: str


def _read_yaml(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc.strerror}") from None
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from None


def _validate(model: type[_Strict], path: Path) -> Any:
    try:
        return model.model_validate(_read_yaml(path))
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or '(root)'}: {e['msg']}" for e in exc.errors())
        raise ConfigError(f"{path}: {problems}") from None


def load_desired(root: Path, data_dir: Path) -> DesiredState:
    """Read the repository's declaration and the machine's private pagentos.yaml (optional)."""
    base = root / "paperclip"
    company = _validate(CompanyFile, base / "company.yaml")
    local_path = data_dir / LOCAL_CONFIG
    local = _validate(LocalFile, local_path) if local_path.is_file() else LocalFile()

    agents: list[AgentSpec] = []
    names: set[str] = set()
    for slug in company.agents:
        if not re.fullmatch(SLUG_RE, slug):
            raise ConfigError(f"{base / 'company.yaml'}: invalid agent directory name {slug!r}")
        folder = base / "agents" / slug
        spec = _validate(AgentFile, folder / "agent.yaml")
        if spec.name in names:
            raise ConfigError(f"two agents are named {spec.name!r}")
        names.add(spec.name)
        try:
            instructions = (folder / "AGENTS.md").read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigError(f"cannot read {folder / 'AGENTS.md'}: {exc.strerror}") from None
        agents.append(AgentSpec(slug=slug, file=spec, instructions=instructions))

    slugs = {a.slug for a in agents}
    for agent in agents:
        unknown = sorted(set(PLACEHOLDER_RE.findall(agent.instructions)) - slugs)
        if unknown:
            raise ConfigError(f"{base / 'agents' / agent.slug / 'AGENTS.md'} refers to unknown agents: {', '.join(unknown)}")

    projects = [*company.projects, *local.projects]
    seen: set[str] = set()
    for project in projects:
        if project.name in seen:
            raise ConfigError(f"project {project.name!r} is declared twice (paperclip/company.yaml and {local_path})")
        seen.add(project.name)

    return DesiredState(company=company.company, experimental=dict(company.experimental), agents=agents,
                        projects=projects, gateway=local.codexGateway, gateway_secret=company.codexGatewaySecret)


def render_instructions(text: str, agent_ids: dict[str, str]) -> str:
    """Replace {{agent_id:<slug>}} with the Paperclip id of that agent."""
    return PLACEHOLDER_RE.sub(lambda m: agent_ids[m.group(1)], text)
