# Who can open a bundle or an entry

```python
from dreamlake import DreamLakeClient

bundles = DreamLakeClient().bundles

access = bundles.visibility("example", "piles")
print(access.visibility, access.entries)

# The whole bundle.
bundles.set_visibility("example", "piles", "unlisted")

# Every entry on its own.
access = bundles.set_entry_visibility("example", "piles", dict.fromkeys(access.entries, "unlisted"))
for warning in access.warnings:
    print(warning)
```

| Setting | Who can open it |
|---|---|
| `"public"` | Anyone, and it appears in search |
| `"unlisted"` | Anyone who has the address |
| `"private"` | Members of the namespace |

Any member of the namespace can change these settings. They apply to all versions.

## Settings for single entries

At first, every entry follows its bundle. The first `set_entry_visibility` call
changes that:

- Every entry you do not name becomes private. Entries added later start private too.
- This cannot be undone. You can change each setting, but the entries never follow
  the bundle again, and the bundle can no longer have a guest link.
- `set_visibility` then changes only the bundle's overview.

A file that a private entry uses stays closed for other people, even when an open
entry lists it too. For example, 100 piles share one towel file. If all 100 are
unlisted, each opens with the towel. If one is private, the others open without it.
`access.warnings` tells you when this happens. The server sends the first 100
warnings; `access.warning_count` is the full number.

## Errors

`BundleVisibilityError` has a stable `code` and the HTTP `status`.

| Code | Meaning |
|---|---|
| `revoke_bundle_link_first` | The bundle has a guest link, which opens everything. Pass `revoke_guest_link=True` to end it. |
| `entry_settings_not_saved` | The server does not support entry settings yet |
| `not_found` | The bundle does not exist, or you cannot read it |

Large settings are sent in parts of 500 entries. If a later part fails, `changed`
lists the entries that were saved. Call again with the same settings to finish.
A wrong entry name or setting raises `ValueError` before anything changes.
