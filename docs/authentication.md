# Authentication profiles and default namespaces

## Log in

Do one of these:

- Run `dl login`. `dl` is the DreamLake command line. pip does not install it. Run
  `curl -fsSL https://dl.dreamlake.ai/install.sh | bash`.
- With only the Python package, run `python -m dreamlake login`. It runs `dl` if
  it finds it, and else logs in from Python.
- Set `DREAMLAKE_API_KEY` to an [API token](#api-tokens). It is used before any saved login.

`dl` and Python share one saved login. Log in, switch profiles or log out with
either one, and the other follows. `python -m dreamlake logout` and
`python -m dreamlake profile` work the same way.

The login is in `~/.dreamlake`: `auth.yml` has all saved profiles, and
`tokens.json` and `config.json` have the active token and server. With
`DREAMLAKE_CONFIG_DIR` set, Python uses that folder, but `dl` still uses
`~/.dreamlake`. `python -m dreamlake login` then logs in from Python, for that folder only.

Before 0.70.11, a Python login could be stored in the system keyring or in an
encrypted file, where `dl` does not see it. Python still reads such a login
until you log in or out again. Log in once more to share it with `dl`.

### Optional session collection

Login alone never authorizes conversation uploads. Initial
[Session Sync setup](https://cli.dreamlake.ai/session-sync#authorize-a-source)
uses the personal CLI login and creates a separate scoped credential.
A Python API token cannot approve collection. If you use a Python-only
configuration directory, check the active `dl` account before setup.
Disable and verify the source to revoke background access. Signing out of
the SDK alone leaves that credential active.

### Another server

The saved login goes only to the server it was saved for. If `DREAMLAKE_REMOTE`,
`DreamLakeClient(dl_url=...)` or `RemoteClient(...)` names another one, Python raises
`dreamlake.auth.OtherServerLogin`, a `NotAuthenticatedError`, and sends nothing. Give a token
of that server:

```python
client = DreamLakeClient(dl_url="https://api.example.com", token=its_token)
```

Or set `DREAMLAKE_API_KEY` to it, or log in there with
`dl login --env <name> --url https://api.example.com`. Setting `DREAMLAKE_REMOTE` to the
login's own server changes nothing. Added in 0.73.0.

If an API call answers 401, the login has expired or was refused: log in again.

## API tokens

An API token is a named key that expires and that you can revoke. Use it on a machine
without your login. Added in 0.71.0.

```python
from dreamlake import DreamLakeClient

client = DreamLakeClient()
key = client.tokens.create("lab-server", bundles=["my-team/robot-tasks"], dash=["my-team/runs"])
print(key.token)                       # shown only this once
client.tokens.list()                   # records, never the secrets
client.tokens.revoke(key.record["id"])
```

- `bundles` can be read. `dash` projects can be read and written, `dash_read` projects only read.
- `full=True`, instead of a list, allows nearly everything you may do. It does not allow
  managing tokens, your account, billing, or reading Vault secrets.
- A token lasts 90 days. Change it with `expires_in_days`, at most 366.
- It never allows more than you may do yourself at that moment.
- Only your own login can create, list or revoke tokens. A token cannot.

Set it as `DREAMLAKE_API_KEY` and everything here works, including `dreamlake.dash`. If the token
does not cover something, the server answers 403 with code `token_scope`.

A GitHub Actions job needs no stored key: see [Log in from a GitHub job](cicd.md#log-in-from-a-github-job).

## Access rules

Every member of an organization may add hosts, launch machines, and change and run CI/CD. An
owner can narrow this with a rule for the whole organization, for one provider, or for one
GitHub repository. Rules apply to everybody, owners too, and to API tokens and trusted
repositories, which act as a person. Added in 0.72.0.

```python
client.access_rules.set("my-team", "hosts.add", allow_teams=["robotics"])
client.access_rules.set("my-team", "machines.launch", provider="gcp-main", deny_users=["alice@example.com"])
client.access_rules.set("my-team", "cicd.run", repo="my-team/sim", allow_teams=["robotics"])
client.access_rules.list("my-team")                    # any member
client.access_rules.remove("my-team", "hosts.add")
```

- `hosts.add` covers enrolling a host, and launching a machine that registers itself as a host.
  `machines.launch` covers launching, starting, stopping and rebooting on a provider.
- `cicd.change` covers GitHub connections, runner pools, DreamLake GPU and trusted
  repositories. `cicd.run` covers starting a workflow, cancelling a run, and logging in from a
  trusted repository. Rules do not stop jobs that GitHub starts, such as on a push.
- With `allow_teams` only these teams may. `deny_users` and `deny_teams` may not.
- `set` replaces the whole rule and returns `{"rule", "previous"}`.
- A rule for one `provider` or `repo` replaces the organization's rule there. Without teams or
  people, it lets every member in.
- `repo` finds a repository that the organization's GitHub App or a trust reaches. For another
  one, give its number.
- Only an owner sets or removes a rule, with their own login: an API token cannot.

If a rule stops you, the call raises its usual error (`HostAuthorizationError`,
`ProviderAuthorizationError`, `CicdError`) with `code` `access_rule` and the server's sentence, for example
"Only the team robotics may launch machines on gcp-main."

## Profiles

A profile selects your account and server. A namespace selects the workspace
used by resource paths without an explicit namespace. You can use `my-team`
and `acme-robotics` with one account if that account belongs to both
organizations. Selecting a namespace never grants membership or switches identity.

Python shares profiles with `dl`:

```python
from dreamlake.auth import Auth

auth = Auth()
auth.profiles()                 # Safe metadata; no tokens
auth.status(verify=True)        # Verify identity with the server
auth.switch("work")             # Select a previously saved profile
auth.namespaces()               # Personal namespace + organization memberships
auth.set_default_namespace("my-team")
auth.set_default_namespace("acme-robotics")
auth.clear_default_namespace()  # Return to personal namespace fallback
```

`Auth.login(token, profile="work", server="https://api.dreamlake.ai")` verifies
the token before saving it. Pass `activate=False` to save an inactive profile.
`environment="prod"` or `environment="staging"` selects the built-in deployment
and its authentication provider. An explicit `server=` takes precedence; custom
environment labels require `server=`. The default profile name is `prod`. `Auth.refresh(token=...)`
replaces the current profile's credentials. To reauthorize through the existing
device flow, supply `on_device_code=callback`; the callback receives a
`DeviceFlowResponse` containing the verification URL and user code. For example:

```python
import webbrowser

auth.refresh(on_device_code=lambda code: webbrowser.open(code.verification_uri_complete))
```

There is no refresh-token grant or arbitrary scope escalation. `auth.token()`
explicitly returns the active token; avoid logging it. `auth.logout()` removes
local saved credentials, without revoking tokens on the server. Removing the
active profile selects the next saved profile; removing the last one clears the
local connection while preserving unrelated settings such as the device secret. Pass `profile=`
to `token`, `refresh`, `logout`, `namespaces`, `set_default_namespace`, or
`clear_default_namespace` to address a particular profile. `switch` requires a
saved profile name. `status(verify=False)` performs no server requests and returns `verified=False`;
`authenticated=True` then means a credential is present. Use `verify=True` to
verify it with the server. Profiles are active only when their server and token
match the effective connection; environment overrides are reported explicitly.

Defaults are verified against `/auth/me` and the server's organization
membership list before anything is saved. Failed checks leave the existing
default intact. Each profile retains its default when you switch away and back.
Refreshing the same personal identity on the same server preserves its default;
logging in as another personal identity clears it. Server authorization still
applies to every operation, including after membership changes.

SDK namespace precedence is explicit argument/path, then the selected repository
`.dreamrc` namespace, then the credential-bound global default, then the personal
namespace. A stored default is bound to both server URL and
token fingerprint, so overriding credentials or server cannot inherit another
account's default. `DreamLakeClient.resolve_namespace(namespace=None)` and
`RemoteClient.resolve_namespace()` use this policy. For identity inspection,
`get_auth_me()` / `get_me()` always return the authenticated account;
`RemoteClient.resolve_personal_namespace()` and
`dreamlake._session.get_personal_namespace()` ignore workspace defaults.

Profiles use `~/.dreamlake/auth.yml`; the active profile is projected into
`tokens.json` and `config.json`. Credential files use owner-only permissions.
The default projection contains the namespace, server, and token SHA-256, never
an extra copy of the token. `Auth(config_dir=...)` supports an isolated store;
`transport=` accepts a caller-owned synchronous httpx transport.

Saved global authentication and defaults cannot be changed while `DREAMLAKE_API_KEY`,
`DREAMLAKE_REMOTE`, or `DREAMLAKE_IDENTITY=machine` overrides are active. Machine
identity also ignores saved user namespace defaults. Explicit namespaces remain
available for per-call selection. These settings do not modify Git credentials.


## Repository namespaces (Python 0.58.0+)

A repository can select its workspace directly in `.dreamrc`:

```yaml
# Robotics project
namespace: acme-robotics
```

Only the top-level namespace is used for this selection. Credentials, server
URLs, and authentication profiles always come from the global login store or
explicit client/environment settings. A repository file cannot change them.

```python
from dreamlake.auth import Auth

auth = Auth(cwd="/path/to/repository")
auth.set_default_namespace("my-team", scope="global")
auth.set_default_namespace("acme-robotics", scope="local")
assert auth.get_namespace() == "acme-robotics"
assert auth.get_namespace(scope="global") == "my-team"
status = auth.status(verify=True)
# status["namespaceSource"] == "local"
# status["configFile"] is the actual .dreamrc path
# status["configScope"] == "local"
# status["profileDefaultNamespace"] == "my-team" (None without an explicit global default)
auth.clear_default_namespace(scope="local")  # Keeps the file; inherits global.
```

`scope="auto"` is the default. Discovery starts at `cwd` (the process working
directory by default) and walks upward to the nearest `.dreamrc`, checking the
Git root itself and stopping there. It stops before the home directory, which
is not a repository configuration source. A `.git` directory or worktree `.git`
file is a boundary. A nearer file takes precedence over any ancestor file.

With an existing file, auto reads its namespace and auto writes target that same
file. A file without a namespace inherits the global default when read, while
auto writes still target the file. Without a discovered file, auto reads and
writes use the global profile. `scope="global"` bypasses repository discovery
and parsing entirely, including an invalid repository file.

`scope="local"` reads require a discovered file. Local writes without one create
`.dreamrc` at the nearest Git root, or in `cwd` outside Git. Creating one at the
excluded home boundary is rejected. Reset removes only the namespace field and
preserves the file, so future auto reads inherit the global or personal default.
Invalid YAML, a non-mapping document, duplicate keys, and invalid namespace values
raise errors; they never silently fall back to a global namespace. The namespace
key and value must be literal: tags, anchors, or aliases on them are rejected.
A namespace present only through a YAML merge is not a local selection.

The parser keeps custom tags such as `!providers` inert. Editing preserves other
YAML values, comments, quotes, and anchors. YAML formatting may be normalized by
the round-trip writer. Edits refuse symbolic links and files changed during
selection; edit the symlink target explicitly or retry after a concurrent edit. Setting a namespace verifies membership first; rejection
leaves the file unchanged and does not create one. Reading an imported valid file
uses its namespace directly, without a separate approval or override store.
Local writes can use environment credentials for membership verification while
leaving the global credential store untouched.

`Auth(scope="local", cwd=...)` sets defaults for namespace operations. The
`status`, `namespaces`, `get_namespace`, `set_default_namespace`, and
`clear_default_namespace` methods accept per-call `scope` and `cwd` overrides.
`namespaces()` marks the effective namespace with `selected=True`. Login, token,
profile switching, refresh, and logout always operate on the global credential
store, independent of repository namespace scope. For SDK clients,
`resolve_namespace(namespace=None, *, scope="auto", cwd=None)` applies the same
precedence; `dreamlake._session.get_namespace` also accepts these scope options.
Explicit namespace arguments bypass repository configuration entirely.
