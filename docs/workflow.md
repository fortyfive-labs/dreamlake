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

## Check delivery

The SDK sends events in the background. A network failure can leave
the canvas incomplete. If you need to verify delivery, call `run.flush()`
inside the session and handle `wf.WorkflowError` separately from work
errors. For a local test, pass `sink=wf.MemorySink()` in place of
`namespace` and inspect the sink's `log` after the session closes.

See the [canvas guide](https://docs.dreamlake.ai/workflows/live) for
outputs and the [CLI guide](https://cli.dreamlake.ai/workflows/live)
to follow the run from a terminal.
