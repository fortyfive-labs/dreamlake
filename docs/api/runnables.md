# Agents and runnable definitions

`DreamLakeClient.runnables` creates and manages first-class runnable resources.
An agent is a runnable with `kind="agent"`; creating its definition does not
start a session. Available in [Python 0.40.0](https://pypi.org/project/dreamlake/0.40.0/)
with the deployed runnable-content and archival backend. Older installed
versions may not expose `client.runnables`.

## Immutable execution bindings

Requires Python SDK **0.70.0** or newer. These methods use existing backend
routes; check the installed SDK before using them. A UDF source version identifies one
module. An execution binding pins its complete archive, repository snapshot,
entrypoint, locked runtime and runner. An invocation/attempt is separate.

```python
import os
from dreamlake import DreamLakeClient

client = DreamLakeClient()
digest = os.environ["EXECUTION_DIGEST"]  # Full digest returned by an earlier bind.
bindings = client.runnables.execution_bindings("acme", "recipes.process")
pinned = client.runnables.execution_binding("acme", "recipes.process", digest)
# Only when asked to register this already-prepared binding:
stored = client.runnables.register_execution(
    "acme", "recipes.process", pinned["binding"], execution_digest=digest,
)
assert stored["executionDigest"] == pinned["executionDigest"]
```

`execution_bindings` reads `GET /namespaces/{namespace}/runnables/{id}/executions`
and returns `{"executions": [...]}`: at most 200 records, newest first, without
pagination. It is not a complete history. `execution_binding` reads the exact
full lowercase digest at `/executions/{digest}`, including older bindings not
in the listing. No method selects a mutable latest pin.

`register_execution` sends `POST /executions` with `binding` and an optional
`executionDigest`. The server validates references and computes the canonical
digest. Identical content reuses its immutable record; a different binding
creates a different digest. An optional expected digest must match. The typed
`RunnableExecutionRecord` preserves `canonical`, `binding`, IDs and creation
time; `RunnableExecutionBinding` describes the stored contract.

These methods do not upload code, install a runtime, launch work or retry a
mutation. Server refusals remain `RunnableError` with their status/code. Reads
require existing Runnable read authority and include private binding metadata;
they are not partner run-only access. Registration retains its existing server
permissions. For actual execution and receipts use the documented
[bound execution workflow](https://cli.dreamlake.ai/bound-execution).

## Inline instructions

```python
from dreamlake import DreamLakeClient
from dreamlake.api.runnables import RunnableCreate

client = DreamLakeClient()  # Uses DREAMLAKE_API_KEY or your saved login.
definition: RunnableCreate = {
    "name": "agents.research",
    "kind": "agent",
    "description": "Read selected notes and summarize their evidence.",
    "markdown": "Read the notes the user selects. Cite their titles and explain uncertainty.",
    "metadata": {
        "agent": {
            "runtime": "builtin-v1",
            "tools": ["dreamlake_notes_read"],
        },
    },
    "projects": ["dreamlake"],
}
agent = client.runnables.create("fortyfive", definition)
print(agent["id"])
```

A dotted `name` supplies module and qualified name. Alternatively provide
`module` and `qualname`, with an optional display `name`. Project slugs in
`projects` create actual project filings in the same transaction. Missing
projects or insufficient filing authority reject the whole create.

## Main instruction memo and skills

Use existing memo and folder database IDs. The main instruction memo is required;
optional skills are individual memos or folders of memos. Memos must be readable
by the caller and belong to the runnable's namespace; folders must be readable
project folders in that namespace. Defining an agent grants no memo access to
other people. At selection and execution, the built-in runtime reads referenced
memos with the executing caller's permissions and checks their revisions.

```python
import os
from dreamlake import DreamLakeClient

client = DreamLakeClient()
agent = client.runnables.create("fortyfive", {
    "module": "agents",
    "qualname": "writer",
    "name": "Writing assistant",
    "kind": "agent",
    "content": {
        "instructionNoteId": os.environ["INSTRUCTION_NOTE_ID"],
        "skills": [
            {"kind": "note", "id": os.environ["STYLE_NOTE_ID"]},
            {"kind": "folder", "id": os.environ["SKILLS_FOLDER_ID"]},
        ],
    },
    "metadata": {"agent": {"runtime": "builtin-v1", "tools": ["dreamlake_notes_read"]}},
    "projects": ["dreamlake"],
})
```

Choose `content` or inline `markdown`. To switch an existing inline definition
to memo references, update with `markdown=None` and `content={...}`. To switch
back, send `content=None` and `markdown="..."`. Up to 20 skill references are
accepted. The built-in runtime bounds expansion to 20 folders, 200 children per
folder, 50 distinct memos and 16,000 characters of combined instructions.

## Read, edit, archive, restore and delete

```python
page = client.runnables.list("fortyfive", kind="agent", page=1, page_size=50)
agent = client.runnables.get("fortyfive", agent["id"])
updated = client.runnables.update("fortyfive", agent["id"], {
    "description": "Summarize evidence from the selected notes.",
    "expectedUpdatedAt": agent["updatedAt"],
})
archived = client.runnables.archive(
    "fortyfive", updated["id"], expected_updated_at=updated["updatedAt"],
)
all_agents = client.runnables.list("fortyfive", kind="agent", include_archived=True)
restored = client.runnables.restore(
    "fortyfive", archived["id"], expected_updated_at=archived["updatedAt"],
)
# Soft-delete only when the definition is no longer needed:
# client.runnables.delete("fortyfive", restored["id"])
```

Lists return `runnables`, `page`, `pageSize`, `total`, and `totalPages`.
`include_archived=True` includes both active and archived definitions. Archival
retains instructions, versions and project filings; unrelated edits preserve
archive state. Restore clears archival only and cannot revive a deleted
runnable. Delete removes project filings while retaining immutable version
history.

Updates leave omitted fields unchanged. `metadata`, when supplied, replaces the
metadata object; read the latest definition and preserve unrelated keys when
editing its agent spec. `expectedUpdatedAt` compares the server timestamp
atomically; a stale save raises `RunnableError` with status `409`. Preserve the
local draft, reload, reconcile and submit a new update. The SDK never retries a
mutation automatically. Server errors expose `status` and `code`, not their
response body.

Explicit project READ/WRITE grants can grant catalog reads and definition
updates through live filings. They do not grant deletion, redistribution,
version publication or execution rights. Source memos retain their own access
checks. Namespace authority still applies to creating or deleting runnables.

Existing definitions can also be filed through
`client.projects.attach(namespace, project, "runnable", agent_id)` and detached
with `client.projects.detach(...)`. Use the database ID for attachments.

## Owner target and input policies

**Unreleased candidate:** these methods need the owner-policy backend and a
matching SDK release. They are not available in Python SDK 0.70.0.

An owner policy retains an exact execution binding, Host/enrollment, connection,
worker, queue and closed input contract under an immutable revision. Registration
stores metadata; it does not grant access or submit work. Current Runnable
management and target ownership are checked even for an identical registration.
Inspection requires current Runnable read permission. Historical inspection
does not establish that the target is still available.

```python
import os
from dreamlake.api.runnable_policies import RunnableOwnerPolicy

policy_revision = os.environ["POLICY_REVISION"]
policies = client.runnables.policies("acme", "recipes.process")
pinned = client.runnables.policy("acme", "recipes.process", policy_revision)
checked = client.runnables.check_policy_inputs(
    "acme", "recipes.process", policy_revision, {"piles": ["9-101"], "repeats": 2},
)
# Only when registering an explicitly reviewed document:
document: RunnableOwnerPolicy = pinned["policy"]
registered = client.runnables.register_policy(
    "acme", "recipes.process", document, revision=pinned["revision"],
)
```

Set `POLICY_REVISION` to the complete lowercase revision of a reviewed policy
whose input contract accepts the example's `piles` and `repeats` fields.
There is no mutable
`latest` selection or prefix lookup. Listing returns `{"policies": [...]}` with
at most 200 records, newest first; exact reads can retrieve older retained
revisions. Keep the returned `canonical` string when recording identity.

These methods wrap `/runnables/{id}/policies` (list and register),
`/policies/{revision}` (exact read) and `/policies/{revision}/check-inputs`
(read-only POST with an `inputs` object). The preview returns `valid` and
`inputBytes`; it never contacts the worker, echoes input values or submits work.
Values are sent unchanged, without schema coercion or defaults. See the
[policy contract](https://cli.dreamlake.ai/runnable-api#owner-target-and-input-policies)
for supported schema fields and bounds once that candidate documentation ships.

Optional `revision` on registration verifies the expected immutable content.
Changed content creates a new revision. `RunnableError` retains the status and
error code; failures do not cause automatic retries or execution fallback.
Policy-aware launch, partner grants, caller-owned outputs, log disclosure,
concurrency and billing are separate unreleased work.

## Whole-agent releases

Available in Python SDK 0.55.0+ with the definition-version backend.

Draft updates are independent of published definitions. Publish a reviewed draft
using its `updatedAt`; stale changes return `RunnableError` with status 409.

```python
agents = client.runnables
draft = agents.get("fortyfive", agent["id"])
release = agents.publish_definition("fortyfive", draft["id"],
    expected_updated_at=draft["updatedAt"], label="v1")
history = agents.definition_versions("fortyfive", draft["id"], page=1, page_size=20)
frozen = agents.definition_version("fortyfive", draft["id"], release["version"])
current = agents.get("fortyfive", draft["id"])
agents.activate_definition("fortyfive", draft["id"], release["version"],
    expected_updated_at=current["updatedAt"])
```

A release freezes the README template (`metadata.readme`), prompt, configuration,
source-version reference and resolved memo content/revisions. Activation changes
`publishedDefinitionVersion` and preserves the editable draft. Existing
`latestVersion` still means executable source. Labels are optional display names;
the full content hash identifies a release. Duplicate content reuses the original
release. History returns bounded summaries; detail checks current source memo
permissions. After an uncertain write, read the head/history before retrying.
These helpers do not retry writes or start execution.
