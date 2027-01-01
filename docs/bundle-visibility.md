# Who can open a bundle or an entry

```python
from dreamlake import DreamLakeClient

bundles = DreamLakeClient().bundles

access = bundles.visibility("example", "piles")
print(access.visibility, access.entries)

# The whole bundle.
bundles.set_visibility("example", "piles", "unlisted")

# One entry, further than its bundle.
bundles.set_entry_visibility("example", "piles", {"pile-1": "public"})

# Undo it.
bundles.set_entry_visibility("example", "piles", {"pile-1": None})
```

| Setting | Who can open it |
|---|---|
| `"public"` | Anyone, and it appears in search |
| `"unlisted"` | Anyone who has the address |
| `"private"` | Members of the namespace |

Any member of the namespace can change these settings. They apply to all versions.

## Open single entries

The more open of the bundle's and the entry's setting applies. For example, set one of
100 piles in a private bundle to `"public"`: that one opens, and the other 99 stay private.

- An entry cannot be hidden in an open bundle. Put secret entries in a private bundle.
- Opening a bundle opens everything in it.
- The bundle's own value, or `None`, removes an entry's setting. `access.own` lists the
  entries that have one, also those that are left only in older versions.
- An open entry gives out every file in its `uses` list, also files that other entries
  use, such as a towel that 100 piles share. Older versions of the entry open too.
  This API does not ask first, so look at the files before you open an entry:

```python
opens = bundles.entry_files("example", "piles", ["pile-1"])
print(opens.files)        # in the latest version
print(opens.older_files)  # only in older versions
```

Without names, `entry_files` covers every entry that is still private and lists files. The
command `dl bundle visibility` shows the same files and asks.

A limited API token does not get the settings of the entries. `access.entries` then says
`"unknown"` for entries that may be more open than their bundle.

## Errors

`BundleVisibilityError` has a stable `code` and the HTTP `status`.

| Code | Meaning |
|---|---|
| `entry_less_open_than_bundle` | The bundle is already more open than the value you chose |
| `entry_lists_no_files` | The entries that the message names have no `uses` list, so others would get none of their files |
| `bundle_changed` | Someone changed the bundle at the same time. Call again |
| `entry_settings_not_saved` | The server does not support entry settings yet |
| `not_found` | The bundle does not exist, or you cannot read it |

Large settings are sent in parts of 500 entries. If a later part fails, `changed`
lists the entries that were saved. Call again with the same settings to finish.
A wrong entry name or setting raises `ValueError` before anything changes.
