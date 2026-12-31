# CLI

The user-facing CLI is the **standalone DreamLake CLI**, not this package:

```bash
curl -fsSL https://dl.dreamlake.ai/install.sh | bash
```

The default installer provides `dl`. To add a tool, choose an
[official CLI plugin](https://cli.dreamlake.ai/plugins). The Python package
does not install plugins. For local Codex or Claude Code history, see
[Session Sync](https://cli.dreamlake.ai/session-sync). For a compute node,
see [Nymph](https://cli.dreamlake.ai/nymph).

`upload`, `download`, `list`, `create`, `delete` and `update`
have been removed from the Python package — install the standalone CLI and
run them there. `pip install dreamlake` does not install a
command. `python -m dreamlake` has `login`, `logout` and `profile` (see
[Log in](authentication.md#log-in)); anything else prints how to install `dl`
and fails.

What else remains in the Python package is reachable only as a module:

```bash
python -m dreamlake.cli <command> ...
```

## `append-local` — the canonical DreamDB writers

These two subcommands are **not deprecated**. `dreamlake-server` spawns them
as a subprocess to apply a workflow or an artifact into DreamDB, so their
input and output are a machine contract.

```bash
# Workflow apply. Reads a WorkflowSpec v1 JSON document on stdin.
python -m dreamlake.cli workflow append-local \
    --backend <s3-backend-url> --name <workflow-name> [--ref <dataset-ref>]

# Artifact apply. Reads the artifact content on stdin.
python -m dreamlake.cli artifact append-local \
    --backend <s3-backend-url> --id <artifactId> [--ref <dataset-ref>]
```

**Output contract.** Success is exit 0 and exactly one JSON line on stdout.
Failure is exit 1 and one JSON line on stdout as well — errors are *not*
routed to stderr, because the server parses the last non-empty line of
stdout and treats stderr only as a fallback blob.

```javascript
// workflow append-local, success
{"version": 3, "meta": {"description": "", "stageCount": 2, "nodeCount": 5, "edgeCount": 4}}

// artifact append-local, success — note there is no "meta" key.
// The two writers are not symmetric; code that assumes they are is wrong.
{"version": 7}

// either writer, failure (exit 1)
{"error": "validation", "problems": ["version: must be the literal 1", "..."]}
{"error": "open_failed", "message": "..."}
```

The bundled workflow schema in SDK 0.67.0 predates `presentation.clips`. When `jsonschema` is installed, the writer rejects a spec containing that property, even if the standalone CLI accepts it.

Do not reformat either writer's output, and do not add prints around it.

### The wrapper bin

The server spawns `${WORKFLOWS_APPLY_BIN:-dreamlake} workflow append-local …`
and `${ARTIFACTS_APPLY_BIN:-…} artifact append-local …`. The `dreamlake` on
`PATH` is the standalone TS CLI, which has no DreamDB writer, and the Python
package installs no command. Point both env vars at the wrapper shipped in this repo:

```bash
export WORKFLOWS_APPLY_BIN=/path/to/dreamlake-py/bin/dreamlake-append-local
export ARTIFACTS_APPLY_BIN=/path/to/dreamlake-py/bin/dreamlake-append-local
```

`bin/dreamlake-append-local` is a pure `exec python3 -m dreamlake.cli "$@"`
and must stay that way: anything it prints lands on the child's stdout and
corrupts the JSON contract above.

Credentials come from the environment the server hands the child — the
`AWS_*` variables — so the writers need no login.

## `artifact` and `workflow` — deprecated, still present

The standalone CLI has both groups; prefer it. These stay in the Python
package because they share their validation and append code with the
`append-local` writers above.

```bash
python -m dreamlake.cli artifact push ./dashboard.html --title "Q1 Dashboard"
python -m dreamlake.cli artifact list
python -m dreamlake.cli artifact delete <artifactId>
python -m dreamlake.cli artifact restore <artifactId>

python -m dreamlake.cli workflow push ./spec.json
python -m dreamlake.cli workflow list
```

`push` and `list` need a [login](authentication.md#log-in).

## `source` — managed DreamDB video sources

Kept because the standalone CLI has no `source` group and the write path
(CMAF slicing) lives only in the Python `dreamdb` SDK.

```bash
python -m dreamlake.cli source create <name> ...
python -m dreamlake.cli source collection create <name> --source <src> [--preset video | --schema s.json]
python -m dreamlake.cli source push ...
```

## Environment variables

```bash
export DREAMLAKE_REMOTE="http://localhost:3001"    # default workspace API server
export DREAMLAKE_API_KEY="your-api-token"
```

`--debug` as a global flag selects the Python module’s legacy local target, `http://localhost:10334`. Use the explicit remote above for the workspace stack.
