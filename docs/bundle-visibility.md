# Who can open a bundle or an entry

```python
from dreamlake import DreamLakeClient

bundles = DreamLakeClient().bundles

access = bundles.visibility("example", "piles")
print(access.visibility, access.entries)

# The whole bundle.
bundles.set_visibility("example", "piles", "unlisted")

# One entry. The others stay the same as the bundle.
access = bundles.set_entry_visibility("example", "piles", {"pile-1": "public"})
for warning in access.warnings:
    print(warning)

# Make it the same as the bundle again.
bundles.set_entry_visibility("example", "piles", {"pile-1": None})
```

| Setting | Who can open it |
|---|---|
| `"public"` | Anyone, and it appears in search |
| `"unlisted"` | Anyone who has the address |
| `"private"` | Members of the namespace |
| `None`, for an entry | Whoever can open the bundle. This is the default |

Any member of the namespace can change these settings. They apply to all versions.

## Settings for single entries

An entry is the same as its bundle until you give it its own setting. `access.own`
lists the entries that have one.

- Set one of 100 unlisted piles to `"public"`, and the other 99 stay unlisted. A pile
  you add later is unlisted too.
- `set_visibility` changes every entry without its own setting. Opening a private bundle
  opens them all, so look at `access.own` first.
- While any entry has its own setting, other people open the entries one by one, and the
  bundle can't have a guest link. Both come back when `access.own` is empty:
  `set_entry_visibility("example", "piles", dict.fromkeys(access.own))`.
- Settings belong to the entry name. If a new version takes a private entry away, its
  new entries start private, because one may be the same entry renamed.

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
