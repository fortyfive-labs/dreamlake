# Attach reader fixtures

Both recordings are made up. Each directory holds one complete UTF-8 JSONL
transcript. Read it once from the start with redaction on, no approved pictures
and no saved cursor. Use UTC and a clock at 1775304000000 ms. Treat the file
as just written. Compare the ordered event array before transport (no batch
reference, sequence, heartbeat or session close).

| Recording | Default | Tool inputs and outputs enabled |
| --- | --- | --- |
| Claude Code | [events](claude/events.json) | [calls](claude/calls.json) |
| Codex | [events](codex/events.json) | [calls](codex/calls.json) |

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
