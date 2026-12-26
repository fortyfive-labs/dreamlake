"""Login commands in Python, for when the ``dl`` command line is not installed."""

import argparse


def run(command: str, argv: list[str]) -> int:
    """Run ``login``, ``logout`` or ``profile`` with the arguments after its name."""
    from . import login, logout, profile

    module = {"login": login, "logout": logout, "profile": profile}[command]
    parser = argparse.ArgumentParser(prog=f"python -m dreamlake {command}", description=module.__doc__)
    module.add_arguments(parser)
    return module.main(parser.parse_args(argv))
