"""Log in through the browser. The login is saved where `dl` and the SDK read it."""

import os
import webbrowser
from pathlib import Path

from dreamlake.auth import Auth
from dreamlake.auth.device_flow import DeviceFlowClient
from dreamlake.auth.device_secret import get_or_create_device_secret
from dreamlake.auth.exceptions import (
    AuthorizationDeniedError,
    DeviceCodeExpiredError,
    TokenExchangeError,
)
from dreamlake.auth.profiles import BUILTIN_ENVIRONMENTS
from dreamlake.config import Config


def add_arguments(parser):
    # The options of `dl login`, so that the same line works with and without `dl`.
    parser.add_argument("--profile", help="save this account as a named profile")
    parser.add_argument("--env", help="prod, staging or a custom name (default: the active one, else prod)")
    parser.add_argument("--url", help="DreamLake server URL, for a custom environment")
    parser.add_argument("--auth", help="sign-in server URL, for a custom environment")
    parser.add_argument("--token", help="save this token and skip the browser")
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser")
    parser.add_argument("--no-nymph", action="store_true", help="accepted for `dl`; does nothing here")


def _target(auth: Auth, args) -> dict:
    """Which profile, server and sign-in server to use, by the rules of `dl login`."""
    store = auth._store()
    name = args.profile or args.env or store.get("current") or "prod"
    old = store["envs"].get(name, {})
    environment = args.env or old.get("environment") or (name if name in BUILTIN_ENVIRONMENTS else "prod")
    builtin = BUILTIN_ENVIRONMENTS.get(environment, {})
    # A named --env means that deployment. Without it, a saved profile keeps its server.
    first, second = (builtin, old) if args.env else (old, builtin)
    server = args.url or first.get("server") or second.get("server")
    if not server:
        raise ValueError(f"Unknown environment '{environment}'. Use prod or staging, or add --url.")
    return {"profile": name, "environment": environment, "server": server.rstrip("/"),
            "auth_url": args.auth or os.environ.get("VUER_AUTH_URL") or first.get("auth") or second.get("auth")}


def _generate_qr_code_ascii(url: str) -> str:
    try:
        import qrcode
        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.make(fit=True)
        lines = []
        for row in qr.get_matrix():
            lines.append("".join("██" if cell else "  " for cell in row))
        return "\n".join(lines)
    except ImportError:
        return "[QR code unavailable — install qrcode: pip install qrcode]"
    except Exception:
        return "[QR code generation failed]"


def main(args) -> int:
    try:
        from rich.console import Console
        from rich.markup import escape
        from rich.panel import Panel
        from rich.progress import Progress, SpinnerColumn, TextColumn
    except ImportError:
        print("Error: 'rich' is required for login. Install it with: pip install rich")
        return 1

    console = Console()

    auth = Auth()

    try:
        auth._guard()
        target = _target(auth, args)
        console.print(f"Logging in to {target['server']} as profile '{target['profile']}'", highlight=False)
        if args.token:
            return _save(auth, args.token, target, console)

        console.print("[bold]Initializing device authorization...[/bold]\n")
        client = DeviceFlowClient(
            device_secret=get_or_create_device_secret(Config(auth.config_dir)),
            dreamlake_server_url=target["server"],
            auth_url=target["auth_url"],
        )

        flow = client.start_device_flow()
        qr_code = _generate_qr_code_ascii(flow.verification_uri_complete)

        panel_content = (
            f"[bold cyan]1. Visit this URL:[/bold cyan]\n\n"
            f"   {flow.verification_uri}\n\n"
            f"[bold cyan]2. Enter this code:[/bold cyan]\n\n"
            f"   [bold green]{flow.user_code}[/bold green]\n\n"
        )
        if "unavailable" not in qr_code and "failed" not in qr_code:
            panel_content += f"[bold cyan]Or scan QR code:[/bold cyan]\n\n{qr_code}\n\n"
        panel_content += f"[dim]Code expires in {flow.expires_in // 60} minutes[/dim]"

        console.print(
            Panel(
                panel_content,
                title="[bold blue]DEVICE AUTHORIZATION REQUIRED[/bold blue]",
                border_style="blue",
                expand=False,
            )
        )
        console.print()

        if not args.no_browser:
            try:
                webbrowser.open(flow.verification_uri_complete)
                console.print("[dim]✓ Opened browser automatically[/dim]\n")
            except Exception:
                pass

        console.print("[bold]Waiting for authorization...[/bold]")

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
            transient=True,
        ) as progress:
            task = progress.add_task("Polling", total=None)

            def update_progress(elapsed: int):
                progress.update(task, description=f"Waiting ({elapsed}s)")

            try:
                vuer_auth_token = client.poll_for_token(
                    max_attempts=120, progress_callback=update_progress
                )
            except DeviceCodeExpiredError:
                console.print(
                    "\n[red]✗ Device code expired[/red]\n\n"
                    "Please log in again."
                )
                return 1
            except AuthorizationDeniedError:
                console.print(
                    "\n[red]✗ Authorization denied[/red]\n\n"
                    "Please log in again."
                )
                return 1
            except TimeoutError:
                console.print(
                    "\n[red]✗ Authorization timed out[/red]\n\n"
                    "Please log in again."
                )
                return 1

        console.print("[green]✓ Authorization successful![/green]\n")
        console.print("[bold]Exchanging token with DreamLake server...[/bold]")

        try:
            dreamlake_token = client.exchange_token(vuer_auth_token)
        except TokenExchangeError as e:
            console.print(f"\n[red]✗ Token exchange failed:[/red] {e}\n")
            return 1

        return _save(auth, dreamlake_token, target, console)

    except KeyboardInterrupt:
        console.print("\n\n[yellow]Login cancelled.[/yellow]")
        return 1
    except Exception as e:
        console.print(f"\n[red]✗ Login failed:[/red] {escape(str(e))}")
        return 1


def _save(auth: Auth, token: str, target: dict, console) -> int:
    saved = auth.login(token, **target)
    console.print(f"[green]✓ Logged in as {saved['account']}[/green]")
    console.print(f"Saved in {auth.config_dir}, where `dl` and the Python SDK read it."
                  if auth.config_dir == Path.home() / ".dreamlake" else f"Saved in {auth.config_dir}.", highlight=False)
    return 0
