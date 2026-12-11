# Dreamlake Python SDK Tests

This directory contains the pytest test suite for the Dreamlake Python SDK.

See [Testing the Python SDK](../docs/testing.md) for local and remote setup. Use
`uv run pytest test/ --collect-only` to list the cases in this checkout.

```bash
uv run pytest test/test_basic_session.py
uv run pytest test/test_logging.py::TestBasicLogging
```

## Test Coverage

The test suite covers:

-  Episode creation and lifecycle management
-  Context manager usage
-  Manual open/close operations
-  Episode metadata (description, tags, folder)
-  Log levels (debug, info, warn, error, fatal)
-  Structured logging with metadata
-  Simple and nested parameter tracking
-  Parameter flattening
-  Parameter updates
-  Time-series metrics tracking
-  Batch data appending
-  Track statistics and metadata
-  File uploads with metadata
-  File checksums
-  File tagging and prefixes
-  Complete ML workflow integration
-  Hyperparameter search workflows
-  Multi-episode pipelines
-  Error handling

## Fixtures

### `temp_workspace`
Provides a temporary directory for test data (uses pytest's `tmp_path`).

### `local_episode`
Factory function to create local-mode episodes with default configuration.

Usage:
```python
def test_example(local_episode, temp_workspace):
    with local_episode(prefix="test/my-episode") as episode:
        episode.log("Test message")
```

### `sample_files`
Creates sample files for testing file uploads:
- `model.txt` - Simulated model weights
- `config.json` - Configuration file
- `results.txt` - CSV-like results

### `remote_episode` (Optional)
Factory function to create remote-mode episodes. Requires `DREAMLAKE_URL` and
`DREAMLAKE_API_KEY` env variables; skipped otherwise.

## Environment Variables

The remote Episode fixtures use the following environment settings. Other integration suites can require additional services or optional dependencies.

- `DREAMLAKE_URL` - dreamlake-server URL. The development server defaults to port 3001 and the isolated test Compose stack exposes port 3000. Unset to skip remote Episode fixtures.
- `DREAMLAKE_API_KEY` - API token for remote mode; unset = skip remote tests
- `DREAMLAKE_BSS_URL` - BSS URL for the `test_api.py` integration tests;
  unset = skip integration tests
- `TEST_VIDEO_ID` - ID of a video that exists in the BSS instance above
- `QDRANT_URL` - Qdrant URL for vector-index tests (default: `http://localhost:6333`)

## Running Remote Tests Against a Local Server

The remote client targets the current server surface: episodes live under
`/namespaces/:slug/projects/:projectSlug/episodes`, and episode-scoped
resources (logs, parameters, files, tracks) under `/episodes/:episodeId/...`.
The namespace comes from the API token (`GET /auth/me`) unless the prefix has
three segments (`namespace/project/name`); missing projects are auto-created
on first episode open.

Follow the [SDK testing guide](../docs/testing.md) to start the test server. Configure its MongoDB and S3-compatible storage before running the remote file and track cases. Export a valid test account token in `DREAMLAKE_API_KEY` and set `DREAMLAKE_URL` to the server you started.

```bash
DREAMLAKE_URL=http://localhost:3000 uv run pytest test/test_logging.py
```

## Historical server fixes

Fixed by dreamlake-server#61 (PR #65, verified live — gates removed):

- parameters create - `POST /episodes/:id/parameters` no longer 500s
  (the stray `deletedAt` writes were dropped)
- `fatal` log level - the route schema now accepts the canonical
  debug/info/warn/error/fatal set
- descendants - `GET /nodes/:id/descendants` no longer strips the
  `descendants` array from its response (no SDK test gated on this;
  listed for completeness)

Fixed by dreamlake-server#67 (PR #68, verified live — the
`server_tracks_bug` / `server_files_bug` / `server_content_bugs` gates
are removed):

- track append/read/stats/list - `services/tracks.ts` was ported onto the
  `3b2779a` schema: a Track is one row whose `chunks` Json field holds the
  manifest, with full inline chunks flushed to S3 at 1000 points
- file upload/download/list/delete - `services/files.ts` was ported onto
  the schema: files are `kind="file"` leaf Nodes; binaries live in S3
- additive wire change: track stats now also returns `name` (mirroring
  `trackName`), matching what the SDK reads
- behavior change: a malformed upload `prefix` (not starting with `/`,
  ending with `/`, or containing characters outside alphanumeric/`/`/`-`/
  `_`) now returns 400 instead of being accepted

Examples of environment-dependent skips include:

- `DREAMLAKE_URL` / `DREAMLAKE_API_KEY` unset - all remote tests skip
- `DREAMLAKE_BSS_URL` + `TEST_VIDEO_ID` unset - the BSS video integration
  tests in `test_api.py` skip
- ffmpeg not installed - video-synthesis tests in `test_api.py` skip
- Qdrant unreachable - vector-index tests skip

## Notes

- Local Episode fixtures use pytest temporary directories
- Remote tests are skipped if `DREAMLAKE_URL` is not configured
- `read_by_time` is local-only: the server no longer exposes a by-time track
  read route, so remote-only episodes raise `NotImplementedError`; hybrid
  episodes (url + root) read from local storage
