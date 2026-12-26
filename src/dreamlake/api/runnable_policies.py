"""Types for immutable owner target/input metadata, not execution grants."""
from __future__ import annotations

from typing import Literal, NotRequired, TypedDict


class _Described(TypedDict):
    description: NotRequired[str]


class PolicyObject(_Described):
    type: Literal["object"]
    properties: dict[str, PolicyInputSchema]
    required: list[str]
    additionalProperties: Literal[False]


class PolicyArray(_Described):
    type: Literal["array"]
    items: PolicyInputSchema
    minItems: NotRequired[int]
    maxItems: NotRequired[int]


class PolicyString(_Described):
    type: Literal["string"]
    minLength: NotRequired[int]
    maxLength: NotRequired[int]
    enum: NotRequired[list[str]]


class PolicyInteger(_Described):
    type: Literal["integer"]
    minimum: NotRequired[int]
    maximum: NotRequired[int]
    enum: NotRequired[list[int]]


class PolicyBoolean(_Described):
    type: Literal["boolean"]
    enum: NotRequired[list[bool]]


class PolicyNull(_Described):
    type: Literal["null"]
    enum: NotRequired[list[None]]


PolicyInputSchema = PolicyObject | PolicyArray | PolicyString | PolicyInteger | PolicyBoolean | PolicyNull


class PolicyTarget(TypedDict):
    hostId: str
    enrollmentId: str
    connectionId: str
    workerId: str
    queue: str


class PolicyInputs(TypedDict):
    schema: PolicyObject
    maxBytes: int


class PolicyLimits(TypedDict):
    timeoutSeconds: int


class RunnableOwnerPolicy(TypedDict):
    protocol: Literal["dreamlake-runnable-policy-v1"]
    namespaceId: str
    runnableId: str
    executionDigest: str
    target: PolicyTarget
    inputs: PolicyInputs
    limits: PolicyLimits


class RunnableOwnerPolicyRecord(TypedDict):
    id: str
    namespaceId: str
    runnableId: str
    executionDigest: str
    revision: str
    canonical: str
    policy: RunnableOwnerPolicy
    createdAt: str


class RunnableOwnerPolicyList(TypedDict):
    policies: list[RunnableOwnerPolicyRecord]


class PolicyInputCheck(TypedDict):
    valid: Literal[True]
    inputBytes: int
