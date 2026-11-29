"""Read-only asset inventory for a robot task, from ONE bundle's search index.

    python examples/robot_task_asset_inventory.py fortyfive/simready \
        --need "bin=storage bin" --need "item=small cardboard box" [--version 7]

Prints JSON for a planner or a model. Each candidate carries its pinned
reference, the physical evidence the index recorded and the facts it did NOT
establish. Nothing is downloaded, written, simulated or trained, and no
suitability (gripper fit, bin interior, articulation, controller) is judged.

Credentials: DREAMLAKE_API_KEY or `dreamlake login`; a public bundle needs none.
"""
import argparse
import json

from dreamlake import BundleSearchError, DreamLakeClient


def inventory(bundles, namespace, bundle, needs, *, version=None, per_need=5, kind=None):
    """``needs`` maps a role in the task to a query. One indexed version for all roles."""
    roles, indexed = {}, None
    for role, query in needs.items():
        page = bundles.search(namespace, bundle, query, kind=kind, limit=per_need, version=version)
        # Pin every later role to the version the first one was answered from.
        version = page.indexed.version
        indexed = indexed or {"version": version, "latestVersion": page.latest_version, "stale": page.stale}
        result = page.to_agent_dict()
        roles[role] = {"query": query, "total": result["total"], "notes": result["notes"],
                       "candidates": result["hits"]}
    return {"bundle": f"{namespace}/{bundle}", "indexed": indexed, "roles": roles,
            "notAssessed": result["notAssessed"] if roles else []}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("bundle", help="namespace/bundle")
    parser.add_argument("--need", action="append", required=True, metavar="ROLE=QUERY")
    parser.add_argument("--version", type=int, help="require the index of exactly this bundle version")
    parser.add_argument("--kind", choices=["robot", "part", "object", "scene"])
    parser.add_argument("--per-need", type=int, default=5)
    args = parser.parse_args(argv)
    namespace, _, name = args.bundle.partition("/")
    needs = dict(need.split("=", 1) for need in args.need if "=" in need)
    if not name or len(needs) != len(args.need):
        parser.error("use namespace/bundle and --need ROLE=QUERY")
    try:
        report = inventory(DreamLakeClient().bundles, namespace, name, needs,
                           version=args.version, per_need=args.per_need, kind=args.kind)
    except BundleSearchError as error:
        # 404: missing, hidden, or not readable with these credentials. 409: no index for this version.
        raise SystemExit(f"search refused: {error.code} (HTTP {error.status})")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
