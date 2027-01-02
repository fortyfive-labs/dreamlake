# Live workflows in Python

Use `dreamlake.workflow` to show a running program on a DreamLake canvas.
Each session records one run. Your program creates the nodes and reports
the results.

## Check three image widths

Install `dreamlake` 0.74.0 or later. Sign in with `dl login`. Set
`DREAMLAKE_NAMESPACE` to a namespace where you can write. The example
uses three widths in pixels. It sends no images.

```python
import os
import dreamlake.workflow as wf

widths = [800, 480, 640]
namespace = os.environ["DREAMLAKE_NAMESPACE"]
with wf.session("tool-check-widths", namespace=namespace) as run:
    print(run.url)
    with run.agent("Check image widths") as agent:
        agent.prompt(
            "Find images that are too small for training.",
            detail="Count widths below 640 pixels. Include each image once.",
        )
        agent.act("Read widths")
        small = 0
        for i, width in enumerate(widths, 1):
            small += int(width < 640)
            agent.progress(i / len(widths), text=f"{i} of {len(widths)}")
        agent.data({"checked": len(widths), "small": small}, title="Width check")
```

Open the printed URL. Select **Width check**. The table shows three
images checked and one below the limit. The agent and session finish
when their blocks end. A second run creates a new session.

## Stages of one session

From 0.75.0, declare known stages in order before work starts. In an open
session `run`, give each stage its own input and the same session name.

```python
changes = run.input("Merged changes")
tests = run.input("Test runs")
read = run.agent("Read changes", stage_of="Release manager", input=changes)
check = run.agent("Check tests", stage_of="Release manager", input=tests)
```

Use a name of 1 to 80 characters after trimming. The canvas groups the
objectives in a dashed block. Your program carries the context between calls.
Omit `stage_of` for independent calls.

## Report work

| Call | Effect |
| --- | --- |
| `run.input(title, text=...)` | Create an input. Pass it as `input` to `run.agent` to connect it. |
| `agent.plan(steps)` | Show the steps you expect to take. |
| `agent.progress(text="Read headers")` | Show activity when the total is unknown. |
| `agent.log(line)` | Add a short diagnostic line to the node. |
| `agent.data(values, title=...)` | Connect a table of results to this agent. |
| `run.checkpoint()` | Wait during a pause. Raise `wf.Stopped` on a stop request. |

## Calls, programs and a conclusion

From 0.76.0, a program can report a tool call and the program it ran.
Use a UDF for one invocation of a user-defined function or script.
The calls below report work. Your code still does the work.

```python
import dreamlake.workflow as wf

sink = wf.MemorySink()
with wf.session("widths", sink=sink) as run:
    request = run.request("Check the image widths.", question="Any below 640 pixels?")
    with run.agent("Check", input=request, stage_of="Review", about="Count small images.") as agent:
        program = agent.udf("Widths", source="sizes.py", args={"limit": 640})
        call = agent.call("Check widths", input="python sizes.py", runs=program)
        small = sum(width < 640 for width in [800, 480, 640])
        program.finish(data={"small": small})
        call.finish(exit=0, output=str(small))
        agent.data({"small": small}, title="Width check", made_by=call,
                   final=True, summary=["One image is too small."])
```

Use `about` on an agent, a stage or a UDF. Use `text` on the UDF for
a longer explanation. Both `agent.call` and `agent.udf` start work.
Pass `start` and `end` in epoch milliseconds if you have the times.
Otherwise the SDK uses the current time.

The default tool is `command`. Other choices are `edit`, `read`, `image`,
`agent`, `mcp` and `other`. Pass `name` for a named tool and `agent` for
the child it started. A call can have `args` and `input`.

- Use `call.finish("denied", reason=...)` for a refusal before execution.
  It has no output, exit code or program run.
- Use `call.finish("stopped", output=..., reason=...)` for an interruption.
  Finishing a call also finishes its program if it is still working.
  `agent.stop(reason)` stops the current plan step and open calls.
- Use `call.finish("error")` for failure. A nonzero exit code also
  marks a failure.

Any output can take `final=True` and up to three `summary` lines.
Use `text` for the full conclusion. The output belongs to the agent
unless you pass `producer=program`. Use `made_by` for the successful
call that wrote it. These fields need a server that supports them.

## Run a function and record it

Added in 0.81.0. `agent.record(function)` gives you the same function. Call it as before. Each
call runs the function and shows its arguments, its result or its error.

```python
import dreamlake.workflow as wf

def count_wide(widths, limit=640):
    return sum(width > limit for width in widths)

with wf.session("widths", sink=wf.MemorySink()) as run:
    with run.agent("Check") as agent:
        wide = agent.record(count_wide)([800, 480, 640])
```

**A function from a bundle** needs nothing more. The SDK reads the bundle and
its version from the folder that `dl bundle pull` or `dl bundle add` made. It
then compares the Python files there with the published ones. If you changed
one of them, it records the call without the bundle and logs a warning.

```python
import sys
sys.path.insert(0, "picture-tools")  # dl bundle pull your-team/picture-tools@1
from picture_tools import find_object

box = agent.record(find_object)(photo, "red")  # your-team/picture-tools, version 1
```

**A Lakeshore function** works in the same way. `agent.record(count_wide)(widths)`
calls it as you would. `agent.record(count_wide.remote)(widths)` runs it on your
compute and waits. `submit` and `map` are refused, because they return before the work ends.

- Arrays and pictures show as their size. To store a returned picture, review it
  and pass `picture=True`, with a `caption` if you want one.
- An `async` function works too. A generator is refused.
- An error is recorded and then raised as usual.

## Record a function result

Use this form when other code runs the function.

In 0.77.0, record each invocation with a new `agent.udf` call.
The recorder never invokes the function. Finish
the handle before finishing any tool call that runs it.

```python
import dreamlake.workflow as wf
from PIL import Image

with wf.session("preview", sink=wf.MemorySink()) as run:
    with run.agent("Check") as agent:
        agent.udf("score").finish(data={"score": 9})
        picture = Image.new("RGB", (80, 60), "blue")
        agent.udf("Preview", bundle="lab/vision", version="7", method="render").finish(
            result=picture, caption="Blue sample")
```

If you already have a named function `render` and its resolved bundle
reference, `agent.udf(render, bundle="lab/vision@7")` takes the method
from the function name and the version from the pin. Pass a positive
snapshot number as text or an immutable release tag such as `v1.0.0`.
Moving aliases and unprefixed tags such as `1.0.0` are invalid.

For `agent.udf(render, bundle="your-team/tabletop@1#pick-block:mjlab")`
the node stores `your-team/tabletop`, `"1"` and `render`. The entry and
backend select the implementation in the caller and are omitted from
the node. Supply `method` explicitly for aliases. A title alone never
implies a bundle. A function from a pulled bundle needs no pin, as described above.

Both forms accept one `result` alongside `data`. Use the same image
inputs as `agent.image`. Review the pixels first. The recorder redacts
the caption but cannot redact pixels. An encoded picture over 4 MiB
or a failed upload produces a warning. The call still arrives without
the picture. On an explicit unknown-field
refusal from an older server, delivery retries without the details and
picture. An uploaded blob can remain in the workflow.

## Record Claude Code or Codex

Find a session on this machine. Pass its ID, a unique prefix or the
main transcript path. Use `show --output` to inspect a recording locally.

```bash
python -m dreamlake.workflow.swarm.recover find
python -m dreamlake.workflow.swarm.recover show SESSION --calls --output preview
```

Read `preview/events.jsonl` and check the pictures in `preview/blobs`.
The recorder checks text locally before shortening or sending it.
It hides named credentials in commands, configuration and headers.
It also recognises some token formats.

A short secret of unknown form without a label can stay visible, and the
recorder can mistake ordinary words for credentials.
A table row without its header can also leave a value visible.
Review the session before sharing it, including pictures and anything
your program sends directly through the SDK.

Version 0.77.0 keeps the recording IDs from 0.76.3 for the same session
and `--calls` setting. Version 0.76.3 started a fresh recording and left
earlier recordings unchanged. In 0.75.0 a value after
`--key` could appear in a title, request or message. Check earlier
recordings before sharing them again.

To follow a running session, give the destination namespace and workflow.

```bash
python -m dreamlake.workflow.swarm.recover follow SESSION --namespace acme --workflow widths --calls
```

Calls are off by default. `--calls` includes tool arguments, input and
output. It uses a separate session. Long inputs and outputs keep both
ends. The canvas keeps up to 300 calls, with failures first. If a server
refuses the new events, the recorder warns once and continues without
calls or UDFs.

Codex can show a preview while a wrapper runs. Only the recorded tool
items count as calls. A skipped command disappears when the wrapper ends.
Parallel commands can arrive in a different order from their previews.
The recorded item supplies the command and its timing. Waiting for a
running cell adds no call. A wait for agents still appears.

With `--calls`, the main agent’s last answer appears under **Answer**.
The recorder keeps the redacted text and takes up to three summary lines
from it. The summary skips Markdown tables. The full text keeps them.
The last approved picture from that turn appears with the answer.
A later answer updates the same card. A final output from a program takes
precedence.

Use `--idle-exit 3600` to stop following after an hour without new lines.
A long program can be quiet for minutes. Set the timeout longer than the
longest step. Add `--complete` to close unfinished calls and end the
session on idle exit. Otherwise the session stays open. You can also run
`show` with the same destination and options to end it.
Use `show --dry-run` for local counts.

### Attach in the background (provisional)

Added in 0.82.0. The reporter can follow a local Claude Code or Codex session
after the command exits. Use Linux or macOS and Python 3.11 or later. Sign in
with `dl login`. Check what will be shared with `recover show --output` first.

```bash
python -I -m dreamlake.workflow.swarm.attach find --provider codex -- blocks
python -I -m dreamlake.workflow.swarm.attach allow acme
python -I -m dreamlake.workflow.swarm.attach attach --namespace acme --session SESSION_ID
python -I -m dreamlake.workflow.swarm.attach status --run RUN_ID
python -I -m dreamlake.workflow.swarm.attach detach --run RUN_ID
python -I -m dreamlake.workflow.swarm.attach disallow acme
```

Since 0.82.1, `attach --under project:acme/grasp-bowl` checks the Project and adds
`under` and `say` to the answer. An agent can show `say` to the person: it names
the Project and links to the canvas. `path_not_found` means that the Project does
not exist or that you cannot open it. The path is not stored on the run.

Use the exact ID from `find` or the path to the root transcript. **Find prints
a title from your session.** It uses the Claude custom title, then the AI title,
or the Codex thread name. Without a name it prints the first words of the first
request. The local redactor runs before the 80-character limit. Search stays
on this computer. Treat its output as private.

Inside an agent command, omit `--session` to use the current session.
The recorder checks `CLAUDE_CODE_SESSION_ID` or the Codex root
`CODEX_SESSION_ID` and falls back to `CODEX_THREAD_ID` for a root thread.
If the IDs disagree, the reporter needs proof in the child record that
the thread belongs to that root. If both providers are set or the root is
unclear, choose the session yourself.

Since 0.85.0, `attach` first finds your saved session in DreamLake. If there is none, it
saves one as private, with the working directory, in the namespace that you
chose. The run then has the readers of that session: at first only you, and later
the people you share the session with. If it was already saved as public, every
signed-in person can open the canvas, and the answer has `"public": true`.
The workflow is always in the namespace of the session. `session_elsewhere` names
the right `namespace`. `session_unlinked` means that the saved session or the workflow
is gone or was moved: attach again. Older servers do not know this connection.
Then attach gives `server_outdated` and sends nothing from the session.
A recording without a session ID or a working directory gives `record_unsupported`.

Permission covers the signed-in account, server and namespace on this computer.
Permission from before 0.85.0 does not include the saved session, so attach asks once more.
Only use `allow --yes`
after the person has explicitly agreed in this conversation. To share the main agent’s
answers and tool inputs and outputs, ask separately and add `--calls` to **both** `allow` and
`attach`. This uses a separate run.

After permission and a successful write check, the reporter sends the same
redacted title that `find` prints. It also sends your requests, agent names, steps, times,
messages between agents and subagent results, including failure reports.
It omits author and model metadata, pictures (even ones approved for recovery),
commit details and links extracted from the recording. The redactor hides
known secrets. File names, relative paths, branches and repository names can
still appear in shared text, including tool arguments and output with `--calls`.

The command returns JSON with the run ID and canvas URL. Use `--workflow`
to choose the workflow name. The reporter sends history while the status is
`starting`, then shows `live` or, after ten quiet minutes, `idle`. An idle
reporter wakes on new lines. After 24 hours without a new line it completes
the run and exits. Attach again with the same settings to continue that run.

During a network outage the reporter retries automatically. If the server
rejects an expired login, `status` shows `failed` with `not_signed_in`.
Sign in again with `dl login` and repeat the same attach command. Keep the
transcript and local state so the reporter can retry unacknowledged changes
and read any new lines.

Only one reporter follows a session at a time. Detach before changing the
target or calls setting. Detaching leaves the agent and the remote history
alone. Since 0.84.2 the canvas then shows the run as Stopped, and agents that
were at work get the note that they may still be at work. Attach again to go on.
To stop all reporters for this account and namespace and revoke both
permissions, run `disallow`. Both commands work offline. After the reporter has
stopped, they try for a few seconds to send this one change of status, with the
login that started the run. It has nothing from the session. `ended` in the
answer tells if the canvas shows the end. If not, run `detach` again later. If the current login
cannot be matched locally, including after logout, `disallow` revokes every
account for this namespace on this server. Earlier preview grants must be renewed
because the prompt now includes the title and the saved session. Stop resets the reporter’s connections
and discards unsent data. **Bytes the server already has cannot be recalled**,
even if the server application reads them later. Data already in transit may
also arrive. The reporter passes an API key through a private, unnamed file
descriptor and keeps it out of command arguments and the worker environment.
The idle worker closes that descriptor and holds the key in memory.

Attach requires a direct connection and ignores `HTTP_PROXY` and `HTTPS_PROXY`.
Resetting the connection to a proxy cannot stop it from forwarding data
it has already buffered. If you need a proxy, use `recover follow`.

Use `status` without a run ID for local records.
If a reporter dies, status shows `failed` and `reporter_stopped`. Attach again
to resume. Keep the local state private. The recorder stores redacted facts,
cursors, pending batches and consent under `$XDG_STATE_HOME/dreamlake-workflow/attach`
(default `~/.local/state/dreamlake-workflow/attach`).

A run holds 500 nodes. Requests, agents and results take priority. With
`--calls`, the newest 300 tool calls are shown, or fewer if space is tight.
When older calls are left out, `status` gives their count in `callsDropped`.
If the other nodes alone exceed the limit, attach returns `session_too_large`
or a running reporter shows `failed` with that code.

If the recording was cut or replaced, detach and attach again. A cut file
is read from the start. A changed first record or file number starts a new run and leaves the
old run intact. Malformed rows are skipped and counted locally in
`skippedRows` when nonzero. After damage to a pending batch, the reporter
compares saved facts with the server’s last confirmed state and sends the
missing changes. Intermediate updates in that batch may be lost.

Interrupting the Python command with Ctrl-C or SIGTERM can leave stdout empty.
The shell reports 130 or 143 respectively. During import, the process can
terminate directly on the signal. A reporter that has already started runs
independently. Use `status` and `detach` to check and stop it.

### Add details

Both commands accept `--config recorder.json`. Every entry is optional.

```json
{
  "question": "Any below 640 pixels?",
  "tasks": {"Inspector": "Read each image header."},
  "about": {"Report": "Count small images."},
  "stages": [
    {"at": 1767225600000, "title": "Check"},
    {"at": 1767225660000, "title": "Report"}
  ],
  "udfs": [
    {"name": "Widths", "pattern": "sizes[.]py (?P<batch>[0-9]+)",
     "source": "sizes.py", "results": "counts-{batch}.json"}
  ]
}
```

Match tasks by agent name. Stage times are epoch milliseconds.
Each request links to the latest stage that started at or before its
arrival. Earlier requests link to the first stage. A turn ending or a
pause in the session does not change the stage.
Without stages, only the latest request links to the main session.

With `--calls`, the first matching Python regular expression names the
program. Named groups supply its arguments. For `python sizes.py 7`,
the recorder reads `counts-7.json` beside the configuration after a
successful call. Use a small JSON object such as `{"small": 1}` (up to
64 KiB). Placeholders in the filename accept letters, digits, underscores
and hyphens. Only list files you intend to share.

For a known bundle method, add `"bundle": "lab/vision", "version": "7",
"method": "render"` to its entry in `udfs`. The recorder can reuse an
approved output picture attributed to the matching invocation. A path
in the results file does not approve or upload an image.

The recorder joins two levels of result names with a space.
For example, `{"small": {"finished": 4, "trials": 5}}` gives two rows,
`small finished` and `small trials`. Deeper values stay as JSON strings.
If the names would collide or exceed the size limit, the recorder keeps
the group as a JSON string.

To allow a picture, inspect it first. Run `sha256sum chart.png > pictures.txt`
and pass `--pictures pictures.txt`. The recorder checks the bytes against
the list before including a picture from the session. It does not
redact the contents of pictures.

While following Claude Code or Codex, the recorder sends text and calls
even during a picture upload. It retries network failures, timeouts,
rate limits and server errors up to five times, waiting 1, 2, 4, 8 and
16 seconds between attempts. It keeps the approved bytes in memory while
following the session. Once the upload succeeds, it adds the picture to
the existing call or output. An oversized or unsupported picture is
omitted immediately. If all attempts fail, the recording continues
without that picture. At shutdown, all pending uploads share a single
30-second wait. If the server rejects an event, the follower warns once,
isolates the rejected details and keeps recording later calls.

With `--calls`, both `follow` and `show` include each approved Codex
picture once. Local paths and `file:///` or `file://localhost/` URLs
are accepted. When the recorder can identify the command that wrote
the picture, it links the picture to that command. Each helper that
reports the same picture has a link to the shared output.

A report can name a picture even when the command only names a script.
You can approve a picture while following the session. Append its hash
with `sha256sum chart.png >> pictures.txt`. When the list changes, the
recorder checks the current bytes at up to 1,024 recent paths. After a
restart it reads the paths again from the local record.

## Show a running embr kernel (provisional)

Install the observer once, before the kernel starts work. This example
uses two child agents and a simulated clock. It needs the Python kernel,
no hardware or model. Replace `my-team` with your namespace.

**Proposed consent wording** — Share redacted agent names, event kinds,
times, status and links between agents with people who can read this workflow?

The observer uses the same basic permission as `attach` for this account,
server and namespace. Without it the observer sends nothing and prints
one line. After signing in, run
`python -I -m dreamlake.workflow.swarm.attach allow my-team` if you agree.
That command also grants the broader sharing described in its prompt for
future session attachments. A new login may need another `allow`.
Use `disallow` in place of `allow` to revoke the grant. The observer checks
it before each send. Data already sent or in flight cannot be recalled.

```python
from embr import Kernel, Plugin
from dreamlake.workflow.embr import workflow_sink

class Job(Plugin):
    def __init__(self, name, *children):
        self.name, self.children = name, children

    def apply(self, ctx):
        for child in self.children:
            ctx.use(child)

kernel = Kernel()
sink = workflow_sink(namespace="my-team", workflow="grasp-bowl")
kernel.use(sink)
kernel.use(Job("Grasp bowl", Job("Locate"), Job("Lift")))
kernel.clock.advance_to(1.0)
kernel.retire("Locate")
kernel.retire("Lift")
kernel.retire("Grasp bowl")
kernel.retire(sink.name)
sink.wait(5)  # Outside the control loop, give the last batch time to arrive.
print(sink.url)
```

Each kernel gets a run. A nested job links to its parent. The Kernel card
appears if events were left out, the connection was interrupted, a fault has no
known owner, or the run ended without any agent. Once visible, it stays and
shows links to jobs delegated without a known caller.

A flat plugin also appears if it
registers both a one-shot task with a default label and a trigger at
activation, and provides no service. This shows a planner while leaving
out clocks and service providers. A separate inner kernel needs its own
observer.

Use short, non-sensitive names. Use at most one slash, as in `skill/pd`.
Words of 16 or more characters get a generic label. The
observer hides absolute and home paths, file extensions, URLs and names
that look like secrets. It never shares task labels, payloads, arguments,
observations, prompts, messages or results. There is no option to enable them.

Retire a child explicitly to mark it Done after a clean end. Retiring
a parent stops its remaining children. A planned shutdown or revocation
can still complete the run. A child removed when its parent fails to start
shows Stopped. A successful retry of the parent also resolves that stop.
A revised job waits for its dependencies. Only a clean retirement marks it Done.
The current step shows progress. Failures, rollbacks and stops keep a stop
mark even when a later attempt succeeds.

A failed request, task, trigger or effect marks the run failed. The
observer uses the callback owner when the kernel supplies one. Older
kernels provide only labels, which can repeat or change after activation.
When ownership is unclear, possible owners cannot finish as Done.
A retry clears a known fault only when the same job (same parent and name)
later finishes Done. This includes a version restored by rollback. The job
keeps **Failed** and **Retried** in its steps. Unresolved faults and faults
with an unknown owner keep the run failed. A clean revision or adjustment
does not count as an interruption.

The queue holds 4,096 records. The worker groups changes up to four times
a second and keeps 500 nodes including Kernel and 12 recent steps per
node. The Kernel title and `sink.dropped` report omissions. During an
outage the observer merges changes in memory and retries with up to 15
seconds between attempts. A notice marks gaps in history. A hard kill
leaves the last heartbeat. Nothing is replayed from disk.

Create the sink before the control loop so imports finish first. Python
threads and garbage collection can still delay ticks. Measure timing in
your own simulation. The observer leaves process-wide GC settings alone.
Retire the observer last. Call `wait` outside the loop. It returns false
on timeout or an incompatible kernel. A true result means the worker
exited, including after a permanent delivery error.

The observer, `attach` and `recover follow` tell the canvas that it cannot
control these runs. Older servers may still show controls.

## Check delivery

The SDK sends events in the background. A network failure can leave
the canvas incomplete. If you need to verify delivery, call `run.flush()`
inside the session and handle `wf.WorkflowError` separately from work
errors. For a local test, pass `sink=wf.MemorySink()` in place of
`namespace` and inspect the sink's `log` after the session closes.

See the [canvas guide](https://docs.dreamlake.ai/workflows/live) for
outputs and the [CLI guide](https://cli.dreamlake.ai/workflows/live)
to follow the run from a terminal.

## Ask a person to review an output

Added in 0.80.0. Use a server with output review support. Older servers report
“This server does not support reviews yet” and keep the original output.

```python
out = agent.image(picture)
while True:
    check = agent.review(out, question="Keep this crop?")
    if check.status == "approved":
        publisher = run.agent("Publish", input=out)
        publisher.data({"published": publish_crop(picture)}, sources=[out], final=True)
        publisher.done()
        break
    if check.status != "rejected":
        break
    picture = revise_crop(picture, check.comment)
    out = agent.image(picture, sources=[out])
```

Here `revise_crop` and `publish_crop` are your own functions.
Pass an image or an output from the same session. To continue immediately after
submission, use `check = agent.review(output, question="Keep?", wait=False)`.
Use `check.read()`, `check.wait(timeout=30)` or `run.review(check.node)` on a
connected session. Only `approved` means yes. A rejection includes a comment.
`check.answer` carries the act ID, person and server time. A timeout in seconds
leaves the review open. Call `check.withdraw()` while waiting to cancel it.
Each revision needs a new output. A failed submission raises `WorkflowError`
without retrying it as an ordinary question. File recordings support submission
with `wait=False` only. A live answer requires a canvas with output review controls.

Unlimited waits print the run address once to stderr. Review waiters use the
session connection and a shared snapshot fallback. Temporary read failures
back off and retry until the timeout. Sign in again on 401, check access on
403, and verify the session on 404. Only a browser writer on the canvas
socket can answer or remove a submission.
New outgoing connections are allowed in any state except `reviews` and loops
back through the submitted output. This includes paths through other agents
and stages of its maker. You can remove a downstream agent. Editing a protected
connection or removing the maker fails locally without dropping other work.
