# Provider registrations

Use `client.providers` to store provider configuration and associate your Slurm enrollment. This API requires a server with [workspace PR #321](https://github.com/dreamlake-ai/dreamlake-workspace/pull/321) and was added in Python package 0.11.0. The corresponding CLI commands are in 0.14.0.

## Inspect live queues

Install `dreamlake>=0.85.1` and sign in with `dl login` or
`python -m dreamlake login`. Save the example and run
`python inspect_queues.py team` with your namespace. To inspect one connection,
pass its slug or ID as a second argument.

```python
# inspect_queues.py
from argparse import ArgumentParser

from dreamlake import DreamLakeClient

parser = ArgumentParser()
parser.add_argument("namespace")
parser.add_argument("connection", nargs="?")
parser.add_argument("--team", action="store_true")
args = parser.parse_args()
client = DreamLakeClient()
ns, conn = args.namespace, args.connection

for mount in client.queues.connections(ns):
    print(mount["slug"], mount["id"], mount["status"])
for provider in client.providers.list(ns)["providers"]:
    print(provider["name"], provider["id"], provider["kind"])

for group in client.queues.list(ns, conn):
    print(group["connection"])
    if "error" in group:
        print(group["error"])
        continue
    for queue in group["queues"]:
        print(queue["name"], queue["state"], queue.get("providerRef"))

for group in client.queues.workers(ns, conn):
    if "error" in group:
        print(group["connection"], group["error"])
        continue
    for worker in group["workers"]:
        if worker.get("compute_node") and worker.get("claimJobs") and worker["state"] == "active":
            sandbox = worker.get("sandbox") or {}
            print(group["connection"], worker["id"], sandbox.get("queue"), sandbox.get("free"))

scope = "team" if args.team else "mine"
for group in client.queues.jobs(ns, conn, limit=10, scope=scope):
    if "error" in group:
        print(group["connection"], group["error"])
        continue
    page = group["jobs"]
    for job in page if isinstance(page, list) else page["invocations"]:
        print(group["connection"], job["id"], job["queueName"], job["state"])
```

The script lists connections and provider declarations, then reads queues,
worker capacity and recent jobs. Each call reads fresh data without changing
the selected connection or launching work. A query across connections keeps
errors in their own groups. A named connection raises its errors directly.

Job limits and offsets apply to each connection. Personal jobs require a
server that confirms the ownership filter. Only add `--team` to include all
jobs you can access. Team scope accepts legacy job listings.

Two connections can point to the same `default` queue. Membership counts
include offline registrations. Check worker freshness and free capacity for
each job's requirements. A missing `providerRef` leaves the provider unconfirmed.

## Check waiting jobs and free resources

Install `uv add "dreamlake>=0.85.2"` and sign in with `dl login`. Run
`python capacity.py team production` with your namespace and connection.
Add a queue name as the last argument to inspect a different queue.

```python
# capacity.py
from argparse import ArgumentParser

from dreamlake import DreamLakeClient

parser = ArgumentParser()
parser.add_argument("namespace")
parser.add_argument("connection")
parser.add_argument("queue", nargs="?", default="default")
args = parser.parse_args()
queues = DreamLakeClient().queues
stats = queues.stats(args.namespace, args.connection, args.queue)[0]["stats"]
print("Waiting across all submitters:", stats["pending_invocations"])

for worker in queues.workers(args.namespace, args.connection)[0]["workers"]:
    sandbox = worker.get("sandbox") or {}
    if not (worker["state"] == "active" and worker.get("compute_node")
            and worker.get("claimJobs") and sandbox.get("queue") == args.queue):
        continue
    free = sandbox.get("free") or {}
    if not all(k in free for k in ("cpu_milli", "memory_mb", "gpu_count")):
        print(worker["id"], "capacity unknown")
        continue
    cpu, ram, gpu = free["cpu_milli"] / 1000, free["memory_mb"], free["gpu_count"]
    print(worker["id"], cpu, "CPUs,", ram, "MB RAM,", gpu, "GPUs free")
    if cpu >= 1 and ram >= 4096 and gpu >= 1:
        print("  Candidate for 1 CPU, 4096 MB RAM and 1 GPU")
```

The server counts waiting jobs across the queue, independent of your jobs
page and visibility filter. Two connections can point to the same queue.
Compare each worker separately. Capacity can change before scheduling, and
the runtime, GPU type and queue rules can narrow the candidates.

## Request a GPU

Install `uv add dreamlake-lakeshore` and configure your target connection.
Save this function in your project. Running `python gpu_task.py` submits a
real job to the selected connection and requires a GPU runtime with PyTorch.

```python
# gpu_task.py
import dreamlake.lakeshore as dls


@dls.udf(queue="default", config=dls.RunConfig(resources={"gpu": 1}))
def device_name():
    import torch

    return torch.cuda.get_device_name(0)


if __name__ == "__main__":
    print(device_name.remote())
```

## Register and associate

Replace the namespace, cluster, partition and paths with your values. Credential references name Vault entries; do not include credential contents in declarations.

```python
from dreamlake import DreamLakeClient

client = DreamLakeClient()
declaration = {
    "version": 1,
    "name": "research-slurm",
    "kind": "slurm-ssh",
    "config": {
        "cluster": "research",
        "partitions": ["cpu"],
        "credentialRef": {"namespace": "team", "entryName": "research-ssh"},
    },
}
registration = client.providers.register(
    "team", declaration=declaration, request_id="research-register-001"
)
provider_id = registration["resource"]["id"]
association = client.providers.associate(
    "team", provider_id,
    request_id="research-associate-001",
    association={
        "providerRevision": registration["resource"]["revision"],
        "enrollmentId": "0123456789abcdef01234567",  # Your enrollment ID.
        "runner": {
            "kind": "slurm",
            "partition": "cpu",
            "staging": {
                "submissionRoot": "/export/work/alice",
                "computeRoot": "/work/alice",
            },
            "environment": {
                "uvExecutable": "/opt/tools/uv",
                "pythonExecutable": "/usr/bin/python3",
            },
        },
    },
)
status = client.providers.status("team", provider_id)
```

The enrollment must belong to you in the same namespace. Use the shared directory's submission-host path for `submissionRoot` and its compute-node path for `computeRoot`. Executable paths must be valid on compute nodes. The partition and optional account must be permitted by the provider declaration.

Registration stores metadata; it does not test connectivity, provision machines or submit jobs. Status reports `not_checked`. Kubernetes declarations are accepted, but Kubernetes runner associations are not yet supported.

```python
providers = client.providers.list("team", page=1, page_size=50)
provider = client.providers.get("team", "research-slurm")  # Name or ID.
```

## Recover a missing response

Choose and retain a request ID before each write. If the connection fails, look up the receipt with that ID:

```python
receipt = client.providers.operations.find("team", "research-register-001")
same_receipt = client.providers.operations.get("team", receipt["operationId"])
```

If no receipt exists, repeat the original call with the same payload and request ID. A repeated write returns the original receipt; a changed payload with that ID raises `ProviderConflictError`. There are no automatic write retries. Receipts are historical snapshots visible to their creating user; read current state with `status`.

Errors from `dreamlake.api.providers` include `ProviderAuthorizationError`, `ProviderConflictError`, `ProviderNotFound`, and their base `ProviderError`. API and transport failures carry `request_id`; HTTP failures also carry `status` and, when recognized, `code`. Server error text is not included.

## Retire configuration

Pass the current revision of the association or provider being retired:

```python
client.providers.retire(
    "team", provider_id,
    association_id=association["resource"]["id"],
    revision=association["resource"]["revision"],
    request_id="research-association-retire-001",
)
client.providers.retire(
    "team", provider_id, revision=registration["resource"]["revision"],
    request_id="research-provider-retire-001",
)
```

Retirement changes metadata. It does not stop jobs, remove hosts or delete Vault entries. Retire associations separately when you want their records marked retired. Editing declarations and upgrading legacy provider records are not yet supported.

## Provider checks and placed runs (unreleased)

Requires the server API in [workspace PR #389](https://github.com/dreamlake-ai/dreamlake-workspace/pull/389)
and a tracked Slurm worker. These client additions are not released yet.

```python
provider_id = "aaaaaaaaaaaaaaaaaaaaaaaa"  # Replace with your provider ID.
association_id = "bbbbbbbbbbbbbbbbbbbbbbbb"  # Your owned association.
probe = client.providers.check(
    "team", provider_id, association_id=association_id,
    association_revision=1, request_id="probe-001",
)
client.runs.wait("team", probe["id"])
status = client.providers.status("team", provider_id)
# Inspect this association's readiness before submitting.
run = client.runs.submit(
    "team/lab/host", kind="uv-run", argv=["train.py"], include=["train.py"],
    request_id="train-001",
    placement={"providerId": provider_id, "associationId": association_id,
               "associationRevision": 1},
    resources={"cpus": 4, "memoryMib": 8192, "gpus": 0},
)
```

A check explicitly consumes a small Slurm allocation (1 CPU, 512 MiB, no GPU,
120-second CP timeout). `runs.status`, `runs.logs`, `runs.wait` and `runs.cancel`
operate on its returned run ID. Waiting does not imply success; inspect the returned
status. Readiness must be successful, current and from the same association/worker.
It expires after 15 minutes and proves submission/environment access, not capacity
or GPU isolation. A new check supersedes previous evidence.

After a lost response, repeat identical input with the same request ID. Provider
checks use run receipts, not provider-operation receipts. There are no automatic
write retries. Resources are optional and default to 1 CPU, 512 MiB and zero GPUs;
resource fields require placement, and placement supports `uv-run` only. Changed
resource values under an accepted request ID conflict. Paired real-server and
live-worker acceptance remain open.
