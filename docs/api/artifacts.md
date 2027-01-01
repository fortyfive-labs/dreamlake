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

## Let readers use private bundles

A page can list entries of private bundles. Sharing the page does not share those
bundles: choose who may read them.

```python
client.artifacts.grant_bundle_access("my-team", "pile-viewer", user="alice")
client.artifacts.grant_bundle_access("my-team", "pile-viewer", team="my-org/labelers",
                                     bundles={"piles": ["pile-1", "pile-2"], "cart": None})

access = client.artifacts.bundle_access("my-team", "pile-viewer")
for grant in access["grants"]:
    print(grant["id"], grant["bundle"], grant["entries"], grant["active"])
client.artifacts.revoke_bundle_access("my-team", "pile-viewer", access["grants"][0]["id"])
```

`bundles` maps the alias a page uses to entry names, or to `None` for all entries it
lists. Without `bundles`, the grant covers every private bundle of the page. Granting
again replaces the entries of that bundle for that person or team. Pass `version=2` to
`grant_bundle_access` or `bundle_access` to use the bundles version 2 lists instead of the
latest.

An entry that declares no `uses` opens every file of its bundle; `wholeBundle` in each
listed bundle names those entries. A grant also works in older versions that list the same
entries: `active` is true while any version gives access, `inVersion` while this one does.

A grant works only through that artifact, and the reader still needs access to the
artifact itself. You must administer the artifact and be a member of the namespace that
owns the bundle. After a revoke, links already given out work for up to 15 minutes.

`ArtifactError.code` is stable, for example `USER_NOT_FOUND`, `TEAM_NOT_FOUND`,
`BUNDLE_NOT_LISTED`, `ENTRY_NOT_LISTED`, `BUNDLE_MEMBER_REQUIRED` or
`BUNDLE_GRANT_FORBIDDEN`; `str(error)` is a sentence to show.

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
