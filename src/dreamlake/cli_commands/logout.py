"""Log out of the active login, or of one saved profile."""

from dreamlake.auth import Auth


def add_arguments(parser):
    parser.add_argument("--profile", "--env", dest="profile", help="saved profile to remove (default: the active one)")


def main(args) -> int:
    auth = Auth()
    try:
        auth.logout(args.profile)
        active = next((row["profile"] for row in auth.profiles() if row["active"]), None)
    except Exception as e:
        print(f"✗ Logout failed: {e}")
        return 1
    print("✓ Logged out." + (f" The active profile is now '{active}'." if active else ""))
    return 0
