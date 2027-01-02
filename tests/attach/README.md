# Attach reader fixtures

All recordings are made up. The two basic fixtures each use one UTF-8 JSONL
transcript. Read it once from the start with redaction on, no approved pictures
and no saved cursor. Use UTC and a clock at 1775304000000 ms. Treat the file
as just written. Compare the ordered event array before transport (no batch
reference, sequence, heartbeat or session close).

| Recording | Default | Tool inputs and outputs enabled |
| --- | --- | --- |
| Claude Code | [events](claude/events.json) | [calls](claude/calls.json) |
| Codex | [events](codex/events.json) | [calls](codex/calls.json) |

For the team cases, start at [team.jsonl](teams/claude/team.jsonl) or
[rollout-group.jsonl](teams/codex/rollout-group.jsonl). Load the two child
records from the same fixture tree. Compare with the adjacent `events.json`
and `calls.json`. Both examples resume on the same root after a completed
turn and cover messages, a failed task and a cancelled task. The planted
fake credential must be hidden in both modes.

A TypeScript test can use the same files. Parse the JSONL lines, pass them to
the reader with calls off and on, then compare each result with the corresponding
JSON file using deep equality. Object key order does not matter. The string
`piece-marker` must occur only in the calls result.

Run `uv run pytest tests/attach` on Linux or macOS. The optional integration test
needs a loopback DreamLake server with an unused workflow name. Provide
`ATTACH_TEST_URL`, `ATTACH_TEST_KEY`, `ATTACH_TEST_NAMESPACE` and
`ATTACH_TEST_WORKFLOW` through the test harness. It leaves the runs in place.

The loopback tests include a proxy that withholds an acknowledgement after the
server commits a batch, then rejects the retry until the test changes its local
login. They check the order and count of requests in stored history.

To measure idle cost on Linux, use the test endpoint and distinct copies of
the Claude fixture with matching filenames and session IDs. Set mtimes to two
hours ago. Wait for `idle`, then sample the worker PIDs for 60 seconds, first
with one and then ten at once. Sum CPU runtime deltas from `/proc/PID/schedstat`
and RSS and PSS from `/proc/PID/smaps_rollup`. This measures quiet time between
the five-minute login checks. Disallow the test namespace when done.

## Consent and fields on the wire

The two prompts are pinned in `test_exact_consent`. The table covers Claude
Code and Codex. Each row follows a sentence in the prompt.

| What the person agrees to | What the reporter sends |
| --- | --- |
| Show this session in a namespace | Account lookup uses the saved credential. After permission, the namespace and workflow go in the URL. The open body contains only the derived `session` ID. |
| People with workflow access can read it | The existing workflow controls access. The reporter creates no share or reader grant. |
| Title, requests, agent names, steps, messages and subagent results | Redacted session title, requests, agent labels, task summaries, step labels, progress, timings, counts, agent messages and subagent reports including errors. Claude can supply task outlines and message summaries. Codex can supply agent commentary and placeholders for encrypted messages. |
| Default | No main answer or tool arguments, inputs, outputs or error text from tools. A step may say that an agent ran tests. |
| With `--calls` | Also the redacted main answer, its summary, and tool calls including arguments, input, result, exit code and failure or denial reason. |

After the write check, attach sends the redacted title from local `find`
(up to 80 characters) and follows renames. The first request can supply it.

The fixed lists in `test_attach.py` check actual HTTP bodies from both readers
in both modes, including updates and reattachment. The event envelope is
`ref` and `events`. Events use `op`, `at` and, where needed, a derived `id`.

| Event or node | Allowed fields |
| --- | --- |
| Session, heartbeat, removal | Session `title` and `status`, beat `ids`, removal `id` |
| Message | `from`, `to`, `text` |
| Edge `set` | `from`, `to`, `rel`, `at` |
| Request `set` | `kind`, `title`, `text`, `start`, `end` |
| Agent `set` | `kind`, `title`, `status`, `action`, `error`, `reason`, `intent`, `prompt`, `start`, `end`, `plan`, `dash` |
| Agent details | Action text and time, prompt summary, detail and ownWords, plan text, status and times, table counts and durations, course HTML |
| Tool `set`, calls only | `kind`, `title`, `tool`, `name`, `of`, `agent`, `status`, `start`, `end`, `args` (named scalar values), `input`, `output`, `exit`, `reason` |
| Answer `set`, calls only | `kind`, `title`, `final`, `view`, `text`, `summary` |

Neither mode sends picture blobs or references, raw transcript paths, author
or model metadata, working directories, branch, repository or commit metadata,
or extracted links. Redacted text can still mention a name, file, relative
path, branch, repository or URL. The redactor is not a guarantee of anonymity.
Use only made-up examples here.
