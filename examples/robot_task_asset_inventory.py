"""Read-only asset inventory (and optional verified materialization) from ONE bundle's search index.

    python examples/robot_task_asset_inventory.py fortyfive/simready \
        --need "bin=storage bin" --need "item=small cardboard box" [--version 7]

Add ``--materialize ./work`` (with optional ``--lazy``) to pull the top pinned
hit for each role via the standalone DreamLake CLI (``dl bundle pull``) and
verify that the materialized version and ``effectiveHash`` match the search hit.

Prints JSON for a planner or a model. Each candidate carries its pinned
reference, content identity (``effectiveHash``), the physical evidence the
index recorded and the facts it did NOT establish. Without ``--materialize``,
nothing is downloaded or written, and no suitability (gripper fit, bin
interior, articulation, controller) is judged.

Credentials: ``dl login``, ``python -m dreamlake login`` or DREAMLAKE_API_KEY; a public bundle needs none.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from dreamlake import AssetHit, BundleSearchError, DreamLakeClient

_PINNED_REF = re.compile(r"([^/@#\s]+)/([^/@#\s]+)@([1-9][0-9]*)#(\S.*)\Z")
_SAFE_ROLE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")


def inventory(bundles, namespace, bundle, needs, *, version=None, per_need=5, kind=None):
    """``needs`` maps a role in the task to a query. One indexed version for all roles."""
    roles, indexed, not_assessed = {}, None, []
    for role, query in needs.items():
        page = bundles.search(namespace, bundle, query, kind=kind, limit=per_need, version=version)
        # Pin every later role to the version the first one was answered from.
        version = page.indexed.version
        indexed = indexed or {"version": version, "latestVersion": page.latest_version, "stale": page.stale}
        result = page.to_agent_dict()
        not_assessed = result["notAssessed"]
        roles[role] = {"query": query, "total": result["total"], "notes": result["notes"],
                       "candidates": result["hits"]}
    return {"bundle": f"{namespace}/{bundle}", "indexed": indexed, "roles": roles,
            "notAssessed": not_assessed}


def _parse_pinned_ref(indexed_ref: Any) -> tuple[str, str, int, str]:
    if not isinstance(indexed_ref, str) or not indexed_ref:
        raise ValueError("cannot materialize unpinned hit: indexedRef is missing")
    match = _PINNED_REF.match(indexed_ref)
    if not match:
        raise ValueError(f"cannot materialize invalid pinned ref: {indexed_ref!r}")
    return match.group(1), match.group(2), int(match.group(3)), match.group(4)


def _safe_role_dir(root: Path, role: str) -> Path:
    if not isinstance(role, str) or role in (".", "..") or not _SAFE_ROLE.match(role):
        raise ValueError(f"unsafe role name for materialization directory: {role!r}")
    return root / role


def materialize_pinned(
    candidate: AssetHit | dict[str, Any],
    destination: str | Path,
    *,
    lazy: bool = False,
    force: bool = False,
    remote: str | None = None,
    token: str | None = None,
    cli: str | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Materialize one pinned search hit via ``dl bundle pull`` and verify its hash.

    Accepts either an :class:`AssetHit` or a candidate dict from
    ``to_agent_dict()``. Refuses unpinned hits (``indexedRef`` is None): it
    never falls back to ``ref`` or ``@latest``. Credentials are passed only via
    environment variables, never on command-line arguments.
    """
    if isinstance(candidate, AssetHit):
        indexed_ref = candidate.indexed_ref
        expected_hash = candidate.effective_hash
    elif isinstance(candidate, dict):
        indexed_ref = candidate.get("indexedRef")
        expected_hash = candidate.get("effectiveHash")
    else:
        raise TypeError("candidate must be an AssetHit or candidate dict")

    _, _, pinned_version, _ = _parse_pinned_ref(indexed_ref)
    binary = cli or shutil.which("dl") or shutil.which("dreamlake")
    if not binary:
        raise RuntimeError(
            "standalone DreamLake CLI (`dl`) not found on PATH; "
            "install with `curl -fsSL https://dl.dreamlake.ai/install.sh | bash`"
        )

    target = Path(destination)
    cmd = [binary, "bundle", "pull", indexed_ref, "-o", str(target), "--json"]
    if lazy:
        cmd.append("--lazy")
    if force:
        cmd.append("--force")

    env = os.environ.copy()
    if remote:
        env["DREAMLAKE_REMOTE"] = remote
    if token:
        env["DREAMLAKE_API_KEY"] = token

    proc = runner(cmd, env=env, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        if token:
            detail = detail.replace(token, "[redacted]")
        raise RuntimeError(f"dl bundle pull failed for {indexed_ref}: {detail}")

    try:
        pulled = json.loads(proc.stdout)
    except ValueError as error:
        raise RuntimeError(f"dl bundle pull returned non-JSON output for {indexed_ref}") from error
    if not isinstance(pulled, dict):
        raise RuntimeError(f"dl bundle pull returned unexpected JSON payload for {indexed_ref}")

    pulled_version = pulled.get("version")
    if pulled_version != pinned_version:
        raise RuntimeError(
            f"version mismatch for {indexed_ref}: expected {pinned_version}, materialized {pulled_version}"
        )
    pulled_hash = pulled.get("effectiveHash")
    if expected_hash is not None and pulled_hash != expected_hash:
        raise RuntimeError(
            f"effectiveHash mismatch for {indexed_ref}: search returned {expected_hash}, materialized {pulled_hash}"
        )

    return {
        "indexedRef": indexed_ref,
        "ref": pulled.get("ref"),
        "version": pulled_version,
        "effectiveHash": pulled_hash,
        "rootHash": pulled.get("rootHash"),
        "verifiedEffectiveHash": expected_hash is not None,
        "output": pulled.get("output", str(target)),
        "files": pulled.get("files"),
        "lazyFiles": pulled.get("lazyFiles"),
    }


def materialize_inventory(
    report: dict[str, Any],
    destination: str | Path,
    *,
    lazy: bool = False,
    force: bool = False,
    remote: str | None = None,
    token: str | None = None,
    cli: str | None = None,
    runner=subprocess.run,
) -> dict[str, dict[str, Any]]:
    """Materialize the top pinned candidate of each role into ``destination/<role>``."""
    root = Path(destination)
    materialized: dict[str, dict[str, Any]] = {}
    for role, data in report["roles"].items():
        target = _safe_role_dir(root, role)
        candidates = data.get("candidates") or []
        if not candidates:
            materialized[role] = {"status": "unfilled", "reason": "no_candidates"}
            continue
        result = materialize_pinned(
            candidates[0],
            target,
            lazy=lazy,
            force=force,
            remote=remote,
            token=token,
            cli=cli,
            runner=runner,
        )
        materialized[role] = {"status": "materialized", **result}
    return materialized


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("bundle", help="namespace/bundle")
    parser.add_argument("--need", action="append", required=True, metavar="ROLE=QUERY")
    parser.add_argument("--version", type=int, help="require the index of exactly this bundle version")
    parser.add_argument("--kind", choices=["robot", "part", "object", "scene"])
    parser.add_argument("--per-need", type=int, default=5)
    parser.add_argument(
        "--materialize",
        type=Path,
        metavar="DIR",
        help="pull the top pinned hit for each role into DIR/<role> via `dl bundle pull`",
    )
    parser.add_argument("--lazy", action="store_true", help="with --materialize, write manifests and index only")
    parser.add_argument("--force", action="store_true", help="with --materialize, allow non-empty role directories")
    args = parser.parse_args(argv)
    if (args.lazy or args.force) and args.materialize is None:
        parser.error("--lazy and --force require --materialize")
    namespace, _, name = args.bundle.partition("/")
    needs = dict(need.split("=", 1) for need in args.need if "=" in need)
    if not name or len(needs) != len(args.need):
        parser.error("use namespace/bundle and --need ROLE=QUERY")
    client = DreamLakeClient()
    try:
        report = inventory(client.bundles, namespace, name, needs,
                           version=args.version, per_need=args.per_need, kind=args.kind)
    except BundleSearchError as error:
        # 404: missing, hidden, or not readable with these credentials. 409: no index for this version.
        raise SystemExit(f"search refused: {error.code} (HTTP {error.status})")
    if args.materialize is not None:
        try:
            report["materialized"] = materialize_inventory(
                report,
                args.materialize,
                lazy=args.lazy,
                force=args.force,
                remote=client.dl_url,
                token=client._token,
            )
        except (RuntimeError, ValueError) as error:
            raise SystemExit(f"materialization refused: {error}")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
