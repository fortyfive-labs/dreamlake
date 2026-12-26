"""First-class runnable definitions, including inline and note-backed agents.

Definitions do not start sessions. Requests use the caller's existing client
identity; the server checks current namespace, project and note permissions.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, NotRequired, TypedDict, cast
from urllib.parse import quote
from .runnable_policies import RunnableOwnerPolicy, RunnableOwnerPolicyRecord, RunnableOwnerPolicyList, PolicyInputCheck

if TYPE_CHECKING:
    from ._client import DreamLakeClient


class RunnableSkill(TypedDict):
    kind: Literal["note", "folder"]
    id: str


class RunnableContent(TypedDict):
    instructionNoteId: str
    skills: NotRequired[list[RunnableSkill]]


class RunnableFields(TypedDict, total=False):
    name: str
    module: str
    qualname: str
    kind: str
    description: str | None
    markdown: str | None
    content: RunnableContent | None
    channel: dict[str, Any] | None
    metadata: dict[str, Any] | None


class RunnableCreate(RunnableFields, total=False):
    projects: list[str]


class RunnableUpdate(RunnableFields, total=False):
    archived: bool
    expectedUpdatedAt: str


class Runnable(TypedDict):
    id: str
    namespaceId: str
    name: str
    module: str
    qualname: str
    kind: str
    description: str | None
    markdown: str | None
    content: RunnableContent | None
    channel: dict[str, Any] | None
    metadata: dict[str, Any] | None
    publishedDefinitionVersion: str | None
    latestVersion: str | None
    archivedAt: str | None
    createdAt: str
    updatedAt: str


class RunnablePage(TypedDict):
    runnables: list[Runnable]
    page: int
    pageSize: int
    total: int
    totalPages: int


class RunnableDeleteResult(TypedDict):
    success: bool


class ExecutionNamespace(TypedDict):
    id: str


class ExecutionUdf(TypedDict):
    runnableId: str
    name: str
    versionId: str
    version: str
    sourceFile: str
    entrypoint: str
    archivePath: str


class ExecutionRepo(TypedDict):
    id: str
    remote: str


class ExecutionArchive(TypedDict):
    sha256: str
    format: Literal["dreamrc-mounts"]


class ExecutionControlPlane(TypedDict):
    origin: str
    namespace: str
    codeRepoId: str
    commit: str
    archiveKey: str
    storageName: str


class ExecutionRuntime(TypedDict):
    environment: Literal["uv-sync-locked-v1"]
    implementation: Literal["CPython"]
    pythonVersion: str
    projectPath: str
    lockSha256: str
    pyprojectSha256: str


class ExecutionRunner(TypedDict):
    protocol: Literal["dreamlake-bound-udf-v1"]


class RunnableExecutionBinding(TypedDict):
    """Existing immutable binding contract; contents are validated by the server."""
    protocol: Literal["dreamlake-execution-binding-v1"]
    namespace: ExecutionNamespace
    udf: ExecutionUdf
    repo: ExecutionRepo
    repoSnapshot: ExecutionNamespace
    archive: ExecutionArchive
    controlPlane: ExecutionControlPlane
    runtime: ExecutionRuntime
    runner: ExecutionRunner


class RunnableExecutionRecord(TypedDict):
    id: str
    namespaceId: str
    runnableId: str
    executionDigest: str
    canonical: str
    binding: RunnableExecutionBinding
    createdAt: str


class RunnableExecutionList(TypedDict):
    executions: list[RunnableExecutionRecord]


def _execution_digest(value: str) -> str:
    import re
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("Use the full lowercase execution digest")
    return value


def _policy_revision(value: str) -> str:
    import re
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("Use the full lowercase policy revision")
    return value


class RunnableError(Exception):
    """A server refusal, exposing the status and error code without its body."""

    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


def _segment(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or value in {".", ".."}:
        raise ValueError(f"An explicit {label} is required")
    return quote(value, safe="")


def _version(value: str) -> str:
    import re
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("Use the full definition version hash")
    return value


class Runnables:
    def __init__(self, client: DreamLakeClient):
        self.client = client

    def _request(self, namespace: str, method: str = "GET", *,
                 runnable: str | None = None, payload: Any = None,
                 params: dict[str, Any] | None = None, suffix: str = "") -> dict[str, Any] | None:
        path = f"/namespaces/{_segment(namespace, 'namespace')}/runnables"
        if runnable is not None:
            path += "/" + _segment(runnable, "runnable ID or name")
        path += suffix
        with self.client.http() as http:
            response = http.request(method, path, json=payload, params=params)
        if not response.is_success:
            try:
                body = response.json()
                code = (body.get("code") or body.get("error")) if isinstance(body, dict) else None
                if isinstance(code, dict):
                    code = code.get("code")
            except ValueError:
                code = None
            raise RunnableError(response.status_code, code if isinstance(code, str) and code else "RUNNABLE_REQUEST_FAILED")
        if method == "DELETE" and not response.content:
            return None
        try:
            body = response.json()
        except ValueError:
            raise RunnableError(response.status_code, "INVALID_RUNNABLE_RESPONSE") from None
        if not isinstance(body, dict):
            raise RunnableError(response.status_code, "INVALID_RUNNABLE_RESPONSE")
        return body

    def list(self, namespace: str, *, kind: str | None = None,
             module: str | None = None, include_archived: bool = False,
             page: int = 1, page_size: int = 50) -> RunnablePage:
        """List a single server-authorized page; archived definitions are hidden by default."""
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= 200:
            raise ValueError("page must be positive and page_size must be between 1 and 200")
        if not isinstance(include_archived, bool):
            raise ValueError("include_archived must be a boolean")
        params: dict[str, Any] = {"page": page, "pageSize": page_size,
                                  "includeArchived": str(include_archived).lower()}
        if kind is not None:
            params["kind"] = kind
        if module is not None:
            params["module"] = module
        return cast(RunnablePage, self._request(namespace, params=params))

    def get(self, namespace: str, runnable: str) -> Runnable:
        """Read by database ID or name, including an archived definition."""
        return cast(Runnable, self._request(namespace, runnable=runnable))

    def create(self, namespace: str, definition: RunnableCreate) -> Runnable:
        """Create a definition and optional project filings in one transaction.

        Set kind='agent'; choose inline markdown or content references. Supply
        a dotted name or module and qualname. Creating never starts execution.
        """
        return cast(Runnable, self._request(namespace, "POST", payload=definition))

    def update(self, namespace: str, runnable: str, changes: RunnableUpdate) -> Runnable:
        """Patch only supplied fields. expectedUpdatedAt rejects stale saves with 409.

        Omitted content, metadata and archive state remain unchanged. To switch
        from referenced notes to inline instructions, send content=None with
        markdown; to switch back, send markdown=None with content.
        """
        return cast(Runnable, self._request(namespace, "PATCH", runnable=runnable, payload=changes))

    def definition_versions(self, namespace: str, runnable: str, *, page: int = 1,
                            page_size: int = 20) -> dict[str, Any]:
        """List immutable whole-agent releases; prompt bodies are detail-only."""
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= 200:
            raise ValueError("Invalid pagination")
        return cast(dict[str, Any], self._request(namespace, runnable=runnable,
                    suffix="/definition-versions", params={"page": page, "pageSize": page_size}))

    def definition_version(self, namespace: str, runnable: str, version: str) -> dict[str, Any]:
        """Read a frozen definition with current permissions on all referenced memos."""
        return cast(dict[str, Any], self._request(namespace, runnable=runnable,
                    suffix="/definition-versions/" + _version(version)))

    def publish_definition(self, namespace: str, runnable: str, *, expected_updated_at: str,
                           label: str | None = None) -> dict[str, Any]:
        """Publish and activate the saved draft. A stale timestamp returns 409; no retry."""
        payload = {"expectedUpdatedAt": expected_updated_at}
        if label is not None:
            payload["label"] = label
        return cast(dict[str, Any], self._request(namespace, "POST", runnable=runnable,
                    suffix="/definition-versions", payload=payload))

    def activate_definition(self, namespace: str, runnable: str, version: str, *,
                            expected_updated_at: str) -> dict[str, Any]:
        """Roll back to an immutable release without changing the editable draft."""
        return cast(dict[str, Any], self._request(namespace, "POST", runnable=runnable,
                    suffix="/definition-versions/" + _version(version) + "/activate",
                    payload={"expectedUpdatedAt": expected_updated_at}))

    def delete(self, namespace: str, runnable: str) -> RunnableDeleteResult | None:
        """Soft-delete and remove project filings; immutable versions are retained."""
        return cast(RunnableDeleteResult | None, self._request(namespace, "DELETE", runnable=runnable))

    def execution_bindings(self, namespace: str, runnable: str) -> RunnableExecutionList:
        """Read at most 200 bindings, newest first; not a paginated complete history.

        Requires current Runnable read access. Includes private binding metadata;
        this is not a caller-safe projection for a run-only partner.
        """
        return cast(RunnableExecutionList, self._request(
            namespace, runnable=runnable, suffix="/executions"))

    def execution_binding(self, namespace: str, runnable: str,
                          execution_digest: str) -> RunnableExecutionRecord:
        """Read one exact binding. Never submits or resolves a mutable latest pin."""
        return cast(RunnableExecutionRecord, self._request(
            namespace, runnable=runnable, suffix="/executions/" + _execution_digest(execution_digest)))

    def register_execution(self, namespace: str, runnable: str,
                           binding: RunnableExecutionBinding, *,
                           execution_digest: str | None = None) -> RunnableExecutionRecord:
        """Register existing snapshot/runtime references, without upload or execution.

        The server validates references and computes the canonical digest. An
        optional expected digest must match. Identical content reuses its record;
        changed content creates a new binding. No automatic mutation retry.
        """
        payload: dict[str, Any] = {"binding": binding}
        if execution_digest is not None:
            payload["executionDigest"] = _execution_digest(execution_digest)
        return cast(RunnableExecutionRecord, self._request(
            namespace, "POST", runnable=runnable, suffix="/executions", payload=payload))

    def policies(self, namespace: str, runnable: str) -> RunnableOwnerPolicyList:
        """Read at most 200 owner policies, newest first; no complete-history claim."""
        return cast(RunnableOwnerPolicyList, self._request(namespace, runnable=runnable, suffix="/policies"))

    def policy(self, namespace: str, runnable: str, revision: str) -> RunnableOwnerPolicyRecord:
        """Inspect exact retained metadata under current Runnable read permission."""
        return cast(RunnableOwnerPolicyRecord, self._request(
            namespace, runnable=runnable, suffix="/policies/" + _policy_revision(revision)))

    def register_policy(self, namespace: str, runnable: str, policy: RunnableOwnerPolicy, *,
                        revision: str | None = None) -> RunnableOwnerPolicyRecord:
        """Register reviewed owner metadata without launching work or granting access.

        The server rechecks current Runnable and target authority even for a
        duplicate. Changed content creates another revision. No automatic retry.
        """
        payload: dict[str, Any] = {"policy": policy}
        if revision is not None:
            payload["revision"] = _policy_revision(revision)
        return cast(RunnableOwnerPolicyRecord, self._request(
            namespace, "POST", runnable=runnable, suffix="/policies", payload=payload))

    def check_policy_inputs(self, namespace: str, runnable: str, revision: str,
                            inputs: dict[str, Any]) -> PolicyInputCheck:
        """Read-only validation; does not contact a worker, submit work or echo inputs."""
        return cast(PolicyInputCheck, self._request(namespace, "POST", runnable=runnable,
                    suffix="/policies/" + _policy_revision(revision) + "/check-inputs", payload={"inputs": inputs}))

    def archive(self, namespace: str, runnable: str, *, expected_updated_at: str | None = None) -> Runnable:
        """Hide from the default catalog without changing instructions or filings."""
        return self._archive(namespace, runnable, True, expected_updated_at)

    def restore(self, namespace: str, runnable: str, *, expected_updated_at: str | None = None) -> Runnable:
        """Restore an archived definition; does not restore a deleted resource."""
        return self._archive(namespace, runnable, False, expected_updated_at)

    def _archive(self, namespace: str, runnable: str, archived: bool,
                 expected_updated_at: str | None) -> Runnable:
        changes: RunnableUpdate = {"archived": archived}
        if expected_updated_at is not None:
            changes["expectedUpdatedAt"] = expected_updated_at
        return self.update(namespace, runnable, changes)
