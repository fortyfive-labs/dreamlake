# Artifact visibility and sharing

Python 0.41.1 adds `DreamLakeClient.artifacts` for catalog reads and visibility
management. It uses the same saved login or `DREAMLAKE_API_KEY` as other SDK APIs.

```python
from dreamlake import DreamLakeClient

client = DreamLakeClient()
client.artifacts.set_visibility("my-team", "report", "unlisted")
artifact = client.artifacts.get("my-team", "report")
assert artifact["visibility"] == "unlisted"
print(client.artifacts.list("my-team"))
```

`set_visibility(namespace, artifact, visibility)` accepts `private`, `public`,
and `unlisted`. Unlisted permits anonymous direct-link reads while hiding the
artifact from public profiles and feeds. Namespace members still see it in their
catalog. This is not private access: anyone with the URL can open it.

The method checks that the artifact exists and `viewerCanManage` is true before
sending a visibility-only update. It preserves content, version history, share
tokens and other metadata. Errors are not retried automatically. After a timeout
or other uncertain result, call `get` before deciding whether to retry.

The importable Python CLI also accepts `--visibility unlisted` on
`python -m dreamlake.cli artifact push`. The standalone CLI supports both push
and `dreamlake artifact visibility report unlisted` starting with 0.104.8.

## Search artifacts

`search` reads one page of artifact metadata from `GET /artifacts/search`
instead of downloading the whole catalog. It matches the query,
case-insensitively, inside the title, artifact ID or a tag; it does not search
descriptions or content.

```python
page = client.artifacts.search("my-team", "dashboard", limit=20)
for row in page["artifacts"]:
    print(row["artifactId"], row["title"])
if page["hasMore"]:
    page = client.artifacts.search("my-team", "dashboard", limit=20,
                                   cursor=page["nextCursor"])

mine = client.artifacts.search(scope="me", query="report")   # yours + shared with you
trash = client.artifacts.search("my-team", deleted=True)      # members only
```

Outside your own namespaces only public artifacts are returned, the same as the
catalog. Options: `kind`, `person` (`created`, `contributed`), `sort`
(`recent`, `oldest`, `versions`, `name-az`, `name-za`), `limit` (1–200, server
default 50), `count="none"` to skip the exact total, and `include` (`cover`,
`facets`). Presigned cover URLs are returned only with `include=["cover"]`.
Invalid arguments raise `ValueError` before any request; a refused request
raises `ArtifactError`. It needs a server that serves `/artifacts/search`.

## Share only the most recent version

Python 0.42.1 adds a metadata-only policy setter:

```python
client.artifacts.set_share_latest_only("my-team", "report", True)
artifact = client.artifacts.get("my-team", "report")
assert artifact["shareLatestOnly"] is True
# Allow recipients to browse history again:
client.artifacts.set_share_latest_only("my-team", "report", False)
```

The method requires a boolean and namespace management permission. It resolves
renamed URL slugs to immutable IDs before writing and confirms the returned
policy. It changes neither the share token, visibility nor stored versions.
The policy limits nonmember readers (including public, unlisted, share-link and
Project readers) to the latest registered version. Namespace members retain
history. Existing links follow subsequent pushes; already downloaded content
cannot be recalled. This setting does not itself grant access.

The importable Python CLI accepts `--latest-only` and `--no-latest-only` on
`python -m dreamlake.cli artifact push`. Omitting both preserves the existing
policy. For an existing artifact without an upload, use the SDK method above or
standalone CLI `dreamlake artifact share latest-only report on` (0.110.1+).
After an uncertain write, call `get` to reconcile before retrying.

## Change an artifact title or URL slug

```python
client.artifacts.set_title("my-team", "report", "Robot training report")
client.artifacts.rename("my-team", "report", "training-report")
assert client.artifacts.get("my-team", "report")["resourceId"] == (
    client.artifacts.get("my-team", "training-report")["resourceId"]
)
```

`set_title` resolves the artifact and sends a title-only edit guarded by the
catalog ID. `rename` reads the current URL revision and submits one guarded
write. To keep the revision observed when opening an editor, call
`rename_slug` with `expected_resource_id`, `expected_slug`, and
`expected_revision` from that snapshot. `ArtifactError` exposes the HTTP status
and server error code. Read back the catalog before retrying a conflict or
uncertain write.
