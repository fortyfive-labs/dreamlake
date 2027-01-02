# Release notes

## 0.86.0 — An attached session has the readers of its saved session

Before, everyone who could read the workflow could read an attached session. Now
the [background reporter](workflow.md#attach-in-the-background-provisional)
saves the session in DreamLake as private and connects the run to it. Only people
who can read the saved session can open the canvas. When you share the session
or stop sharing it, the canvas follows.

You must run `allow` again, because this saves the working directory of the session
with it. A session that is already saved keeps its namespace and its readers: attach it there.
`public` in the answer tells that every signed-in person can read it.
A run from an earlier version becomes private when you attach its session again.
The server must support this. If it does not, attach stops with `server_outdated`
and sends nothing from the session.

## 0.85.2 — Check waiting jobs and free resources

Use [client.queues.stats](providers.md#check-waiting-jobs-and-free-resources)
for a queue-wide waiting count. Compare it with each active worker's reported
free CPU, RAM and GPU capacity before requesting a GPU.

## 0.85.1 — Inspect live queues across connections

Use [client.queues](providers.md#inspect-live-queues) to discover connections,
compare queues, inspect worker capacity and list your jobs. A failed connection
leaves results from the others visible. Personal listings require server-confirmed
filtering. Pass `scope="team"` to request all accessible jobs.

## 0.84.2 — A detached session shows as stopped

After `detach` or `disallow` the canvas went on to show the run as running. Now
the [background reporter](workflow.md#attach-in-the-background-provisional)
stops first, as before, and then the command tells the server that the run is
no longer shown. This sends only the status and a fixed note. Without a network
or the login that started the run, the canvas does not change: `ended` in the
answer is then `false`, and you can run `detach` again later.

## 0.84.1 — Show progress and stops on the embr canvas

The [embr observer](workflow.md#show-a-running-embr-kernel-provisional)
marks the current step as in progress. Failed steps, rollbacks and stops
no longer show a green tick. The Kernel card appears only to report missing
events, a connection gap or an unattributed fault, or at the end of a
run that had no agents. Job and run outcomes are unchanged.

## 0.84.0 — Show a running embr kernel on the live canvas

The provisional [Python observer](workflow.md#show-a-running-embr-kernel-provisional)
shows agents, their work and links on the canvas. It uses the same permission
as `attach`. It shares no payloads. A background worker merges frequent events
and sends the current state when a connection returns.

`attach` and `recover follow` show the report that a background subagent hands
back in newer versions of Claude Code, and the main session no longer waits for
agents that have ended. The namespace you share to stays readable when it
contains your login name.

## 0.83.0 — Attached sessions are marked as view-only

`attach` and `recover follow` now tell the server that the canvas only shows
the session. The canvas then has no Pause, Stop or message field for it, because
nothing on the canvas reaches the agent. Older servers ignore this.

Both reporters hide Microsoft Teams webhook URLs. `attach` starts a new run when
a recording was deleted and made again, gives `null` as the time of the last
event before the first one, and leaves out the text of tool calls that it does
not show.

A foreground subagent now shows Done when its result comes back ([#280](https://github.com/fortyfive-labs/dreamlake/pull/280)).

## 0.82.1 — Name the Project of a running session

The [background reporter](workflow.md#attach-in-the-background-provisional)
accepts `--under project:<namespace>/<project>`. It checks that you can open the
Project, then returns a line with the path and the link for the agent to show.
Without permission to share, the line has only the path and nothing about the
session is sent. Sources and Dash paths are not supported yet.

## 0.82.0 — Show a running session in the background

The [background reporter](workflow.md#attach-in-the-background-provisional)
shows a running Claude Code or Codex session on the live canvas and goes on
after the command ends. It sends nothing before you allow the namespace, and
`disallow` stops it again. It is provisional: names and options can change.

It runs on Linux. It is written for macOS too, but not tested there. Windows
and proxies are not supported.

It and `recover follow` now hide more kinds of keys, also in titles. If you
showed a session with an earlier version, check it: text that was already sent
does not change.

## 0.81.0 — Run a function and record it

[`agent.record(function)`](workflow.md#run-a-function-and-record-it) gives you
the same function. Each call runs it and shows its arguments, its result or its
error. It also works with `async` functions, Lakeshore functions and `.remote`.

A function from a pulled bundle shows its bundle, version and method. You no
longer type them, with `agent.record` or with `agent.udf(function)`. If you
changed the pulled Python files, the call is recorded without the bundle.

Returned pictures are stored only when you pass `picture=True`. This version
adds `blake3` as a dependency.

## 0.80.0 — Ask a person to review an output

Use [`agent.review`](workflow.md#ask-a-person-to-review-an-output) to show an
image or output and wait for a decision. Pass `wait=False` to continue and
read the answer later. A timeout leaves the request open.

A rejection includes a comment. Submit the revision as a new output so both
versions remain visible. Pass an approved output to the next agent as input.
Only a person with write access on the canvas can answer.

## 0.79.0 — Who can open a bundle or its entries

- `client.bundles.visibility`, `set_visibility` and `set_entry_visibility` read and set
  [who can open a bundle or single entries of it](bundle-visibility.md). `entry_files` names
  the files that would open.

## 0.78.0 — Readers of a page's private bundles

A page can list entries of private bundles. Sharing the page does not
share those bundles. You can now
[choose who may read them](api/artifacts.md#let-readers-use-private-bundles):

- `client.artifacts.grant_bundle_access` lets one person or team read
  them through that page only. Name bundles and entries to open fewer files.
- `client.artifacts.bundle_access` lists the bundles and who can read them.
- `client.artifacts.revoke_bundle_access` ends one grant. Links already
  given out work for up to 15 minutes.

## 0.77.0 — Bundle methods and result pictures

[Record a function call](workflow.md#record-a-function-result) with
`agent.udf`. You can now include a bundle, its exact version and the
method name. Each call gets its own node. With or without a bundle,
`finish(result=picture)` adds one picture alongside the returned data.
Review the pixels before sharing. Older servers that reject the new
fields still receive the call without those details.

When you [follow Claude Code or Codex](workflow.md#record-claude-code-or-codex),
the recorder checks bundle pins before starting. If an approved picture
temporarily fails to upload, the recorder retries in the background and
attaches it when the upload succeeds. Oversized or unsupported pictures
are skipped with a warning. The recorder waits up to 30 seconds in total
for pending uploads at shutdown.

Recording a picture larger than 1280 pixels no longer shrinks the
picture in your program.

Large bursts of calls now send each program before the tool that names it.
A rejected event no longer hides later calls in the session.

## 0.76.3 — Requests and stages

When you [record a session](workflow.md#record-claude-code-or-codex)
with stages, each request keeps its link to the stage active at arrival.
The stage stays active across turns, interruptions and restarts.
Helpers that report the same picture now share one output.

The answer summary skips Markdown tables. The full answer keeps them.
The recorder hides an Expect password when a trailing comment labels it.

## 0.76.2 — Pictures in Codex sessions

[Follow a Codex session](workflow.md#record-claude-code-or-codex) with
`--calls --pictures pictures.txt` to see the same approved pictures as
`show`. Repeated views share one picture. Pictures named only in a report
also appear. You can approve a picture after the tool has run.

Command titles keep spaces in
file names. The recorder also keeps simple `rg -g` globs after search terms
such as `password`.

## 0.76.1 — The last answer of a session

[Record Claude Code or Codex](workflow.md#record-claude-code-or-codex)
with `--calls` to show the main agent’s last answer. A Codex wrapper
preview can no longer leave a failed call when the command differs or
never runs. UDF results show two levels of names.

Use `follow --idle-exit 3600 --complete` to end a session after an hour
without new lines. The recorder also hides more password replies in
`expect` scripts and keeps more ordinary code and command options readable.

## 0.76.0 — Tool calls, programs and a conclusion

Report tool calls and UDFs with `agent.call` and `agent.udf`. Give a request
a question. Add a short description to an agent, stage or UDF. Mark a final
output and give it up to three summary lines.

[Record Claude Code or Codex](workflow.md#record-claude-code-or-codex)
with `--calls` to include redacted tool inputs and outputs. Calls are off by default.
The recorder also hides more credentials in titles, requests and messages.
Earlier recordings are unchanged.

## 0.75.0 — Stages of one session

Use `run.agent(..., stage_of="Release manager")` for each objective of an agent that keeps context across streams.

## 0.74.0 — Live workflows

Use `dreamlake.workflow` to stream agents and results to a live canvas, answer requests or replay a recording. The CLI can also preview local sessions with the redacting swarm readers.

## 0.73.1 — Neutral examples

- Neutral example names in an error message and the guides.

## 0.73.0 — A saved login stays with its server

- The login that `dl login` or `python -m dreamlake login` saves is sent only to the server it
  was saved for. With `DREAMLAKE_REMOTE`, `DreamLakeClient(dl_url=...)` or `RemoteClient(...)`
  naming another server, Python raises `dreamlake.auth.OtherServerLogin` before it sends
  anything, and says how to log in there. `dl` does the same from 0.215.0.
- `DREAMLAKE_API_KEY` and an explicit token work for any server, as before.
- **Change needed:** code that names another server and relied on the saved login must now give
  a token of that server. See [Another server](authentication.md#another-server).

## 0.72.0 — Access rules

- `client.access_rules` lists, sets and removes the rules that limit who may add hosts,
  launch machines, or change and run CI/CD. Teams, people, providers and repositories are given
  by name. Without a rule every member may. See [Access rules](authentication.md#access-rules).
- When a rule stops a host, provider or CI/CD call, the error has the server's sentence, which
  says who may.
- The documentation no longer asks for an owner where every member may: running a workflow,
  and seeing and accepting shared projects.

The server must have the access rule routes first.

## `dreamlake-dash` 0.1.4 — Parallel jobs that write to one project

- When several jobs write to the same Dash project at once, the server can refuse a write with
  409 `OPERATION_CONFLICT`. It saved nothing. The recorder now sends the write again, for up to
  a minute, instead of losing the run, metric or log. No code changes are needed.

## 0.71.1 — Slashes in upload paths

- `dl.upload` accepts a `prefix` or `path` that ends with a slash, such as `path="camera/"`.
  The server refused these uploads after the bytes were sent.
- `TextTrack` accepts a `prefix` that starts or ends with a slash.

## 0.71.0 — API tokens, trusted GitHub repositories, CI/CD

- `client.tokens` creates, lists and revokes API tokens: named keys that expire and can be
  limited to some bundles and Dash projects. See [API tokens](authentication.md#api-tokens).
- `client.cicd.trusts(namespace)` lets the jobs of a GitHub repository log in without a stored
  key. See [Log in from a GitHub job](cicd.md#log-in-from-a-github-job).
- **Breaking:** CI/CT is now CI/CD. `client.cict` is `client.cicd`, `dreamlake.cict` is
  `dreamlake.cicd`, `dreamlake.api.cict` is `dreamlake.api.cicd`, and the classes and errors
  `Cict...` are `Cicd...`. The old names are gone.
- New suites and runs have `schemaVersion: dreamlake.cicd/v1`. Call the file `cicd.json`, with
  `format: cicd` in `.dreamrc`. `Suite.read` still opens suites that were saved before.
- An API token works everywhere as `DREAMLAKE_API_KEY`. Python never reads an account name
  from it and asks the server instead. Vault one-time codes still need your own login, and say so.

`dreamlake-dash` 0.1.3:

- An experiment can record with a token that only covers its Dash project.
- `NativeConnection.default_namespace()` asks the server when `DREAMLAKE_API_KEY` is set. It
  could return the namespace of another, saved login.

Publish `dreamlake-dash` 0.1.3 before `dreamlake` 0.71.0. The server must have the new routes first.

## 0.70.11 — One login for `dl` and Python

`pip install dreamlake` does not install the command line, and installs no
command. The command line is `dl`:
`curl -fsSL https://dl.dreamlake.ai/install.sh | bash`.

With only the Python package, use `python -m dreamlake login`, `logout` and
`profile`. They run `dl` if it is installed. If not, they log in from Python and
write the files `dl` reads. Any other `python -m dreamlake` command says how to
install `dl` and exits with an error. See [Log in](authentication.md#log-in).

Fixed: Python and `dl` could use different accounts or servers.

- A Python login now has the same place as a `dl login`. It could go to the
  system keyring, and with an active `dl` login it had no effect.
- After `dl logout`, Python no longer uses an old login from the keyring.
- A running Python process follows a switch of server as well as of token.
- `python -m dreamlake.cli` uses the server of the active login, not always
  production, and `profile` shows the account the SDK uses.
- `dreamlake` uses `DREAMLAKE_CONFIG_DIR`, as `dreamlake-dash` already did.
- `Auth.switch` and `Auth.login` keep the default compute connection and the
  managed namespace setting that `dl` saves with a login.
- `Auth.logout` only changes the active login if it is the one removed. With no
  saved profile it clears the active login, and no longer raises an error.
- New profile names follow the rule of `dl`: letters, digits, dots, underscores
  and hyphens.

All "log in" messages now name commands that exist. Publish `dreamlake-dash`
0.1.2 before `dreamlake` 0.70.11.

## 0.70.10 — `dreamlake.dash` import

`from dreamlake.dash import Experiment` works after `pip install dreamlake-dash`,
with or without the `dreamlake` package. The files come from `dreamlake-dash`
0.1.1, which this release requires. `dreamlake.dash` and `dreamlake_dash` are
the same package, so classes, exceptions and submodules are not duplicated.
Existing imports do not change.

`dreamlake` now also finds its subpackages when they are installed in another
directory, such as an editable checkout.

`dreamlake-dash` 0.1.1 also adds `name` to `Experiment` as an alternative to
`prefix`.

## 0.70.9 — Sandbox directory pages

Published on PyPI. This release adds synchronous `Sandboxes.list_resources`
and asynchronous `AsyncSandboxes.list_resources`, bringing the sandbox API to
nineteen wire operations. Each call observes one page of at most 200 directory
entries with nullable metadata and an explicit continuation cursor. Callers
retain the complete sandbox/generation/path/root tuple for the next page.

Required-null and closed input validation precede transport. The encoded list
request is limited to 8,192 bytes; existing resource reads remain 4,096 bytes.
The three fixed cursor-invalid, directory-changed and directory-too-large errors
are preserved. No automatic pagination, retry, cursor reset, process launch or
permission grant is added. A cursor is not a content snapshot; read bytes only
through a fresh file reference.

The public wheel and source distribution match the artifacts from publisher
[51834268992](https://github.com/fortyfive-labs/dreamlake/actions/runs/51834268992),
built from source `4608dfa7d50ad7c70a340e70da65be820558779f`. A fresh isolated
public installation passed 457 LIST checks: 208 portable cases in each of the
sync and async families, plus 41 native/export checks. Each family made 61 POSTs
and refused 147 inputs locally; all 177 installed runtime files match the
reviewed source. These generated-server checks do not establish selected-host
or provider compatibility. Existing object-only response decoding, sync HTTPX
phase timeouts, async cancellation and no hard-wall or remote-termination
guarantee remain unchanged. See [directory pages](sandboxes.md#directory-pages).

## 0.70.8 — Bounded process run helper

Synchronous `Processes.run` and asynchronous `AsyncProcesses.run` combine one
process start with sequential log observations over the existing routes. Callers
supply a stable request identity and explicit total-time, page and output limits.
The helper preserves process identity, opaque cursors and separate binary output
streams. Whole pages are retained only when they fit the output limit.

It never retries a start, closes stdin, cancels a process or creates a sandbox
implicitly. Terminal nonzero exits are results; transport and protocol failures
expose safe partial progress through `SandboxRunError`. A deadline or truncated
output does not imply remote completion. Sync HTTPX phase-timeout and async
cancellation/cleanup limits remain explicit; page limits count SDK dispatches,
not transport-level reconnections.

Published 0.70.8 passed public wheel/sdist identity and fresh isolated installed
generated-HTTP qualification. That retained evidence does not qualify directory
listing or a live host/provider. See the
[bounded run guide](sandboxes.md#bounded-run-helper).

## 0.70.7 — Process pipe input and EOF

Synchronous and asynchronous process clients add `write_stdin` and `close_stdin`
for existing ordinary processes, bringing the sandbox API to eighteen wire
operations. Each call sends at most one POST with the caller's retained process,
generation and operation identity. Writes accept canonical padded standard
base64 encoding of 1–16384 bytes; empty input is not EOF.

An accepted write acknowledges queued bytes, not consumption by the process.
Await its acknowledgement before closing when ordering matters: EOF drains
preceding queued bytes. Unknown mutation outcomes do not authorize a new
operation ID. The client never retries, restarts or cancels the process
implicitly; an explicit identical replay requires the original daemon's
retained state.

The frozen 84-case corpus covers 80 synchronous and 84 asynchronous cases;
four in-flight abort cases have no synchronous equivalent. Existing sync HTTPX
phase timeouts and async request deadlines remain unchanged, with no hard
wall-clock cleanup or remote-termination guarantee. Local source validation is
separate from public package installation and live backend/host acceptance.
See [pipe input and EOF](sandboxes.md#pipe-input-and-eof).

## 0.70.6 — Sandbox file references and byte ranges

Synchronous and asynchronous sandbox clients add `read_resource` for a file or
directory reference and a bounded base64 byte range. Both modes use one existing
POST operation. Closed input validation preserves the complete reference tuple,
checks the selected sandbox and range, and copies the request before transport.

A changed file returns `sandbox_resource_changed`; the client never refreshes
the reference or retries the read automatically. References grant no access and
are not immutable snapshots. Cancellation ends the local wait, without proving
remote completion. Existing response decoding and legacy 403 errors are unchanged.

The shared 155-case contract runs through both clients, with additional native
transport and cancellation checks. This release does not claim a live Python
host run. See [file references and byte ranges](sandboxes.md#file-references-and-byte-ranges).

## 0.70.5 — Bounded sandbox log iterators

Synchronous and asynchronous process clients add `stream_logs` over the existing
logs GET operation. Each iterator yields one validated page per advance with a
caller-selected total observation budget and page limit. It preserves opaque
cursors, binary chunk boundaries and PTY output, and exposes explicit local end
reasons without sending process control or retrying failed reads.

Async cancellation joins owned response and client cleanup; earlier request
failures remain errors when cleanup crosses the observation deadline. Sync time
is an admission/post-read budget, and either mode may wait for transport cleanup
beyond that budget. No hard wall-time or remote-process completion is promised.

The 34-case portable corpus is exercised in both modes. The existing 403
`sandbox_access_denied` → `request_failed` error dialect remains documented.
This release preserves the 15 existing pipe/PTY operations and does not claim
live-host qualification. See [Sandboxes](sandboxes.md#bounded-log-iterators).

## 0.70.4 — Sandbox terminal byte input and resize

Both synchronous and asynchronous sandbox clients now accept an optional
`terminal` size on process start, plus `write_terminal` and `resize_terminal`.
The initial size is immutable; output uses the merged `pty` stream. Byte input
is canonical base64 encoding of 1–16384 bytes, with caller-retained generation
and operation IDs. Pipe requests are unchanged.

The clients send each mutation once and preserve fixed terminal error codes.
An uncertain response is not permission to resend under a new ID. Generated
replay covers the 111-case shared corpus with documented validation dialects;
this release does not claim a live Python SDK host run. See [Sandboxes](sandboxes.md).

## 0.70.3 — Synchronous and asynchronous sandbox pipe APIs

Use `client.sandboxes(namespace)` or `client.async_sandboxes(namespace)` for
13 ID-based sandbox and process operations. They preserve the existing HTTP
request and response shapes and support explicit caller-owned transports.
See [Sandbox pipe APIs](sandboxes.md) for examples and recovery rules.

Synchronous calls use HTTP phase timeouts and do not abort in-flight requests.
Asynchronous calls support a total deadline and task cancellation, join the
request, and close its response stream without closing a borrowed transport.
Transport failures remain uncertain: the SDK never retries a mutation
implicitly. Error bodies are bounded and exceptions omit server payloads and
credentials. Successful responses are not fully schema-validated.

This release adds pipe operations only; PTY input and resize are not included.
The portable corpus covers 97 of 99 cases synchronously (two abort cases are
excluded) and all 99 asynchronously, matching the TypeScript request contract.

## 0.70.2 — Bundle layers in composed scenes

`dreamlake.envlayer` accepts an exact Bundle entry, `bundle:ns/name@N#entry`,
as a layer pin and records it in the composed output. `dl scene compose` can
now use Bundle entries as layers. Plain `ns/name@N` scene pins are unchanged.
A `bundle:` pin without an entry is rejected.

## 0.69.0 — Artifact search

New `Artifacts.search(namespace, query, ...)` returns one page of artifact
metadata from `GET /artifacts/search`: a case-insensitive match in the title,
artifactId or a tag. `scope="me"` covers your own artifacts plus those shared
with you, and `deleted=True` reads the Trash (namespace members only). Pass
`nextCursor` back as `cursor` for the next page; `count="none"` skips the total.
It needs a server that serves `/artifacts/search`. Existing artifact methods
are unchanged.

## 0.68.0 — Unified Memo search (breaking)

`search_memos` and `grep_memos` call the unified `GET /memos/search`
(`namespace=` rows with `include=snippets`; `resultType=hit&namespace=` hits).
The removed search routes are not used and there is no fallback, so this
release requires a server that serves `/memos/search`. `list_memos` stays on
the catalog listing. Function signatures and results are unchanged.

## 0.67.1

Updated SDK examples and API documentation. The Python compatibility CLI now points users of removed command groups to the standalone CLI help.

## 0.67.0

Mount and list Project Sources through `client.projects`. A folder or Bindr
mount can open at a Source-relative directory. See [Mount and list Sources](api/projects.md#mount-and-list-sources).


## 0.65.0 — Bundle project workflow

Use `dreamlake.bundles` to add multiple entries to a project, restore locked
dependencies, select a task backend, install a bundled project, and update to an
exact, latest, or stable release. The project commands use DreamLake CLI 0.157.0
or later.

## 0.64.0 — Asset search in one bundle

`client.bundles.search` and `iter_search` read one bundle's published search
index and return typed hits: a reference pinned to the indexed version
(`indexed_ref`), content identity (`effective_hash`), physical evidence
(`PhysicalEvidence`) and the facts the index did not establish. An optional
`version` requires the index of exactly that bundle version. `to_agent_dict()`
keeps native and generated text apart and leaves out signed URLs. Includes a
robot-task inventory example that pairs typed search with verified
`dl bundle pull` materialization. Read-only; needs a server with bundle search.
See [Asset search in one bundle](asset-search.md).

## 0.63.0 — Standalone dreamlake-dash recording

Move the migrated ml-dash experiment recording implementation into separately
released `dreamlake-dash` 0.1.0. Existing `dreamlake` imports alias its canonical
modules, preserving exception/enum identities and private import compatibility.
The standalone package includes local/native recording, scoped job credentials,
metrics, tracks, files, buffering, lifecycle and the historical managed writer.
It needs no umbrella SDK; media helpers remain optional. No automatic capture,
indexing, provisioning or backend migration is introduced.

## 0.62.0 — Local CI/CT test suites and decision graphs

`dreamlake.cict.Suite` defines stable test and decision nodes with explicit
alternative edges. `Run` records statuses, finite metrics, JSON attributes and
ordered runtime events. Export static definitions, runtime snapshots and NDJSON
without capturing console output or uploading. Includes a CPU-only example and
`.dreamrc` heatmap configuration. See [CI/CT harness](cicd.md).

Platform workflow examples use the canonical `blacksmith-4vcpu-gpu-<type>-ubuntu-2404`
labels; existing platform labels remain server compatibility aliases.

## 0.61.0 — Share a Project with another namespace

`client.projects` gains `share_with_namespace`, `namespace_shares`,
`revoke_namespace_share`, `shared_projects`, `accept_shared_project`,
`decline_shared_project` and `leave_shared_project`. A Project ADMIN invites
another namespace at READ (default) or WRITE; an OWNER there accepts the
reviewed revision. Downgrades apply immediately; upgrades wait for acceptance. Needs a server with cross-namespace Project sharing. See
[Share a Project with another namespace](api/projects.md#share-a-project-with-another-namespace).

## 0.59.0

- Add saved web and DreamLake URLs through `DreamLakeClient.links` and `dreamlake.links`, with bounded lists, stable creation IDs and version-guarded edits/removal.


## 0.58.2 — Unlisted Projects

Create and manage unlisted Project access policies for link-only sharing on a
compatible server. Restricted Projects continue to require private visibility.


## Unreleased — Run a CI/CT workflow from DreamLake

`client.cict.dispatch(ns, repository=..., workflow=..., ref=..., inputs=...)`
runs a workflow through the namespace's GitHub App installation;
`dispatches(ns)` lists what was run and `dispatch_branches(...)` a repository's
branches. Needs a server with manual dispatch.

## 0.58.1 — 3D Preview references

- `dreamlake.api.viewer`: `parse_viewer_ref`, `format_viewer_ref`,
  `viewer_directive`, `viewer_href` and `viewer_layout_request` for
  `:viewer[...]` references (bundle entry, library asset, scene version).
  See [3D Preview references](viewer.md).

## 0.58.0 — Repository namespace defaults

Python and the DreamLake CLI share a top-level `namespace` in the nearest
repository `.dreamrc`. Namespace APIs accept `scope="auto"`, `"local"`, or
`"global"` and an optional `cwd`. Status reports the effective source separately
from the saved profile default. Local setters verify membership and update the
YAML file while preserving unrelated values, comments, and inert custom tags.
Credentials remain global. See [Authentication](authentication.md).

## 0.57.1 — Quiet credential removal

Logging out no longer prints a misleading plaintext-storage warning. The legacy
plaintext backend still warns when it actually stores credentials; opening,
reading, and deleting credentials stay quiet. Status explicitly distinguishes
local credentials from server verification and identifies effective overrides.
Implicit token resolution uses the active projection, never an inactive cached
profile token. Removing an active profile restores the next saved profile;
removing the last clears the connection and preserves unrelated settings.

## 0.57.0 — Authentication profiles and namespace defaults

`dreamlake.auth.Auth` manages shared CLI/SDK login, status, profiles, switching,
refresh, token access, logout, and membership-verified namespace defaults.
Implicit SDK paths use the selected default when its server and token binding
match; explicit namespaces and personal account identity remain separate.
See [Authentication](authentication.md).

## Unreleased — CI/CT without baseline comparisons

`client.cict.runs.comparison` was removed: CI/CT no longer compares a run with
a default-branch baseline (the server answers `410 comparison_removed`).
`runs.result(ns, run_id, file=...)` reads any JSON file the run declared as
evidence; `file` still defaults to `result.json`.

## 0.56.2 — Memo local binding cleanup

- Complete internal Memo naming in nested Python scopes and Project transfer validation.
- Preserve legacy aliases, keyword arguments, receipt fields and transport keys.

## 0.56.1 — Memo naming and named tmux terminals

Memo implementation locals and public docstrings use canonical Memo terminology.
Existing Note imports, methods, keyword arguments, payload keys and wire routes
remain compatible.

### Named tmux terminals

`client.tmux.create`, `operation`, `resolve`, `list` and `attach_ticket` expose
the same named-terminal contract as `dl tmux new NAME --host HOST` and the
command palette. New sessions use caller-persisted request UUIDs; existing names
conflict, and attachment never creates a missing session. References bind the
exact enrollment, server and session name. Requires the compatible backend,
terminal gateway and enrolled Nymph. See [Named tmux sessions](tmux.md).

## 0.56.0 — Team host grants and Hosts in Projects

`client.hosts.grant_access(ns, host_id, enrollment_id=..., team=...)` shares one
enrollment with a team's current and future direct members; pass exactly one of
`grantee` or `team` (existing `grantee=` calls are unchanged).
`access_grants` returns `grants`, `teamGrants` and the organization's `teams`,
and raises `HostError` with code `host_team_grants_unsupported` on a server
without team grants instead of reporting none. `revoke_access` reports
`stillAuthorizedConnections`, sessions kept open by another current grant.
`client.projects.attach(ns, project, "host", host_id)` files a Host in a
Project as placement only; it grants no connection access. Requires a server
with team Host grants and Host placement. See [Host enrollment](hosts.md) and
[Hosts in Projects](api/projects.md#hosts-in-projects).

## 0.55.0 — Whole-agent releases

`client.runnables.definition_versions`, `definition_version`,
`publish_definition` and `activate_definition` manage immutable snapshots of
the complete agent definition, including its README template and prompt.
Publication and activation require the reviewed `updatedAt`; activation keeps
the working draft. Frozen source reads check current memo permissions, and
write requests are never automatically retried. Requires the definition-version
backend. See [Whole-agent releases](api/runnables.md#whole-agent-releases).

## 0.54.0 — Host connection grants

`client.hosts.access_grants(ns, host_id)`, `grant_access(ns, host_id,
enrollment_id=..., grantee=...)` and `revoke_access(ns, host_id, grant_id)` let
a Host owner share one enrollment's Unix account with one organization member,
list grants and revoke them. Revocation reports confirmed closes separately from
connections still pending close (`unconfirmedConnections`, `unconfirmedUntil`);
revoked grants with pending connections stay listed. `HostError.code` exposes the
server's error code. Requires a server with Host access grants. See
[Host enrollment](hosts.md).

## 0.53.0 — CI/CT onboarding status and usage detail

`client.cict.onboarding(ns)` reports where a namespace stands on CI/CT
(GitHub, DreamLake GPU, the own-machine steps) and the next step with UI, CLI
and API hints, so an agent can set a namespace up step by step.
`client.cict.usage` adds `sender` and `limit` and returns GPU time by the
GitHub user who triggered each job and the jobs themselves.
`client.cict.platform.status` includes the evidence `authorizer`.
`client.cict.admin.providers()` lists the platform's Slurm providers with what
one job gets on each; `overview(month=...)` returns the platform total, and
`put_machine` no longer takes `spec` (it is read from the launch layer). See
[CI/CT with GitHub Actions](cicd.md).

## 0.52.3 — Source, Folder and Bindr visibility

`client.sources.set_visibility`, `client.folders.set_visibility` and
`client.bindrs.set_visibility` support Private, Unlisted and Public with
observed-version guards. Unlisted resources remain readable by direct link
and are excluded from public discovery. Folder and Bindr visibility can also
inherit from their containing context. Independent resource permissions and
private parent Projects remain protected. See [Client APIs](api-client.md).

## 0.52.2 — Project names and URL slugs

`client.projects.update` changes names or URL slug policy using the observed
stable Project ID and slug revision. Unsupported servers and stale edits fail
without mutation retries. Auto mode follows name changes; custom slugs stay
stable. Requires the compatible Project slug backend. Memo ID directives from
0.52.1 remain available. See [Project names and URL slugs](projects.md).

## 0.52.1 — Memo references use immutable IDs

Created Memo handles, low-level Memo objects and catalog rows expose `.directive`
for canonical `:memo[full-id]` insertion. Names and slugs remain labels. Creation
with an unconfirmed ID stops before any body write; inspect Memos before retrying.
Saved legacy references remain readable.

## 0.51.0 — Experiment evaluation and analysis

`Attempt.evaluation()` records one attempt's named checks on an exact checkpoint (streamed SHA-256; evidence files under
`/eval/<id>/`) through the server's evaluation route, without changing the training status; refused summaries and
upload failures are recorded as evaluation errors. `ExperimentFolder(folder_id=)` and `Attempt.existing()` let a worker
with a run-bound write session record its evaluation. `ExperimentFolder.inputs()` and `publish_analysis()` publish
immutable analysis generations (report pointer last, by the folder's id) and report the server's state. The workflow
template adds a plain `play.py` evaluate step after successful training and a standalone `analysis.py` (exit 0 / 1 / 2).
Needs a server that answers the evaluation fields (DreamLake API from 2026-11-13).

## 0.50.1 — Experiment workflow

`dreamlake.experiments.workflow`: `ExperimentFolder` publishes an experiment folder (manifest, `README.md`, plan
grid), opens fresh / resume / reconnect attempts as native runs, uploads metrics idempotently (`sync_metric`),
stores provenance and receipts, and reads the server's contract and composed series. `grid_rows` and
`write_grid` turn a params-proto v3 `Sweep` into a committed plan. Needs a server with the `experiments`
capability. `python -m dreamlake.experiments.workflow init|status|export` scaffolds the packaged template and reads
the contract. See [Experiment workflow](experiment-workflow.md).

## 0.50.0 — CI/CT with GitHub Actions

`client.cict` covers CI/CT channel A:
- `github.connect` and `github.installations` connect GitHub App installations;
- `pools.list`, `create`, `update`, `delete` and `targets` manage runner pools and list the providers they can use;
- `runs.list`, `get`, `result` and `comparison` read runs, their `result.json` and the case-by-case comparison with the default-branch baseline;
- `platform.status`, `start` and `set_source` use DreamLake GPU, and `usage` reports its GPU time.

`client.cict.admin` administers DreamLake GPU (admins of the platform namespace). See [CI/CT with GitHub Actions](cicd.md).

## 0.46.1 — Restricted Project access

`client.projects.access` and `client.projects.set_access` inspect and change
Workspace/Restricted baseline policy. `create(..., access_mode="restricted")`
requires advertised atomic-create support before creating a private Project.
Unsupported contracts fail closed; uncertain mutation outcomes are not retried.
Restricted mode removes organization-member READ, while explicit user/team
grants and namespace-owner ADMIN recovery remain. Independent resource shares
remain separate. Requires the compatible Project access backend.

## 0.46.0 — Native experiment recording

Adds complete native recording through `Experiment` and
`client.experiments.project(...).run(...)`, including Tracks, Bindrs, folders,
project files, writer management and job submission. The general Episode API
and historical managed writer remain available. See [Native Experiments](native-experiments.md).

## 0.45.1 — Native experiment upload filenames

Native experiment file uploads preserve Unicode, quotes and literal percent
sequences in filenames using extended multipart filenames. File bytes and
integrity checks are unchanged.

## 0.45.0 — Saved session registry reads

`client.sessions` reads saved Codex/Claude/DreamLake agent session metadata,
searches titles or the existing broad scope, and preserves pagination, durable
attention, observation timestamps and exact host/enrollment bindings. Explicit
namespace and registry IDs select reads; no method starts or attaches a process.
See [Saved sessions](sessions.md) for supported routes and boundaries.

## 0.44.0 — Memo cover images

`MemoRef.cover_file_id` and `memo.set_cover(file_id=...)` expose cover metadata.
Set an existing image attachment ID or clear with `None`, preserving body and
live collaboration. Permission preflight and exact acknowledgement checks prevent
unsupported or unconfirmed writes from being reported as success.

## 0.43.1 — Artifact policy request typing

Types mixed visibility/boolean metadata payloads explicitly and separates GET
from POST request arguments. Latest-only sharing behavior is unchanged.

## 0.43.0 — Source-bound Memo selection snapshots

`memo.presence(selections=True)` optionally reads human selections resolved
against the observed source hash. The roster reports inactive and unsupported
states separately from an observed empty room; service failures still raise.
The default read remains roster-only and never joins. See [Memos](memos.md).

## 0.42.1 — Latest-only artifact sharing

`client.artifacts.set_share_latest_only(namespace, artifact, enabled)` controls
recipient version history without uploading or changing the share token. Python
artifact pushes accept `--latest-only` and `--no-latest-only`; omission preserves
the saved policy. See [Artifact sharing](api/artifacts.md).

## 0.42.0 — Editable public article URLs

`memo.permalink()` gets or allocates a public URL; `memo.permalink(slug="new-title")`
edits it while retaining previous slugs. Both Memo handles and compatibility
Note handles return the canonical URL and alias history. Namespace collisions
raise `MemoPermalinkConflict` without automatic retries. See [Memos](memos.md).

## 0.41.5 — Consistent Python sessions and Bindr contracts

Remote Episodes and both HTTP clients share explicit-token, environment-token,
and saved-login precedence. Every DreamLake API request honors its configured
transport; injected transports remain caller-owned across repeated operations.

Bindr helpers now resolve names to stable IDs, file nodes through singular
`nodeId` requests, read every member page, and recognize canonical members in
downloads. Multi-node failures expose confirmed progress instead of silently
reporting success. Retired Bindr-as-member inputs fail before any request. Memo
facades, Note compatibility aliases, and existing wire contracts remain intact.
See [Python client sessions and transport](api-client.md).

## 0.41.2 — Room-bound Memo baseline compatibility

The Memo facade and command reconciliation accept complete `memo-rtc:v1:` baseline references alongside existing `rtc:` revisions. This prepares clients for the coordinated RTC room migration; it does not activate that migration. Preserve the complete original read result when editing or reconciling an uncertain command.

## 0.41.1

Visibility updates resolve renamed artifact URLs to their stored IDs before
writing, so changing visibility never creates a catalog entry for the new slug.

## 0.41.0 — Canonical Memo Python API

Use `dl.memos`, `client.memos`, `Memo`, and the `dreamlake.api.memos` module.
The implementation now lives in Memo modules; old Note classes, functions, and
module paths remain aliases during the phased rollout. Existing transport and
saved content stay compatible. See [Memos](memos.md).

## 0.40.2

Artifact visibility now supports Unlisted through `DreamLakeClient.artifacts`
and the importable Python artifact push command. Unlisted links allow anonymous
reads while staying out of public profiles and feeds.

## 0.40.1 — Memo terminology

Documentation and SDK diagnostics now call collaborative documents Memos: a shared space for people and their agents. Existing `notes` methods, identifiers, and API contracts remain compatible.

## 0.40.0 — First-class runnable agents

`DreamLakeClient().runnables` adds typed list, get, create, update, delete,
archive, and restore APIs. Define an agent with an inline builtin spec or a
main instruction note plus optional skill notes and folders, and file it in a
project during creation. Project attachment helpers also accept runnable IDs.

Updates and archive/restore support `expectedUpdatedAt` for stale-write
protection. Ordinary updates preserve archival state; listing includes archived
agents only with `include_archived=True`. See [Runnable agents](api/runnables.md)
for executable definition and lifecycle examples.

**Published to PyPI.** [Release PR #133](https://github.com/fortyfive-labs/dreamlake/pull/133)
merged at `562156a5ea17caa08d1ee4c0671be68320be621e`; the
[publish workflow](https://github.com/fortyfive-labs/dreamlake/actions/runs/41751824670)
built and published that exact source. Public downloads match the workflow artifacts:

| Distribution | SHA256 |
| --- | --- |
| Wheel | `064cc34edced26192e7137a7a67dae2b70f9a25c8bce18bc7f4f998b61681f2c` |
| Source distribution | `b611d556e65b9a2d96e759ad6fdf67e95bd45e1fb7aa65b1cef506049761a208` |

The exact merged commit passed CI tests, package and documentation builds.
A fresh, no-cache PyPI installation outside the checkout passed live inline and
main-note/skill agent creation, project filing, list/get, conditional update and
stale-write rejection, archive-preserving edits, archive filtering, restore,
project detach/reattach, and deletion against backend `0c0091d0`. All temporary
agents and notes were deleted successfully.

[Read the Docs built the same commit](https://app.readthedocs.org/projects/dreamlake/builds/35629897/).
Its configured SDK documentation URL currently returns 404, so use the
[source examples](https://github.com/fortyfive-labs/dreamlake/blob/main/docs/api/runnables.md)
until the SDK documentation hostname is corrected.

## 0.38.0 — Reviewed Infrastructure registration moves

`DreamLakeClient().infra` adds `status`, `preview_move`, and `execute_move`.
Cross-project moves preserve the source path by default or use an explicit
destination path, with source placement and state identity pinned in the saved
review. Execution requires explicit confirmation and consumes that exact request
without automatic retry. Terraform state and cloud resources remain unchanged.
See [Infrastructure registration moves](infrastructure.md).

## 0.34.0 — Notes API facade: `dl.notes(note_id)`

The Python tabs of the Notes API design pages are now implemented. `dl.notes`
is callable and carries `list`/`create`; `dl.notes(note_id)` opens a handle by
stable id without a request; every operation takes keyword arguments.

- Reading: `read()`, `read(view="mapped")` with `section=`/`address=`/
  `lines=`, `outline()`, `find()`, `diff(since=revision)`. Mapped reads return
  exact source plus observed addresses with absolute code-point ranges.
- Editing: `replace`, `insert`, `remove` against an original baseline;
  `append` is verbatim (no separator LF); `write`/`patch` require `mode`,
  `patch` requires `format`. Partial reads cannot be whole-body baselines.
- Resources and collaboration: `create`, `rename`, `versions`, `files.move`,
  `presence`, `visit`.
- Outcomes: receipts carry `outcome`; errors carry `.outcome` categories.
  Opt-in `command_id` makes a lost-response append safely replayable once the
  server records command identity; `command_status(command_id=)` reconciles.

Not yet: `watch`, `move`. The existing `dl.note()`, `read_snapshot()` and the
released `note.append()` separator are unchanged. Requires the matching
Notes server for mapped reads and command identity. [Guide](notes-diffs.md);
[dev-note](dev-notes/2026-10-31-notes-api-docs-contract.md).

## 0.33.1 — Read archival metadata through the note identity endpoint

`Note.metadata()` now uses `GET /notes/:id`, the server's direct metadata
endpoint. The initial 0.33.0 helper used a nonexistent namespace-scoped GET and
returned `NoteNotFound` despite successful archive operations. Reading remains
read-only and preserves local editing baselines.

## 0.33.0 — Note and folder archival

Notes gain `archive()`, `unarchive()`, `metadata()` and nullable `NoteRef.archived_at`.
Catalog, grep and shared-note listings accept `include_archived`; archived notes
remain addressable by slug, including beyond the first catalog page. Folder
archive/restore, child/descendant listings and project/bindr resource listings are exposed
through `DreamLakeClient`. Saved edits restore the item and its live folder
paths on the server while independently archived siblings remain archived.
Archive requests preserve local editing baselines and remain distinct from
tags and deletion. See [Archive notes and folders](note-archive.md).

## 0.32.1: VideoAnnotation previews play each frame at its own time

The VideoAnnotation playback encode used x264's default B-frames. The muxer
started the timeline 2 frames late and left the correction to an edit list,
which browsers ignore during MSE playback. In the viewer every preview showed
frame *n* − 2 at *n* / fps. For example, a link to t = 3.334 (frame 100) showed
frame 98.

A camera adopted from this release on is encoded without B-frames and records
`"bframes": 0` in its profile, so frame *n* plays at exactly *n* / fps.

Cameras adopted by an earlier SDK keep their encoding and their 2-frame
offset. A clip with a different init segment would be refused by their
track, so they keep accepting new episodes. For accurate timing, publish that
footage to a new annotation or a new camera.

The generic `Track.ingest(height=N)` path and the archival remux are
unchanged.

## 0.32.0 — Uploads go straight to S3; the BSS video surface is gone

`upload()` and `TextTrack.flush()` no longer route through BSS. They ask
dreamlake-server to authorize the transfer, put the bytes into S3 against the
signatures it mints, and register one node carrying `metadata.s3Key` — where
before there were two registrations and the node pointed at `metadata.bssId`.
BSS is being retired; an SDK that still wrote to it would have stopped working
when it went away.

The hash sent for authorization is now the full sha256 and is computed by
streaming the file. Both matter: the authorize endpoint refuses anything but 64
lowercase hex, because the hash is the only client-controlled part of the
object key, and reading the file whole put a large video out of reach
entirely.

**Removed:** `Video`, `VideoArray`, `load_video`, `load`, the `bss://` URI
scheme, the `video` CLI command, and `DREAMLAKE_BSS_URL` /
`DREAMLAKE_BSS_TOKEN`. All of it was already non-functional: BSS deleted the
per-type `/videos` routes when it unified everything into `/files`, so the
metadata and chunk-playlist requests every `Video` property depends on
answered 404, and the CLI command additionally defaulted to a port BSS had
stopped using.

**Changed:** `VectorIndex.search()` took its CLIP endpoint from the BSS URL,
which only ever worked against a localhost BSS. It now accepts `clip_url=` or
reads `DREAMLAKE_CLIP_URL`, and says so when neither is set. `source=` on
`VectorIndex.add` and `TextTrack.add` is unaffected — it reads st/et/sf/ef
off whatever object it is given.

`TextTrack.flush()` also registered a node with no `kind`, which `POST /nodes`
requires, and `episodeName` where it expects `episode`. Both are fixed.

## 0.31.0 — Artifact and Env in whole-Project transfers

Whole-Project previews and saved reviews now include every supported typed
Project, Note, Artifact and Env reference with the matching backend. Partial,
duplicate and unknown manifests fail closed; older Note-only server plans and
saved reviews remain compatible. Resource counts and external-attachment
removals are explicit. Only Notes can be renamed during transfer; Artifact and
Env canonical-name collisions block the request.

Artifact/Env attachments in other Projects always detach; the retention option
applies only to Notes. All included resources become private, their physical
storage stays in place, and old namespace-based resource links are revoked by
default. Previously issued storage capabilities keep their original expiry.
Source, Workflow, Annotation and structural content remain unsupported, as do
standalone resource moves. See [Projects](api/projects.md) for server-advertised
capacity and storage-proof budgets, review, acceptance and exact-request recovery.

## 0.30.0 — Whole Project ownership transfer

`DreamLakeClient.projects.transfer_plan` reads the complete owned-Notes plan.
`projects.move` previews by default and submits one reviewed ownership request
only with explicit confirmation. Saved reviews retain their exact hash, policy
and stable idempotency key, including replay after the source Project moves.
Cross-user requests require acceptance by the destination namespace owner.

Resources become private, old access is revoked and external Note filings detach
by default. Access retention and `preserve_external_filings=True` are explicit
opt-ins. Unsupported and partial inventories fail closed; writes never
automatically retry. Requires the enabled companion backend. Standalone
cross-namespace Note and Source moves remain unsupported. See
[Projects](api/projects.md) and [Ownership](api/ownership.md).

## 0.29.0 — Project grants and attachments (release candidate)

`DreamLakeClient.projects` provides Project inspection, user/team grants,
revocation and resource attachment/detachment. Explicit Project permissions
cover current and future attached content; public Project visibility alone
does not expose private resources. Source keeps its whole-Source reference.
Requests preserve resource database IDs and surface server denials through
`ProjectAccessError`, without automatic mutation retries or copied share links.

Requires the companion Project-sharing backend release. Project ownership
transfer remains a separate capability. See [Projects](api/projects.md).

## 0.28.0 — Native full source reads and remote inspection (release candidate)

Full refresh/text caches use verified v2 source and content-hash ETags without
moving existing Doc baselines. Remote diff uses the existing v2 body endpoint
and retained acknowledged hash verification, preserving string returns. Explicit
legacy body/diff reads remain supported; section/partial mapping remains pending.
[Migration](notes-diffs.md).

## 0.27.0 — Native Notes body drafts (release candidate)

Native append also escapes literal TAB characters in inline records; 0.26.0
append could be refused by the backend for raw TAB input.

`Note.write` plans bounded disjoint original-revision edits; modern `Note.read`
retains the original snapshot for `Doc.save`. Acknowledged merged source becomes
the next draft only after retained revision/hash readback. Known receipts survive
readback failures and block blind replay. Explicit legacy/force/ETag compatibility
remains; section/partial range mapping remains pending. [Migration](notes-diffs.md).

## 0.26.0 — Original-revision Notes append (release candidate)

`Note.append()` now returns a native `PatchReceipt`, using a saved hash-verified
`NoteSnapshot` or one fresh source read and one EOF insertion PATCH. Retained
`read_snapshot(at=revision)` verifies acknowledged historical source. Explicit
`legacy=True` and compatible `force=True` retain the string-returning ETag PUT
path. Publication acceptance remains pending; see [migration](notes-diffs.md).

## 0.21.0 — Explicit Notes agent activity

Set `DREAMLAKE_AGENT_ID` to a task-specific ID and optional
`DREAMLAKE_AGENT_NAME` to a printable ASCII label to attribute direct Notes
reads and acknowledged edits. Ordinary clients remain unattributed. Headers
are restricted to Notes operations on the configured API origin. Requires the
matching server/UI for ephemeral read labels and insertion highlights.
Canonical source, revision checks, and patch receipt behavior are unchanged.


## 0.20.0 — Notes MERGE and EXACT

- Python 0.20.0 adds immutable `note.read_snapshot()` and structured
  `PatchReceipt` values matching the Notes v2 API/CLI. `note.patch` defaults to
  MERGE with an explicit original `base_revision`; `exact=True` selects EXACT
  per request. Explicit `if_match` remains an EXACT compatibility alias.
  `legacy=True` preserves the former string result and cached-ETag patch path;
  `Doc.read/save` semantics are unchanged. Requires the matching Notes v2 API.
  [Contract and migration](notes-diffs.md); [deployment and acceptance receipts](https://github.com/dreamlake-ai/dreamlake-workspace/issues/706).

## Earlier source changes and independent acceptance gates

- `note.diff(since=etag)` compares the current note with a retained content-hash reference from a read or successful edit, including across sessions. Omitting `since` uses the handle's last ETag. Requires the server revision-diff endpoint. [Guide](notes-diffs.md).

- Notes drafts support `doc.diff(since="last_edit")` and `doc.patch(diff)` for inspecting and applying local unified diffs before a conditional save. Invalid patches leave the draft unchanged; missing-final-newline diffs now round-trip correctly. [Guide](notes-diffs.md).

- KMS preview accepts optional `affected_limit`/`affected_cursor` for one bounded retained-entry metadata page, matching the CLI. Ordinary calls remain unchanged; stale policy cursors and missing/oversized pages are refused. No values or mutation are involved. [Guide](vault-kms.md).

- Keep enrolled user-systemd hosts available while idle by explicitly setting `keep_alive_s = -1`. Existing hosts require re-enrollment with this fix. Paired CLI/Python bootstrap tests parse the generated TOML and verify re-enrollment repairs the old configuration. Package publication and a fresh remote idle window longer than 300 seconds remain pending.

## 0.16.2 — 2026-09-15

**Published to PyPI.** [Release #62](https://github.com/fortyfive-labs/dreamlake/pull/62) is isolated from published v0.16.1 plus the reviewed SSH fix in #54; tag `v0.16.2` pins `b398f2c`. Unreleased Notes API changes on main are excluded and dependency metadata is unchanged.

Python enrollment starts SSH in a separate session and disables askpass. Password-only ProxyJump fails without prompting; configured key/agent access continues to work. CLI password interaction is unchanged. v0.16.1's persistent enrolled-host configuration is retained.

Validation: 669 source tests passed, 60 skipped. Fresh wheel/sdist installations each passed 20 host tests. A fresh no-cache PyPI installation passed those tests and the actual OpenSSH loopback matrix (CLI target/jump passwords, SDK no-prompt rejection, configured key and isolated-agent direct/jump access). Systemd is stubbed in that transport matrix; shared-worker rollout and machine reboot recovery remain separate.

Published Python 0.16.2 also completed a tracked process on a retained staging host: run `6aa90495100be79cea5a92bf` succeeded with exit 0 and stdout `DreamLake Python 0.16.2 live acceptance`. The host had a fresh verified heartbeat. This did not re-enroll or reboot it and does not establish production acceptance.

Registry hashes and downloaded archive bytes match the reviewed candidates:

- Wheel: `17d33ef57e0aa140a30d76656cdd61418f2c3402e340de5cc824332a71d2a423`
- Source distribution: `16f90b06e620958b7be5f41e2d2241355271b5d289431dedb09380323b3ba4ca`

[Release assets](https://github.com/fortyfive-labs/dreamlake/releases/tag/v0.16.2) · [Manual SSH test](https://github.com/fortyfive-labs/dreamlake/blob/v0.16.2/scripts/HOST_NONINTERACTIVE_SSH.md).

## 0.16.0 — 2026-09-15

**Published to PyPI.** Release [#57](https://github.com/fortyfive-labs/dreamlake/pull/57) includes reviewed Python #50/#51/#55/#56; tag `v0.16.0` pins source `ce428dc`. Public PyPI distributions and GitHub release assets match the hashes below. The older password-only candidate #52 was superseded.

- `client.runs.submit(setup=..., allow_vault_delivery=True, ...)` submits an explicitly reviewed, pinned repository and selected credential mappings. Repeating the exact request ID recovers uncertain submissions. Private output is discarded; Python never prompts or implicitly reads a setup file. [Paired CLI/Python guide](runs.md).
- `client.runs.capabilities(namespace)` reports authenticated server support and limits, separately from fresh host readiness. Unknown response fields are excluded and repository origins are validated. The CLI counterpart is `dreamlake runs capabilities`.
- `client.vault.verify_host_password` verifies a saved binding with a private one-shot password channel. Reservation/recovery methods preserve the immutable replacement and provide owner-only pending snapshot reads. [Password guide](vault-passwords.md).
- KMS migration acknowledges retained-record schema 2, including password snapshots. The compatible backend must be deployed before those operations; older clients remain safely gated. [KMS guide](vault-kms.md).

Private execution requires matching backend configuration and a verified worker. Nymph #45 and optional private-API CA support #47 are merged. [Ordinary-daemon acceptance #492](https://github.com/dreamlake-ai/dreamlake-workspace/pull/492) records real success on a lab machine, cancellation and expired-permit refusal with fresh published CLI 0.20.0/Python 0.16.0 and an unpublished post-47 daemon. That fixture uses isolated API/control-plane services and a synthetic encryption provider; hosted activation and shared-worker deployment remain separate. Remote password mutation and rollback resolution remain unfinished.

### Validation

Python 3.12 source suite: 667 passed, 60 skipped. A fresh wheel environment outside the source checkout passed all 63 run/capability/password tests. Sphinx HTML builds successfully; existing documentation warnings remain. Fresh sdist and no-cache PyPI installations passed version/API checks. These checks do not establish hosted acceptance.

Public artifact SHA256:

- Wheel: `910a4491868a9e1f2e4f34d9b7b226e2402e05b83177de02ab13af9eab148c2d`
- Source distribution: `471e5d88051952a3dfaaab917e74e72b84092f87a356302b4763d78ca6a91810`

[Release and assets](https://github.com/fortyfive-labs/dreamlake/releases/tag/v0.16.0) · [CLI/Python command guide](https://docs.dreamlake.ai/hosts/private-runs/).

## 0.15.0 — 2026-09-13

**Published to PyPI.** Reviewed release PR #48 merged as `b698d8f`; tag `v0.15.0` points to that exact source. Public wheel/sdist downloads match reviewed SHA256 hashes. A fresh installation from the public PyPI index reports 0.15.0 and passes all 55 installed-package rotation tests. This excludes unmerged password-probe work; published-package remote and hosted rotation acceptance remain separate.

Adds `Vault.rotate_host_key`, account-owned binding lookup and exact cleanup confirmation. A shared CLI/Python immutable journal resumes interrupted saves, selected-key verification, conditional binding replacement and exact old authorization cleanup. Target and jump credentials are separate, no calls prompt, and shared old entries are not automatically retired. [Commands and recovery guide](vault-key-rotation.md). [Real candidate SSH acceptance](vault-key-rotation-acceptance.json) passed both clients for target and jump rotation with independent cleanup. Published clients, hosted KMS and enrollment acceptance remain separate; password rotation remains required follow-up.

### Release preparation evidence

Python 3.12.12: full suite 584 passed, 60 skipped; installed-wheel rotation suite 55 passed outside the source checkout; wheel and sdist fresh installations report 0.15.0 and expose `Vault.rotate_host_key`. Sphinx HTML build passed with 38 warnings. The first full run encountered an unrelated concurrent-file duplicate-ID assertion (583 passed, 60 skipped); its isolated four-test file and the subsequent full run passed. No unrelated runtime changes were made. Live source acceptance remains the linked four CLI/Python target/jump flows with cleanup; this release preparation does not establish published-package or hosted rotation acceptance.

## 0.14.0 — 2026-09-13

**Published to PyPI.** Wheel and sdist hashes match the reviewed artifacts; a fresh registry installation reports 0.14.0. Paired CLI 0.17.0 publication is pending. This release contains only merged changes.

- Personal owners can inspect trusted prefix KMS policies, preview retained records,
  activate empty prefixes, and explicitly start/resume populated-prefix migrations.
  Immutable request IDs recover uncertain outcomes; explicit prefixes are checked
  before resuming. The SDK never prompts or advances migration in the background.
- Conditional host-binding replacement and owner-only operation recovery retain
  both credential identities until explicit cleanup. This metadata API does not
  install or revoke remote SSH keys; remote rotation candidates are excluded.

Migration requires backend [#359](https://github.com/dreamlake-ai/dreamlake-workspace/pull/359).
The operator migration flag defaults to false and must remain disabled until all
writers enforce policy epochs. Installing this package does not enable migration,
configure customer grants, or prove hosted acceptance. [Paired KMS guide](vault-kms.md).

## 0.13.0 — 2026-09-13

**Published to PyPI.** Wheel and sdist downloads match the reviewed SHA256 hashes; a fresh registry installation reports 0.13.0. Paired CLI release: 0.16.0. The matching Vault backend
is required; local package validation is separate from hosted deployment.

- HOTP registrations import inactive by default. Explicit `hotp_owner="dreamlake"`
  or `activate_otp` takes counter ownership; `otp(request_file=...)` preserves one
  private immutable intent for issuance/recovery. It never prompts or modifies pass.
- `list()` preserves complete metadata results through bounded pages; `list_page()`
  exposes continuation and owner-only retired inclusion. Account/config changes
  during traversal abort without returning a partial result.
- `unbind_host_credential()` releases exact personal retention references, including
  after host deletion, without claiming remote revocation or deleting active secrets.

[Examples and recovery limits](vault-operations.md). Source:
[HOTP #38](https://github.com/fortyfive-labs/dreamlake/pull/38),
[pagination #39](https://github.com/fortyfive-labs/dreamlake/pull/39), and
[unbind #36](https://github.com/fortyfive-labs/dreamlake/pull/36).

## 0.12.0 — 2026-09-13

Post-enrollment saving accepts explicit target/jump `HostCredential` selections,
keeps passwords in memory and selected keys in protected files, and never prompts
inside the library. Saving failures preserve the successful enrollment result.
Interrupted writes retain unknown outcomes and durable request IDs; interrupted
bindings preserve metadata-only recovery arguments.

[Paired CLI/Python usage](hosts.md) targets CLI 0.15.0 / Python 0.12.0. Source is
merged in [Python #34](https://github.com/fortyfive-labs/dreamlake/pull/34),
[CLI #47](https://github.com/dreamlake-ai/dreamlake-cli/pull/47), and
[backend #336](https://github.com/dreamlake-ai/dreamlake-workspace/pull/336).
Published on PyPI and GitHub; wheel/sdist downloads match the release artifacts. A fresh PyPI installation passed version/API/redaction checks. Hosted acceptance remains pending. The earlier lab snapshot is
separate evidence; see the [Vault Dev Note](https://docs.dreamlake.ai/dev/notes/vault-runtime/).
