# DreamLake

Python SDK for DreamLake. `pip install dreamlake` does not install the command
line. For the `dl` command line run:

```shell
curl -fsSL https://dl.dreamlake.ai/install.sh | bash
```

To log in, run `dl login`. With only the Python package: `python -m dreamlake login`.
Or set `DREAMLAKE_API_KEY` to an
[API token](https://github.com/fortyfive-labs/dreamlake/blob/main/docs/authentication.md#api-tokens).
`dl` and Python share one login. See
[Log in](https://github.com/fortyfive-labs/dreamlake/blob/main/docs/authentication.md#log-in).

For experiment recording alone, install `dreamlake-dash` and use
`from dreamlake.dash import Experiment, RUN`. It works with or without this
package (needs `dreamlake-dash` 0.1.1 or later). `dreamlake_dash` and the
existing `dreamlake` imports give the same objects. See
[the standalone package](packages/dreamlake-dash/README.md).

A simple and flexible SDK for ML experiment tracking and data storage.

## Features

- **Three Usage Styles**: Decorator, context manager, or direct instantiation
- **Dual Operation Modes**: Remote (API server) or local (filesystem)
- **Auto-creation**: Automatically creates namespace, workspace, and folder hierarchy
- **Upsert Behavior**: Updates existing episodes or creates new ones
- **Simple API**: Minimal configuration, maximum flexibility
- **Time-Based Queries**: MCAP-like API for querying track data by timestamp ranges
- **Multi-Modal Sync**: Timestamp inheritance for synchronizing pose, images, and sensor data

## Installation

<table>
<tr>
<td>Using uv (recommended)</td>
<td>Using pip</td>
</tr>
<tr>
<td>

```shell
uv add dreamlake@0.84.2
```

</td>
<td>

```shell
pip install dreamlake==0.84.2
```

</td>
</tr>
</table>

## Project permissions

Python SDK 0.46.1 supports Workspace/Restricted Project policy, atomic restricted
creation and direct user/team grants. See the
[Project API reference](https://github.com/fortyfive-labs/dreamlake/blob/main/docs/api/projects.md)
for tested examples and the effective-audience boundary. Interactive terminal
management is provided by standalone CLI 0.117.0+, through `dl project permissions`.

## Agent definitions

Python 0.40.0 includes `DreamLakeClient.runnables` for creating and managing
agents, including main instruction memos and optional skills. Read the
[agent definition and lifecycle examples](https://github.com/fortyfive-labs/dreamlake/blob/main/docs/api/runnables.md)
and [release notes](https://github.com/fortyfive-labs/dreamlake/blob/main/docs/release-notes.md).
The source documentation links remain available while the SDK documentation
hostname is being corrected.

## CLI (deprecated — use the standalone DreamLake CLI)

The Python CLI bundled in this package is **deprecated**, and this package
installs no command. Install the standalone
[DreamLake CLI](https://github.com/dreamlake-ai/dreamlake-cli) instead —
use `dl --help` for its commands and `dl auth env use <name>` to switch environments:

```shell
curl -fsSL https://dl.dreamlake.ai/install.sh | bash
```

`upload`, `download`, `list`, `create`, `delete` and `update`
have been **removed** from this package; they live in the standalone CLI.
What is still here, reachable through `python -m dreamlake.cli`:

| Command | Status |
| --- | --- |
| `artifact append-local`, `workflow append-local` | **not deprecated** — see below |
| `artifact push\|list\|delete\|restore` | deprecated; the standalone CLI has these |
| `workflow push\|list` | deprecated; the standalone CLI has these |
| `source create\|collection create\|push` | kept — no standalone-CLI equivalent yet |
| `video upload\|download\|list` | deprecated; the standalone CLI has these |
| `login`, `logout`, `profile` | kept — they use the same saved login as `dl`; also available as `python -m dreamlake login` and so on |

### The `append-local` writers are not deprecated

`artifact append-local` and `workflow append-local` are the canonical
DreamDB writers, and **dreamlake-server spawns them as a subprocess** —
`routes/workflows.ts` for workflow apply, `routes/artifacts.ts` for
artifact apply. Their stdout is a machine contract: exactly one JSON line,
which the server parses as the last non-empty line of stdout. Errors go to
stdout too, as JSON. Do not reformat either.

```
workflow append-local  →  {"version": N, "meta": {description, stageCount, nodeCount, edgeCount}}
artifact append-local  →  {"version": N}            # no "meta" key — the two are not symmetric
error (either)         →  {"error": "...", "message": "..."}   # exit 1
```

### The wrapper bin

The server spawns `${WORKFLOWS_APPLY_BIN:-dreamlake} workflow append-local …`
and `${ARTIFACTS_APPLY_BIN:-…} artifact append-local …`. The `dreamlake` on
`PATH` is the standalone TS CLI, which has no DreamDB writer, and this
package installs no command. So point both env vars at the wrapper shipped in this repo:

```shell
export WORKFLOWS_APPLY_BIN=/path/to/dreamlake-py/bin/dreamlake-append-local
export ARTIFACTS_APPLY_BIN=/path/to/dreamlake-py/bin/dreamlake-append-local
```

It is a one-line `exec python3 -m dreamlake.cli "$@"` and must stay one —
anything the wrapper prints would corrupt the JSON contract above. It is
not registered in `[project.scripts]`, on purpose: the standalone CLI owns the
command names `dl` and `dreamlake`.

## Sandbox directory pages (0.70.9)

Published 0.70.9 adds `Sandboxes.list_resources` and
`AsyncSandboxes.list_resources`, for nineteen sandbox wire operations. Each call
observes one directory page through the existing owner-scoped LIST route, with
an explicit null cursor or the complete returned continuation. It sends one POST
and never starts a process, automatically paginates, retries or resets a cursor.

```python
sandboxes = client.sandboxes("my-team")
page = sandboxes.list_resources(sandbox_id, {
    "version": 1, "generation": generation, "path": "outputs", "cursor": None,
})
if page["nextCursor"] is not None:
    next_page = sandboxes.list_resources(sandbox_id, {
        "version": 1, "generation": generation, "path": "outputs",
        "cursor": page["nextCursor"],
    })
```

Closed inputs preserve sandbox, generation, path and root identity; JSON encoding
counts toward the list-only 8,192-byte body limit. Read remains 4,096 bytes.
Directory metadata and cursors grant no access, symlink traversal or content
snapshot. Obtain a fresh file reference before reading bytes. Timeout or lost
response can follow remote read work; neither establishes remote cancellation.
Existing sync HTTPX phase timeouts, async cancellation and object-only response
decoding remain unchanged. See [directory pages](docs/sandboxes.md#directory-pages)
for exact grammar, safe error codes and native limits. The fresh public
installation passed 457 LIST checks: the same 208 portable cases in each of the
sync and async families, plus 41 native/export checks. Each family made 61 POSTs
and refused 147 inputs locally. These generated-server checks do not establish
selected-host or provider compatibility.

## Bounded sandbox run (0.70.8)

Published 0.70.8 includes `Processes.run(input, limits, **options)` and
`await AsyncProcesses.run(...)` over the existing process start/log routes.
Its fresh public wheel/sdist and isolated installed generated-HTTP qualification
are retained; they do not qualify directory listing or a live host/provider.
The helper adds no shell or backend capability. See the
[bounded run guide](docs/sandboxes.md#bounded-run-helper).

```python
result = client.sandboxes("my-team").processes(sandbox_id).run(
    {"requestId": "caller-owned-stable-id", "generation": 1,
     "argv": ["printf", "hello"]},
    {"totalTimeoutMs": 30_000, "maxPages": 50, "maxOutputBytes": 1_048_576},
)
# Decode each base64 chunk separately; keep stdout/stderr/pty distinct.
```

All three local limits are required: 1–300000 ms, 1–1000 log dispatches and
1–8388608 retained decoded bytes. Finite integral floats are accepted for these
new limits; bool and fractional values refuse. Existing start-input grammar is
unchanged. Inputs are copied before I/O; an async call snapshots when its
coroutine executes, before the first await. One start is followed by sequential
reads, with no SDK retry, implicit stdin close, cancel, or sandbox creation.
Programs waiting for input may stay active.

Results carry exact process/generation identity, base64 output, accepted cursor,
page/byte counts and `reason`: `terminal`, `deadline`, `page_limit`,
`output_limit`, `unknown`, `gap` or `unavailable`. A nonzero exit is a result.
Whole pages are retained only if they fit; overflow preserves the earlier
cursor. `complete` requires terminal, drained, available output with no observed
truncation. Unknown never means completed. Each page is limited to 128 chunks;
these are retained-result bounds, not a transport-body allocation ceiling.

`SandboxRunError` exposes fixed `phase`/`kind`, optional status and safe partial
`progress`, without raw cause/context, request payload or server error text.
Output itself can be sensitive. Lost/malformed start acknowledgement leaves
`process` null and the remote outcome unknown. Keep the same request ID and
exact input for any explicitly requested recovery; the helper never re-POSTs.

Sync HTTPX timeouts bound phases: a trickling or custom blocking transport can
outlast total observation time, and a late successful response is discarded.
Earlier observed request failures retain their classification through joined
cleanup. Async task cancellation propagates `CancelledError` after cleanup,
without a promised partial return; sync has no task/AbortSignal cancellation.
Neither deadline nor cancellation proves remote termination or descendant
cleanup. Page limits count SDK dispatches, not internal native/custom transport
reconnects. Existing direct methods and their error semantics stay unchanged.

## Quick Start

### Remote Mode (with API Server)

```python
from dreamlake import Episode

with Episode(
    prefix="my-workspace/my-experiment",
    url="https://api.dreamlake.ai",
    root=None
) as episode:
    print(f"Episode ID: {episode.id}")
```

### Local Mode (Filesystem)

```python
from dreamlake import Episode

with Episode(
    prefix="my-workspace/my-experiment",
    root=".dreamlake"
) as episode:
    pass  # Your code here
```

See [examples/](examples/) for more complete examples.

## Native Experiment client

`DreamLakeClient().experiments.project(namespace, project)` provides complete native experiment recording (`with project.run(key)`), parameters, logs, metrics, Tracks, files, Bindrs, folders, writers and jobs. `Experiment` also records locally or through a job reporting broker. See [docs/native-experiments.md](docs/native-experiments.md).

## Dash writer

`dreamlake.experiments.dash_writer(namespace, project)` logs a run to the project's built-in Dash service with DreamLake-minted 60 s tokens (refreshed automatically) and an `ml_dash`-style surface: `params.set`, `metrics(name).log/read`, `files(prefix).upload`, `log`, `set_status`. See [docs/dash-writer.md](docs/dash-writer.md).

```python
from dreamlake.experiments import dash_writer

with dash_writer("team", "research", run_key="trial_1") as run:
    run.params.set(lr=3e-4)
    run.metrics("train").log(step=0, loss=1.2)
```

## Pipe input (0.70.7)

`client.sandboxes(namespace).processes(sandbox_id)` now has `write_stdin` and
`close_stdin`; `client.async_sandboxes(...)` provides the same methods with
`await`. Version `0.70.7` packages these additions; using them requires the
corresponding server routes. Package availability and backend deployment are
separate prerequisites. Generated loopback tests establish client behavior,
not publication, deployment or live host qualification.

For an existing ordinary process started without `terminal`:

```python
import base64

processes = client.sandboxes(namespace).processes(sandbox_id)
processes.write_stdin(process_id, {
    "generation": generation,
    "operationId": "input-1",  # Choose once and retain with these exact bytes.
    "dataBase64": base64.b64encode(b"hello\n").decode("ascii"),
})
processes.close_stdin(process_id, {
    "generation": generation,
    "operationId": "eof-1",
})
```

Each call sends at most one request. Write accepts canonical padded standard
base64 for 1–16384 bytes; empty data is not EOF. Generation is a safe positive
integer, and operation IDs are 1–128 ASCII letters, digits, `.`, `_`, `:` or
`-`, starting with a letter or digit. Other input fields are refused locally.
`SandboxPipeWriteInput`, `SandboxPipeCloseInput` and `ProcessPipeResult` are
available from `dreamlake.api`. Results are JSON objects, not schema-validated
receipts.

`accepted` means queued, not consumed. Await a write acknowledgement before
closing when ordering matters; EOF drains preceding queued bytes. Writes and
EOF share operation IDs. Reusing an ID with different input conflicts. After
an unknown outcome, never resend with a new ID: only an explicit identical
replay refers to the same operation, and recovery requires the original daemon's
retained state. Nothing retries, restarts or cancels the process automatically.

`transport_timeout_ms` preserves existing timeout behavior: sync HTTPX phase
limits, async request deadline. Async task cancellation ends local waiting;
the sync interface has no abort signal. Neither guarantees remote termination
or a hard wall-clock cleanup bound. PTY input remains `write_terminal`; byte
`0x04` is not a portable EOF operation.

## Development Setup

### Installing Dev Dependencies

To contribute to Dreamlake or run tests, install the development dependencies:

<table>
<tr>
<td>Using uv (recommended)</td>
<td>Using pip</td>
</tr>
<tr>
<td>

```shell
uv sync --extra dev
```

</td>
<td>

```shell
pip install -e ".[dev]"
```

</td>
</tr>
</table>

This installs:
- `pytest>=8.0.0` - Testing framework
- `pytest-asyncio>=0.23.0` - Async test support
- `sphinx>=7.2.0` - Documentation builder
- `sphinx-rtd-theme>=2.0.0` - Read the Docs theme
- `sphinx-autobuild>=2024.0.0` - Live preview for documentation
- `myst-parser>=2.0.0` - Markdown support for Sphinx
- `ruff>=0.3.0` - Linter and formatter
- `mypy>=1.9.0` - Type checker

### Running Tests

<table>
<tr>
<td>Using uv</td>
<td>Using pytest directly</td>
</tr>
<tr>
<td>

```shell
uv run pytest
```

</td>
<td>

```shell
pytest
```

</td>
</tr>
</table>

### Building Documentation

Documentation is built using Sphinx with Read the Docs theme.

<table>
<tr>
<td>Build docs</td>
<td>Live preview</td>
<td>Clean build</td>
</tr>
<tr>
<td>

```shell
uv run python -m sphinx -b html docs docs/_build/html
```

</td>
<td>

```shell
uv run sphinx-autobuild docs docs/_build/html
```

</td>
<td>

```shell
rm -rf docs/_build
```

</td>
</tr>
</table>

The live preview command starts a local server and automatically rebuilds when files change.

Alternatively, you can use the Makefile from within the docs directory:

```shell
cd docs
make html          # Build HTML documentation
make clean         # Clean build files
```

For maintainers, validate the package locally with `uv build`. Production
releases use the GitHub Actions trusted-publishing (OIDC) workflow from
`publish-production`, as described below; do not run `uv publish` locally.

## Automated publish

`.github/workflows/publish.yml` publishes `dreamlake` to PyPI on a GitHub
runner. It fires on one thing only — a push to the fixed branch
`publish-production` — and there is no `workflow_dispatch`, no pull-request
trigger and no approval gate. **Pushing an exact SHA to `publish-production`
publishes it.** Treat that branch as the release button it is, and restrict
who can push to it.

The version comes from the committed `pyproject.toml`; the workflow never
writes it, and refuses anything that is not a stable `x.y.z`. Everything is
built from `github.sha`, so a moving `main` cannot change what ships.
Concurrency is a repository-wide lock with `cancel-in-progress: false`.

**One-time account setup**, which this repository cannot do for itself:

| Where | What |
|---|---|
| GitHub → Settings → Environments | An environment named `production-publish`, **no required reviewers**, with its deployment-branch rule limited to `publish-production` |
| pypi.org → project `dreamlake` → Publishing | A trusted publisher: owner `fortyfive-labs`, repository `dreamlake`, workflow `publish.yml`, environment `production-publish` |

There is no API token and no secret: trusted publishing authenticates the
job's OIDC token, which is why `id-token: write` is granted and why the
runner must stay GitHub-hosted.

### Partial publish, and why there is no skip

`--skip-existing` is deliberately not used. A version already on PyPI is a
clear stop — `scripts/check-pypi-version.py` asks before anything is built —
not a green run that published nothing. Failing to *reach* PyPI is also a stop.

A partial upload **is** reconcilable, but only by uploading the missing file;
PyPI will not accept a second file under a name it already has. That is why
the build job keeps `dist/` as an artifact for three days: if the sdist landed
and the wheel did not, upload the wheel **from those retained bytes**, not from
a rebuild — a rebuild is not guaranteed to reproduce them. Re-running the whole
workflow will not do this for you: it stops at the version pre-check. If the
retained artifact is gone, yank the incomplete version and release the next one.

The build job holds no publishing credential, so the bytes exist before any
credential is in play, and the workflow refuses a `dist/` holding anything
other than exactly this version's wheel and sdist.

## Live workflows

Install with `pip install -U dreamlake`. Sign in with `dl login` or set
`DREAMLAKE_API_KEY`. Change the namespace to one you can write to.

```python
import dreamlake.workflow as wf

with wf.session("demo", namespace="acme") as run:
    agent = run.agent("Planner", intent="Check the score")
    agent.act("Measure")
    agent.data({"score": 0.9})
    agent.done()
    print(run.url)
```

The sender retries in the background. Call `run.flush()` before leaving the
block if delivery is required. It raises `wf.WorkflowError` on a missed update.
For offline work pass `sink=wf.FileSink(folder)` instead of a namespace.
Use `wf.replay(folder, wf.HttpSink("acme"))` to send it later.
Use `wf.serve("demo", handler, namespace="acme")` to handle requests from the
canvas. One program calls `handler(run, request)` for each request.
