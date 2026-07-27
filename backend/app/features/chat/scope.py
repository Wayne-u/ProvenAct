from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...persistence.models import DocumentFolder, KnowledgeBase
from ...runtime.workspace.paths import Workspace, WorkspacePathError
from ..projects.models import Project, ProjectKnowledgeBase
from ..projects.instructions import (
    ProjectInstructionsError,
    ProjectInstructionsSnapshot,
    load_project_instructions,
)
from ..rag.capabilities import retrieval_capability
from ..tools.knowledge import KnowledgeScope
from .api.schemas import (
    KnowledgeBaseReference,
    KnowledgeFolderReference,
    RunReference,
    WorkspacePathReference,
)


class ScopeError(ValueError):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class KnowledgeFolderScopeSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    folder_id: str
    display_path: str

    @model_validator(mode="after")
    def validate_values(self) -> "KnowledgeFolderScopeSnapshot":
        if not self.folder_id or not self.display_path.strip():
            raise ValueError("知识范围缺少文件夹标识")
        return self


class KnowledgeScopeSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    knowledge_base_id: str
    knowledge_base_name: str
    folders: list[KnowledgeFolderScopeSnapshot] = Field(default_factory=list)

    @property
    def folder_ids(self) -> list[str]:
        return [folder.folder_id for folder in self.folders]

    @model_validator(mode="after")
    def validate_values(self) -> "KnowledgeScopeSnapshot":
        if not self.knowledge_base_id or not self.knowledge_base_name.strip():
            raise ValueError("知识范围缺少知识库标识")
        if len(self.folder_ids) != len(set(self.folder_ids)):
            raise ValueError("知识范围包含重复文件夹")
        return self


class RunScopeSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    workspace_paths: list[str] = Field(default_factory=list)
    knowledge_bases: list[KnowledgeScopeSnapshot] = Field(default_factory=list)
    knowledge_explicit: bool = False
    warnings: list[str] = Field(default_factory=list)
    project_instructions: ProjectInstructionsSnapshot | None = None

    @model_validator(mode="after")
    def validate_values(self) -> "RunScopeSnapshot":
        if any(not path for path in self.workspace_paths):
            raise ValueError("工作区关注路径不能为空")
        if len(self.workspace_paths) != len(set(self.workspace_paths)):
            raise ValueError("工作区关注路径不能重复")
        ids = [scope.knowledge_base_id for scope in self.knowledge_bases]
        if len(ids) != len(set(ids)):
            raise ValueError("知识范围不能包含重复知识库")
        return self


@dataclass(frozen=True)
class ResolvedRunScope:
    project: Project
    workspace: Workspace
    snapshot: RunScopeSnapshot


def knowledge_tool_scopes(
    snapshot: RunScopeSnapshot, model_profile_id: str
) -> tuple[KnowledgeScope, ...]:
    return tuple(
        KnowledgeScope(
            item.knowledge_base_id,
            item.knowledge_base_name,
            tuple(item.folder_ids),
            model_profile_id,
        )
        for item in snapshot.knowledge_bases
    )


def validate_persisted_scope(
    session: Session,
    project_id: str,
    snapshot: RunScopeSnapshot,
    workspace_root: str,
) -> Workspace:
    project = session.get(Project, project_id)
    if not project:
        raise ScopeError(409, "project_not_found", "运行所属项目不存在")
    workspace = _project_workspace(project)
    if str(workspace.root).casefold() != workspace_root.casefold():
        raise ScopeError(409, "run_workspace_changed", "运行工作区与项目目录不一致")
    for path in snapshot.workspace_paths:
        try:
            target = workspace.resolve(path)
        except WorkspacePathError as exc:
            raise ScopeError(409, "workspace_scope_revoked", "运行关注路径已失效") from exc
        if not target.is_dir():
            raise ScopeError(409, "workspace_scope_revoked", "运行关注路径已失效")
    mounted = _mounted_knowledge_bases(session, project.id)
    for item in snapshot.knowledge_bases:
        if item.knowledge_base_id not in mounted:
            raise ScopeError(409, "knowledge_scope_revoked", "运行知识库授权已撤销")
        for folder_id in item.folder_ids:
            folder = session.get(DocumentFolder, folder_id)
            if (
                not folder
                or folder.knowledge_base_id != item.knowledge_base_id
                or folder.deleted_at is not None
            ):
                raise ScopeError(409, "knowledge_scope_revoked", "运行知识库文件夹授权已失效")
    return workspace


def _project_workspace(project: Project) -> Workspace:
    if project.archived_at is not None:
        raise ScopeError(409, "project_archived", "项目已归档，请先恢复")
    try:
        workspace = Workspace.reopen(project.root_path)
    except WorkspacePathError as exc:
        raise ScopeError(409, "project_root_unavailable", str(exc)) from exc
    if str(workspace.root).casefold() != project.root_key:
        raise ScopeError(409, "project_root_changed", "项目目录指向已发生变化")
    return workspace


def _workspace_paths(
    workspace: Workspace, references: list[RunReference]
) -> list[str]:
    paths: list[str] = []
    for reference in references:
        if not isinstance(reference, WorkspacePathReference):
            continue
        try:
            target = workspace.resolve(reference.path)
        except WorkspacePathError as exc:
            raise ScopeError(422, "invalid_workspace_path", str(exc)) from exc
        if not target.is_dir():
            raise ScopeError(422, "invalid_workspace_path", "项目关注路径必须是目录")
        relative = workspace.relative(target)
        normalized = relative or "."
        if normalized not in paths:
            paths.append(normalized)
    return paths


def _mounted_knowledge_bases(session: Session, project_id: str) -> dict[str, KnowledgeBase]:
    rows = session.scalars(
        select(KnowledgeBase)
        .join(
            ProjectKnowledgeBase,
            ProjectKnowledgeBase.knowledge_base_id == KnowledgeBase.id,
        )
        .where(ProjectKnowledgeBase.project_id == project_id)
        .order_by(KnowledgeBase.name)
    )
    return {knowledge_base.id: knowledge_base for knowledge_base in rows}


def _folder_display_path(session: Session, folder: DocumentFolder) -> str:
    parts = [folder.name]
    seen = {folder.id}
    parent_id = folder.parent_id
    while parent_id:
        if parent_id in seen:
            raise ScopeError(422, "knowledge_folder_invalid", "引用的知识库文件夹层级无效")
        seen.add(parent_id)
        parent = session.get(DocumentFolder, parent_id)
        if (
            not parent
            or parent.knowledge_base_id != folder.knowledge_base_id
            or parent.deleted_at is not None
        ):
            raise ScopeError(422, "knowledge_folder_invalid", "引用的知识库文件夹层级无效")
        parts.insert(0, parent.name)
        parent_id = parent.parent_id
    return "/".join(parts)


def _explicit_knowledge_scope(
    session: Session,
    mounted: dict[str, KnowledgeBase],
    references: list[RunReference],
) -> list[KnowledgeScopeSnapshot]:
    whole_ids: set[str] = set()
    folders: dict[str, list[KnowledgeFolderScopeSnapshot]] = defaultdict(list)
    ordered_ids: list[str] = []
    for reference in references:
        if not isinstance(reference, (KnowledgeBaseReference, KnowledgeFolderReference)):
            continue
        knowledge_base_id = reference.knowledge_base_id
        knowledge_base = mounted.get(knowledge_base_id)
        if not knowledge_base:
            raise ScopeError(422, "knowledge_base_not_mounted", "引用的知识库未挂载到项目")
        if knowledge_base_id not in ordered_ids:
            ordered_ids.append(knowledge_base_id)
        capability = retrieval_capability(session, knowledge_base)
        if not capability.available:
            raise ScopeError(
                422,
                "knowledge_base_unavailable",
                f"知识库“{knowledge_base.name}”当前不可检索：{capability.reason}",
            )
        if isinstance(reference, KnowledgeBaseReference):
            whole_ids.add(knowledge_base_id)
            folders.pop(knowledge_base_id, None)
            continue
        if knowledge_base_id in whole_ids:
            continue
        folder = session.get(DocumentFolder, reference.folder_id)
        if (
            not folder
            or folder.knowledge_base_id != knowledge_base_id
            or folder.deleted_at is not None
        ):
            raise ScopeError(422, "knowledge_folder_invalid", "引用的知识库文件夹无效")
        if folder.id not in {item.folder_id for item in folders[knowledge_base_id]}:
            folders[knowledge_base_id].append(
                KnowledgeFolderScopeSnapshot(
                    folder_id=folder.id,
                    display_path=_folder_display_path(session, folder),
                )
            )
    return [
        KnowledgeScopeSnapshot(
            knowledge_base_id=knowledge_base_id,
            knowledge_base_name=mounted[knowledge_base_id].name,
            folders=[] if knowledge_base_id in whole_ids else folders[knowledge_base_id],
        )
        for knowledge_base_id in ordered_ids
    ]


def reference_snapshots(snapshot: RunScopeSnapshot) -> list[dict[str, object]]:
    result: list[dict[str, object]] = [
        {"kind": "workspace_path", "path": path}
        for path in snapshot.workspace_paths
    ]
    if not snapshot.knowledge_explicit:
        return result
    for scope in snapshot.knowledge_bases:
        if not scope.folders:
            result.append(
                {
                    "kind": "knowledge_base",
                    "knowledge_base_id": scope.knowledge_base_id,
                    "knowledge_base_name": scope.knowledge_base_name,
                }
            )
            continue
        result.extend(
            {
                "kind": "knowledge_folder",
                "knowledge_base_id": scope.knowledge_base_id,
                "knowledge_base_name": scope.knowledge_base_name,
                "folder_id": folder.folder_id,
                "folder_path": folder.display_path,
            }
            for folder in scope.folders
        )
    return result


def public_scope_snapshot(snapshot: RunScopeSnapshot) -> dict[str, object]:
    result = snapshot.model_dump(mode="json", exclude={"project_instructions"})
    if snapshot.project_instructions:
        result["project_instructions"] = snapshot.project_instructions.model_dump(
            mode="json",
            exclude={"content"},
        )
    return result


def snapshot_references(snapshot: RunScopeSnapshot) -> list[RunReference]:
    references: list[RunReference] = [
        WorkspacePathReference(kind="workspace_path", path=path)
        for path in snapshot.workspace_paths
    ]
    for scope in snapshot.knowledge_bases:
        if not scope.folders:
            references.append(
                KnowledgeBaseReference(
                    kind="knowledge_base",
                    knowledge_base_id=scope.knowledge_base_id,
                )
            )
            continue
        references.extend(
            KnowledgeFolderReference(
                kind="knowledge_folder",
                knowledge_base_id=scope.knowledge_base_id,
                folder_id=folder.folder_id,
            )
            for folder in scope.folders
        )
    return references


def _default_knowledge_scope(
    session: Session, mounted: dict[str, KnowledgeBase]
) -> tuple[list[KnowledgeScopeSnapshot], list[str]]:
    scopes: list[KnowledgeScopeSnapshot] = []
    warnings: list[str] = []
    for knowledge_base in mounted.values():
        capability = retrieval_capability(session, knowledge_base)
        if capability.available:
            scopes.append(
                KnowledgeScopeSnapshot(
                    knowledge_base_id=knowledge_base.id,
                    knowledge_base_name=knowledge_base.name,
                )
            )
        else:
            warnings.append(
                f"知识库“{knowledge_base.name}”当前不可检索：{capability.reason}"
            )
    return scopes, warnings


def resolve_run_scope(
    session: Session,
    project_id: str,
    references: list[RunReference],
) -> ResolvedRunScope:
    project = session.get(Project, project_id)
    if not project:
        raise ScopeError(404, "project_not_found", "项目不存在")
    workspace = _project_workspace(project)
    try:
        project_instructions = load_project_instructions(workspace)
    except ProjectInstructionsError as exc:
        raise ScopeError(422, "invalid_project_instructions", str(exc)) from exc
    workspace_paths = _workspace_paths(workspace, references)
    mounted = _mounted_knowledge_bases(session, project.id)
    explicit = any(
        isinstance(reference, (KnowledgeBaseReference, KnowledgeFolderReference))
        for reference in references
    )
    if explicit:
        knowledge_bases = _explicit_knowledge_scope(session, mounted, references)
        warnings: list[str] = []
    else:
        knowledge_bases, warnings = _default_knowledge_scope(session, mounted)
    return ResolvedRunScope(
        project,
        workspace,
        RunScopeSnapshot(
            workspace_paths=workspace_paths,
            knowledge_bases=knowledge_bases,
            knowledge_explicit=explicit,
            warnings=warnings,
            project_instructions=project_instructions,
        ),
    )
