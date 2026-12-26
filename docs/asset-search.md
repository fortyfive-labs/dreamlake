# Asset search in one bundle

`client.bundles.search` reads the published search index of **one** bundle. It
is read-only: it does not enable, build or change an index, and it downloads
nothing. It needs a server with bundle search turned on and an index published
for the bundle by its administrator.

```python
from dreamlake import DreamLakeClient

client = DreamLakeClient()
page = client.bundles.search("fortyfive", "simready", "storage bin", kind="object", limit=5)
print(page.indexed.version, page.total, page.stale)
for hit in page.hits:
    print(hit.indexed_ref, hit.physical_evidence, hit.unknown)
```

`q` is an entry name, a source ID or natural language; an empty `q` lists the
index. `kind` is `robot`, `part`, `object` or `scene`. `mode` is `hybrid`
(server default), `keyword` or `keyword-native`. `limit` is 1–50.

## Pin a version

```python
page = client.bundles.search("fortyfive", "simready", "storage bin", version=7)
```

With `version`, the serving index must be of exactly that bundle version. If it
is not, the call raises `BundleSearchError`: no other version is searched and
the global search is never used instead. The SDK also checks the answer, so a
server that does not know `version` raises `indexed_version_mismatch` (with
`status` `None`) instead of returning another version.

Each hit has two references:

- `hit.indexed_ref` — `namespace/bundle@<indexed version>#entry`. Keep this one
  to name exactly what was searched. It is `None` from an index built before
  the server recorded it.
- `hit.ref` — the entry as displayed when it was indexed; its version can be
  older than the indexed bundle version.

## Evidence and unknowns

`hit.physical_evidence` is a `PhysicalEvidence` or `None` (an older index):

| Field | Meaning |
|---|---|
| `dimensions_m` | three numbers in metres, or `None` |
| `mass_kg` | number, or `None` |
| `up_axis` | `"X"`, `"Y"`, `"Z"`, or `None` |
| `rigid_body_count` | integer, or `None` |
| `source` | where the server read the values, or `None` |

`None` means the index did not establish the value. `hit.unknown` names every
such field, plus `license` when the entry states none and `indexedRef` when it
is missing. The SDK estimates nothing. Search also never says whether an asset
fits a gripper, what the inside of a bin measures, or whether an asset has an
articulation or a controller; `page.to_agent_dict()["notAssessed"]` lists these.

`hit.native` is metadata as authored in the bundle (tags, license,
attribution, format, source IDs, USD labels). `hit.generated` is text written
by a model, or `None`. They are separate fields and are never merged.

## Pages

```python
page = client.bundles.search("fortyfive", "simready", "bin", limit=20)
while page.next_cursor:
    page = client.bundles.search("fortyfive", "simready", "bin", limit=20,
                                 cursor=page.next_cursor, version=page.indexed.version)

for hit in client.bundles.iter_search("fortyfive", "simready", "bin", max_hits=100):
    ...
```

Repeat `q`, `kind` and `mode` with a cursor. `page.total` counts matches before
pagination. `iter_search` pins every page to the first page's indexed version;
if the index is replaced mid-way it raises, and the search starts again.

## Output for a model

`page.to_agent_dict()` and `hit.to_agent_dict()` return JSON for a prompt or a
tool result: native and generated text under separate keys, `indexedRef` and
`effectiveHash` for pinned identity, `physicalEvidence` with its `source`, and
the `unknown` list. They leave out `thumbnail_url` (a short-lived signed URL)
and the cursor, and replace any URL in metadata that carries a query, fragment
or user info with `[url withheld]`. No token appears in any result. Use
`hit.thumbnail_url` in code only; `repr()` does not show it.

## Credentials and errors

The client sends `DREAMLAKE_API_KEY`, or the token saved by `dl login` or
`python -m dreamlake login`, when there is one. A public bundle can be searched without a token.

`BundleSearchError` has `status` and `code`:

| Status | `code` | Meaning |
|---|---|---|
| 404 | `not_found` | The bundle is missing, hidden, or not readable with these credentials. |
| 409 | `search_not_available` | The bundle has no published index. |
| 409 | `indexed_version_mismatch` | The index is not of the requested `version`. |
| 409 | `cursor_expired` | The index changed; search again without the cursor. |
| 400 | `invalid_cursor` | The cursor is not from this search. |
| 502 | `invalid_bundle_search_response` | The answer was malformed (for example a pinned reference of another version). It is refused, not repaired. |
| `None` | `indexed_version_mismatch` | The answer was not from the requested `version`. |

Invalid arguments raise `ValueError` before any request. Requests are not
retried and redirects are not followed.

## Materializing a pinned hit

`client.bundles.search` is read-only and downloads nothing; native Python
`bundles.fetch` is not yet part of this release. To materialize a selected hit's
declared `uses` prefixes and `refs` closure locally with BLAKE3 verification,
pass `hit.indexed_ref` to the standalone DreamLake CLI (`dl bundle pull`) and
confirm that the pulled `effectiveHash` matches `hit.effective_hash`:

```bash
dl bundle pull fortyfive/simready@7#storage_bin -o ./work/bin --json
```

Refuse to materialize a hit whose `indexed_ref` is `None` rather than falling
back to the older displayed `hit.ref` or `@latest`.

## Example: inventory and materialization for a robot task

`examples/robot_task_asset_inventory.py` lists candidates for each role of a
task from one indexed version and prints JSON with pinned references,
`effectiveHash`, evidence and unknowns. By default it reads only:

```bash
python examples/robot_task_asset_inventory.py fortyfive/simready \
    --need "bin=storage bin" --need "item=small cardboard box" --version 7
```

Pass `--materialize ./work` (and optionally `--lazy`) to pull the top pinned
hit for each role into `./work/<role>` via `dl bundle pull` and verify that the
materialized version and `effectiveHash` match the search hit:

```bash
python examples/robot_task_asset_inventory.py fortyfive/simready \
    --need "bin=storage bin" --need "item=small cardboard box" --version 7 \
    --materialize ./work
```
