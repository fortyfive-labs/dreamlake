"""Show the account of the active login."""

import time

from dreamlake import _session
from dreamlake.auth.constants import LOGIN_HELP
from dreamlake.auth.server import OtherServerLogin
from dreamlake.auth.token_storage import decode_jwt_payload


def add_arguments(parser):
    parser.add_argument("--url", help="DreamLake server URL")


def _fetch_server_profile(token: str, server_url: str) -> tuple[int | None, dict | None]:
    """The status and body of GET /auth/me. The status is None if the server did not answer."""
    try:
        import httpx
        resp = httpx.get(
            f"{server_url.rstrip('/')}/auth/me",
            headers={"Authorization": f"Bearer {token}"},
            timeout=5.0,
        )
        return resp.status_code, resp.json() if resp.status_code == 200 else None
    except Exception:
        return None, None


def _print_profile(data: dict, console=None) -> None:
    """Render profile data."""
    fields = ("id", "sub", "username", "name", "email", "email_verified", "picture")

    if console:
        from rich.table import Table
        table = Table(show_header=False, box=None, padding=(0, 2))
        table.add_column("Field", style="bold cyan")
        table.add_column("Value")
        for field in fields:
            value = data.get(field)
            if value is not None:
                table.add_row(field, str(value))
        ns = data.get("namespace")
        if ns:
            table.add_row("namespace", f"{ns['slug']}  [dim](id: {ns['id']})[/dim]")
        created = data.get("createdAt")
        if created:
            table.add_row("member since", str(created)[:10])
        console.print("\n[bold]Current DreamLake user[/bold]")
        console.print(table)
        console.print()
    else:
        for field in fields:
            value = data.get(field)
            if value is not None:
                print(f"{field}: {value}")
        ns = data.get("namespace")
        if ns:
            print(f"namespace: {ns['slug']} (id: {ns['id']})")
        created = data.get("createdAt")
        if created:
            print(f"member since: {str(created)[:10]}")


def main(args) -> int:
    try:
        from rich.console import Console
        console = Console()
    except ImportError:
        console = None

    server = args.url or _session.remote_url()
    try:
        token = _session.get_token_or_none(server)
    except OtherServerLogin as error:
        print(error)
        return 1
    if not token:
        print(f"Not logged in. {LOGIN_HELP}")
        return 1

    status, server_data = _fetch_server_profile(token, server)
    if server_data:
        _print_profile(server_data, console)
        return 0
    if status == 401:
        print(f"The login has expired or was refused. {LOGIN_HELP}")
        return 1
    if token.startswith(_session.API_TOKEN_PREFIX):
        # An API token holds no account details, so there is nothing to show without the server.
        print("Could not read the account from the server" + (f" (HTTP {status})." if status else ": it did not answer."))
        return 1
    # Fall through to local JWT decode if server unreachable
    if console:
        console.print("[yellow]Warning: could not reach server, showing local token info.[/yellow]")
    else:
        print("Warning: could not reach server, showing local token info.")

    # Fallback: decode JWT locally
    payload = decode_jwt_payload(token)
    if not payload:
        print("Failed to decode token. Please log in again.")
        return 1

    exp = payload.get("exp")
    expired = exp and exp < time.time()

    if console:
        from rich.table import Table
        table = Table(show_header=False, box=None, padding=(0, 2))
        table.add_column("Field", style="bold cyan")
        table.add_column("Value")
        for field in ("sub", "username", "name", "email", "email_verified", "picture"):
            value = payload.get(field)
            if value is not None:
                table.add_row(field, str(value))
        if exp:
            from datetime import datetime
            exp_str = datetime.fromtimestamp(exp).strftime("%Y-%m-%d %H:%M:%S")
            label = "[red]expires[/red]" if expired else "expires"
            table.add_row(label, exp_str + (" [red](EXPIRED)[/red]" if expired else ""))
        else:
            table.add_row("expires", "never (long-lived token)")
        console.print("\n[bold]Current DreamLake user[/bold]")
        console.print(table)
        console.print()
    else:
        for field in ("sub", "username", "name", "email", "email_verified", "picture"):
            value = payload.get(field)
            if value is not None:
                print(f"{field}: {value}")
        if exp:
            from datetime import datetime
            exp_str = datetime.fromtimestamp(exp).strftime("%Y-%m-%d %H:%M:%S")
            print(f"expires: {exp_str}" + (" (EXPIRED)" if expired else ""))
        else:
            print("expires: never (long-lived token)")

    return 0
