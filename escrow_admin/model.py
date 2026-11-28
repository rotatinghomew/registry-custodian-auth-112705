"""Typed, read-only view over the synthetic escrow fixtures.

The module deliberately keeps every source record separate.  Nothing in here
merges a witness from one group with a holding from another, and nothing
treats a lifecycle *request* as proof that the vault acted on it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import json


GROUP_FIELDS = ("id", "signer", "partition", "threshold", "starts")
HOLDING_FIELDS = ("id", "group", "custodian", "share", "medium", "status", "observed")
WITNESS_FIELDS = ("id", "custodian", "group", "holding", "request", "verified_at")
ISSUANCE_FIELDS = ("id", "partition", "signer", "organization", "purpose", "subject", "requested")
RECEIPT_FIELDS = (
    "id",
    "partition",
    "group",
    "request",
    "state",
    "credential",
    "occurred",
    "received",
)
LIFECYCLE_FIELDS = ("id", "signer", "partition", "from_group", "to_group", "action", "requested")


class FixtureError(ValueError):
    """Raised when fixture data cannot be interpreted safely."""


@dataclass(frozen=True)
class Group:
    id: str
    signer: str
    partition: str
    threshold: int
    starts: int


@dataclass(frozen=True)
class Holding:
    id: str
    group: str
    custodian: str
    share: str
    medium: str
    status: str
    observed: int


@dataclass(frozen=True)
class Witness:
    id: str
    custodian: str
    group: str
    holding: str
    request: str
    verified_at: int


@dataclass(frozen=True)
class IssuanceRequest:
    id: str
    partition: str
    signer: str
    organization: str
    purpose: str
    subject: str
    requested: int


@dataclass(frozen=True)
class VaultReceipt:
    id: str
    partition: str
    group: str
    request: str
    state: str
    credential: str | None
    occurred: int
    received: int


@dataclass(frozen=True)
class LifecycleRequest:
    id: str
    signer: str
    partition: str
    from_group: str
    to_group: str
    action: str
    requested: int


def _require(row: dict[str, Any], fields: Iterable[str], source: str) -> None:
    missing = sorted(set(fields) - set(row))
    extra = sorted(set(row) - set(fields))
    if missing or extra:
        raise FixtureError(
            f"{source}: expected fields {sorted(fields)}, "
            f"missing={missing} extra={extra}"
        )


def _load(path: Path, fields: Iterable[str]) -> list[dict[str, Any]]:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FixtureError(f"{path.name}: cannot read fixture: {exc}") from exc
    if not isinstance(rows, list):
        raise FixtureError(f"{path.name}: top-level value must be an array")
    for row in rows:
        if not isinstance(row, dict):
            raise FixtureError(f"{path.name}: every record must be an object")
        _require(row, fields, path.name)
    return rows


@dataclass(frozen=True)
class Fixtures:
    groups: tuple[Group, ...]
    holdings: tuple[Holding, ...]
    witnesses: tuple[Witness, ...]
    issuance: tuple[IssuanceRequest, ...]
    receipts: tuple[VaultReceipt, ...]
    lifecycle: tuple[LifecycleRequest, ...]
    origin: str
    time_unit: str
    sample_ref: str
    sources: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, directory: str | Path) -> "Fixtures":
        root = Path(directory)
        if not root.is_dir():
            raise FixtureError(f"{root}: fixture directory does not exist")

        catalog = json.loads((root / "index.json").read_text(encoding="utf-8"))
        if not isinstance(catalog, dict):
            raise FixtureError("index.json: top-level value must be an object")
        for key in ("time_origin", "time_unit", "sample_ref", "sources"):
            if key not in catalog:
                raise FixtureError(f"index.json: missing {key!r}")
        expected = {
            "groups",
            "holdings",
            "witnesses",
            "issuance",
            "vault_receipts",
            "lifecycle_requests",
        }
        if set(catalog["sources"]) != expected:
            raise FixtureError(
                "index.json: sources must name exactly " + ", ".join(sorted(expected))
            )

        groups = tuple(Group(**row) for row in _load(root / "groups.json", GROUP_FIELDS))
        holdings = tuple(Holding(**row) for row in _load(root / "holdings.json", HOLDING_FIELDS))
        witnesses = tuple(Witness(**row) for row in _load(root / "witnesses.json", WITNESS_FIELDS))
        issuance = tuple(
            IssuanceRequest(**row) for row in _load(root / "issuance.json", ISSUANCE_FIELDS)
        )
        receipts = tuple(
            VaultReceipt(**row) for row in _load(root / "vault_receipts.json", RECEIPT_FIELDS)
        )
        lifecycle = tuple(
            LifecycleRequest(**row)
            for row in _load(root / "lifecycle_requests.json", LIFECYCLE_FIELDS)
        )

        cls._check_invariants(groups, holdings, witnesses, issuance, receipts, lifecycle)

        return cls(
            groups=groups,
            holdings=holdings,
            witnesses=witnesses,
            issuance=issuance,
            receipts=receipts,
            lifecycle=lifecycle,
            origin=catalog["time_origin"],
            time_unit=catalog["time_unit"],
            sample_ref=catalog["sample_ref"],
            sources=dict(catalog["sources"]),
        )

    @staticmethod
    def _check_invariants(groups, holdings, witnesses, issuance, receipts, lifecycle) -> None:
        """Reject internally contradictory data before any decision is made."""

        group_ids = {group.id for group in groups}
        if len(group_ids) != len(groups):
            raise FixtureError("groups.json: duplicate group id")
        if any(group.threshold < 1 for group in groups):
            raise FixtureError("groups.json: threshold must be at least 1")

        signing_partitions = {(group.signer, group.partition) for group in groups}
        holding_ids = {holding.id for holding in holdings}
        if len(holding_ids) != len(holdings):
            raise FixtureError("holdings.json: duplicate holding id")
        for holding in holdings:
            if holding.group not in group_ids:
                raise FixtureError(
                    f"holdings.json: {holding.id} references unknown group {holding.group}"
                )

        request_ids = {request.id for request in issuance}
        if len(request_ids) != len(issuance):
            raise FixtureError("issuance.json: duplicate request id")
        for request in issuance:
            if (request.signer, request.partition) not in signing_partitions:
                raise FixtureError(
                    f"issuance.json: {request.id} references unknown signer/partition "
                    f"{request.signer}/{request.partition}"
                )

        witness_ids = {witness.id for witness in witnesses}
        if len(witness_ids) != len(witnesses):
            raise FixtureError("witnesses.json: duplicate witness id")
        for witness in witnesses:
            holding = next(
                (row for row in holdings if row.id == witness.holding), None
            )
            if holding is None:
                raise FixtureError(
                    f"witnesses.json: {witness.id} references unknown holding "
                    f"{witness.holding}"
                )
            if witness.request not in request_ids:
                raise FixtureError(
                    f"witnesses.json: {witness.id} references unknown request "
                    f"{witness.request}"
                )

        lifecycle_ids = {row.id for row in lifecycle}
        if len(lifecycle_ids) != len(lifecycle):
            raise FixtureError("lifecycle_requests.json: duplicate request id")
        receipt_ids = {row.id for row in receipts}
        if len(receipt_ids) != len(receipts):
            raise FixtureError("vault_receipts.json: duplicate receipt id")
        for receipt in receipts:
            if receipt.request not in request_ids | lifecycle_ids:
                raise FixtureError(
                    f"vault_receipts.json: {receipt.id} references unknown request "
                    f"{receipt.request}"
                )
            group = next((g for g in groups if g.id == receipt.group), None)
            if group is None:
                raise FixtureError(
                    f"vault_receipts.json: {receipt.id} references unknown group "
                    f"{receipt.group}"
                )
            if group.partition != receipt.partition:
                raise FixtureError(
                    f"vault_receipts.json: {receipt.id} group {group.id} is not in "
                    f"partition {receipt.partition}"
                )
        for life in lifecycle:
            if (life.signer, life.partition) not in signing_partitions:
                raise FixtureError(
                    f"lifecycle_requests.json: {life.id} references unknown "
                    f"signer/partition {life.signer}/{life.partition}"
                )
            for field in ("from_group", "to_group"):
                group = next((g for g in groups if g.id == getattr(life, field)), None)
                if group is None or group.partition != life.partition:
                    raise FixtureError(
                        f"lifecycle_requests.json: {life.id} {field} must name a "
                        f"group in partition {life.partition}"
                    )
            if life.action not in {"activate", "destroy"}:
                raise FixtureError(
                    f"lifecycle_requests.json: {life.id} has unknown action {life.action}"
                )
