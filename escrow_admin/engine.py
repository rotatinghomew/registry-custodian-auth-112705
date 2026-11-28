"""Rotation, issuance and destruction decisions.

The engine only answers from delivered source records.  It never invents
witnesses, never treats a lifecycle request as if the vault executed it, and
never borrows evidence from another group or another partition.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .evidence import Quorum, Register
from .model import (
    Fixtures,
    Group,
    IssuanceRequest,
    LifecycleRequest,
    VaultReceipt,
)

# Receipt states that settle a request.
TERMINAL_STATES = frozenset({"activated", "issued", "destroyed", "rejected"})

# Activation states (per partition, latest activation request).
NOT_REQUESTED = "NOT_REQUESTED"
REQUESTED = "REQUESTED"
READY = "READY"
UNKNOWN = "UNKNOWN"
ACTIVATED = "ACTIVATED"
REJECTED = "REJECTED"

# Request outcomes.
VERIFIED = "VERIFIED"
NOT_YET_REQUESTED = "NOT_YET_REQUESTED"
REJECTED_BY_VAULT = "REJECTED_BY_VAULT"
QUORUM_SHORT_AT_SIGNING = "QUORUM_SHORT_AT_SIGNING"
SIGNED_BY_INACTIVE_GROUP = "SIGNED_BY_INACTIVE_GROUP"
REPLAYED_ON_SUCCESSOR_GROUP = "REPLAYED_ON_SUCCESSOR_GROUP"
REQUEST_MISMATCH = "REQUEST_MISMATCH"
SIGNED_BEFORE_REQUEST = "SIGNED_BEFORE_REQUEST"
NO_CREDENTIAL = "NO_CREDENTIAL"
UNKNOWN_RECEIPT = "UNKNOWN_RECEIPT"
AWAITING_VAULT = "AWAITING_VAULT"
HELD_ACROSS_SWITCH = "HELD_ACROSS_SWITCH"
STALE_GROUP_EVIDENCE = "STALE_GROUP_EVIDENCE"
WRONG_GROUP_EVIDENCE = "WRONG_GROUP_EVIDENCE"
MIXED_GROUP_EVIDENCE = "MIXED_GROUP_EVIDENCE"
APPROVED_GROUP_UNCONFIRMED = "APPROVED_GROUP_UNCONFIRMED"
SWITCH_RESULT_UNKNOWN = "SWITCH_RESULT_UNKNOWN"
MEDIA_UNREACHABLE = "MEDIA_UNREACHABLE"
QUORUM_SHORT = "QUORUM_SHORT"
NO_WITNESSES = "NO_WITNESSES"
WITNESSES_PENDING = "WITNESSES_PENDING"
READY_TO_SIGN = "READY_TO_SIGN"

# Destruction outcomes.
DESTRUCTION_CLEARED = "DESTRUCTION_CLEARED"
DESTRUCTION_BLOCKED = "DESTRUCTION_BLOCKED"
DESTRUCTION_PENDING = "DESTRUCTION_PENDING"
DESTRUCTION_CONFIRMED = "DESTRUCTION_CONFIRMED"
DESTRUCTION_REJECTED = "DESTRUCTION_REJECTED"
DESTRUCTION_WITHOUT_CLEARANCE = "DESTRUCTION_WITHOUT_CLEARANCE"
DESTRUCTION_NOT_REQUESTED = "DESTRUCTION_NOT_REQUESTED"

# Owners / evidence needed to close a review item.
OWNER_VAULT = "vault"
OWNER_ORIGINAL_SIGNER = "original-signer"
OWNER_SECURITY = "security"

NEEDS_VAULT_RECEIPT = "vault-receipt"
NEEDS_ORIGINAL_SIGNER_PROOF = "original-signer-proof"
NEEDS_SECURITY_REVIEW = "security-review"
NEEDS_CREDENTIAL_QUARANTINE = "credential-quarantine"


class EngineError(ValueError):
    """The question cannot be answered from the delivered records."""


@dataclass(frozen=True)
class Activation:
    partition: str
    state: str
    request_id: str | None
    from_group: str | None
    to_group: str | None
    effective_at: int | None
    receipt_id: str | None
    receipts_seen: tuple[str, ...]
    detail: str

    @property
    def confirmed(self) -> bool:
        return self.state == ACTIVATED

    def missing_code(self) -> str | None:
        return {
            REQUESTED: APPROVED_GROUP_UNCONFIRMED,
            READY: APPROVED_GROUP_UNCONFIRMED,
            UNKNOWN: SWITCH_RESULT_UNKNOWN,
            REJECTED: REJECTED_BY_VAULT,
        }.get(self.state)

    def as_dict(self) -> dict:
        return {
            "state": self.state,
            "request": self.request_id,
            "from_group": self.from_group,
            "to_group": self.to_group,
            "effective_at": self.effective_at,
            "receipt": self.receipt_id,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class Decision:
    """A decision plus the exact evidence that produced it."""

    code: str
    ok: bool
    subject: str
    partition: str | None
    group: str | None
    details: dict
    missing: tuple[str, ...] = ()
    owner: str | None = None
    needs: tuple[str, ...] = ()
    identity: dict | None = None

    def as_dict(self) -> dict:
        return {
            "code": self.code,
            "ok": self.ok,
            "subject": self.subject,
            "partition": self.partition,
            "group": self.group,
            "missing": list(self.missing),
            "owner": self.owner,
            "needs": list(self.needs),
            "identity": self.identity,
            "details": self.details,
        }


class Engine:
    def __init__(self, fixtures: Fixtures, now: int | None = None):
        self.fixtures = fixtures
        self.register = Register(fixtures)
        self.groups = self.register.groups
        self.issuance = {row.id: row for row in fixtures.issuance}
        self.lifecycle = {row.id: row for row in fixtures.lifecycle}
        self.receipts = {row.id: row for row in fixtures.receipts}
        self._now = now

    @classmethod
    def from_directory(cls, path: str | Path, now: int | None = None) -> "Engine":
        return cls(Fixtures.load(path), now=now)

    @property
    def now(self) -> int:
        if self._now is not None:
            return self._now
        times: list[int] = []
        for row in self.fixtures.holdings:
            times.append(row.observed)
        for row in self.fixtures.witnesses:
            times.append(row.verified_at)
        for row in self.fixtures.issuance:
            times.append(row.requested)
        for row in self.fixtures.lifecycle:
            times.append(row.requested)
        for row in self.fixtures.receipts:
            times.extend((row.occurred, row.received))
        return max(times) if times else 0

    # -- basic lookups ----------------------------------------------------

    def _group(self, group_id: str) -> Group:
        try:
            return self.groups[group_id]
        except KeyError as exc:
            raise EngineError(f"unknown group: {group_id}") from exc

    def _partition_groups(self, partition: str) -> tuple[Group, ...]:
        groups = self.register.partition_groups(partition)
        if not groups:
            raise EngineError(f"unknown partition: {partition}")
        return groups

    def _base_group(self, partition: str) -> Group:
        return self._partition_groups(partition)[0]

    def _receipts_for(self, request_id: str) -> list[VaultReceipt]:
        return [row for row in self.receipts.values() if row.request == request_id]

    @staticmethod
    def _known(rows: list[VaultReceipt], at: int) -> list[VaultReceipt]:
        return [row for row in rows if row.received <= at]

    @staticmethod
    def _latest(rows: list[VaultReceipt]) -> VaultReceipt | None:
        if not rows:
            return None
        return max(rows, key=lambda row: (row.occurred, row.received, row.id))

    @staticmethod
    def _latest_terminal(rows: list[VaultReceipt]) -> VaultReceipt | None:
        terminal = [row for row in rows if row.state in TERMINAL_STATES]
        return (
            max(terminal, key=lambda row: (row.occurred, row.received, row.id))
            if terminal
            else None
        )

    def _receipt_payload(self, receipt: VaultReceipt) -> dict:
        return {
            "id": receipt.id,
            "partition": receipt.partition,
            "group": receipt.group,
            "request": receipt.request,
            "state": receipt.state,
            "credential": receipt.credential,
            "occurred": receipt.occurred,
            "received": receipt.received,
        }

    @staticmethod
    def _request_payload(request: IssuanceRequest) -> dict:
        return {
            "id": request.id,
            "partition": request.partition,
            "signer": request.signer,
            "organization": request.organization,
            "purpose": request.purpose,
            "subject": request.subject,
            "requested": request.requested,
        }

    @staticmethod
    def _identity(request: IssuanceRequest) -> dict:
        return {
            "signer": request.signer,
            "organization": request.organization,
            "purpose": request.purpose,
            "subject": request.subject,
        }

    @staticmethod
    def _quorum_payload(quorum: Quorum) -> dict:
        return {
            "group": quorum.group_id,
            "threshold": quorum.threshold,
            "distinct_people": quorum.distinct_people,
            "people": list(quorum.custodians),
            "holdings": list(quorum.holding_ids),
            "missing_people": quorum.missing_people,
            "met": quorum.met,
            "unreachable_people": list(quorum.unreachable_custodians),
            "pending_witnesses": list(quorum.pending_witnesses),
            "rejected_witnesses": [list(item) for item in quorum.rejected],
        }

    # -- activation -------------------------------------------------------

    def _activation_requests(self, partition: str, at: int) -> list[LifecycleRequest]:
        return sorted(
            (
                row
                for row in self.fixtures.lifecycle
                if row.action == "activate"
                and row.partition == partition
                and row.requested <= at
            ),
            key=lambda row: (row.requested, row.id),
        )

    def _activation_receipts(self, request_id: str, at: int) -> list[VaultReceipt]:
        return [
            row
            for row in self._known(self._receipts_for(request_id), at)
            if row.state in {"activated", "rejected", "ready", "unknown"}
        ]

    def activation(self, partition: str, at: int | None = None) -> Activation:
        at = self.now if at is None else at
        partitions = {group.partition for group in self.groups.values()}
        if partition not in partitions:
            raise EngineError(f"unknown partition: {partition}")

        requests = self._activation_requests(partition, at)
        if not requests:
            return Activation(
                partition=partition,
                state=NOT_REQUESTED,
                request_id=None,
                from_group=None,
                to_group=None,
                effective_at=None,
                receipt_id=None,
                receipts_seen=(),
                detail="no activation has been requested for this partition",
            )

        life = requests[-1]
        rows = self._activation_receipts(life.id, at)
        state = REQUESTED
        effective_at = None
        receipt_id = None
        detail = (
            f"management requested activation of {life.to_group}; "
            "no vault result has been received"
        )
        # A definitive result dominates earlier or later interim reports; a
        # stray `unknown` cannot roll back an activation the vault confirmed.
        definitive = [
            row for row in rows if row.state in {"activated", "rejected"}
        ]
        latest = self._latest(definitive) if definitive else self._latest(rows)
        if latest is not None:
            receipt_id = latest.id
            if latest.state == "activated":
                state = ACTIVATED
                effective_at = latest.occurred
                detail = (
                    f"vault confirmed activation of {life.to_group} at "
                    f"t={latest.occurred} (received t={latest.received})"
                )
            elif latest.state == "unknown":
                state = UNKNOWN
                detail = (
                    f"vault reported an unknown result for {life.id} at "
                    f"t={latest.occurred}; hold for review"
                )
            elif latest.state == "ready":
                state = READY
                detail = (
                    f"vault reports {life.to_group} prepared but not activated"
                )
            elif latest.state == "rejected":
                state = REJECTED
                detail = f"vault rejected activation of {life.to_group}"

        return Activation(
            partition=partition,
            state=state,
            request_id=life.id,
            from_group=life.from_group,
            to_group=life.to_group,
            effective_at=effective_at,
            receipt_id=receipt_id,
            receipts_seen=tuple(sorted(row.id for row in rows)),
            detail=detail,
        )

    def _activation_events(
        self, partition: str, known_by: int
    ) -> list[tuple[int, int, LifecycleRequest, VaultReceipt]]:
        events = []
        for life in self.fixtures.lifecycle:
            if life.action != "activate" or life.partition != partition:
                continue
            for receipt in self.receipts.values():
                if receipt.request != life.id or receipt.state != "activated":
                    continue
                if receipt.group != life.to_group or receipt.partition != partition:
                    continue
                if receipt.received > known_by:
                    continue
                events.append((receipt.occurred, receipt.received, life, receipt))
        events.sort(key=lambda item: (item[0], item[1], item[3].id))
        return events

    def group_at(self, partition: str, moment: int, known_by: int | None = None) -> Group:
        """Group whose shares the vault was entitled to use at ``moment``."""

        known_by = self.now if known_by is None else known_by
        effective = self._base_group(partition)
        for occurred, _received, life, _receipt in self._activation_events(partition, known_by):
            if occurred <= moment:
                effective = self._group(life.to_group)
        return effective

    def _switch_before(
        self, partition: str, moment: int, known_by: int
    ) -> Activation | None:
        """Latest activation that had already taken effect by ``moment``."""

        latest: Activation | None = None
        for occurred, _received, life, receipt in self._activation_events(partition, known_by):
            if occurred <= moment:
                latest = Activation(
                    partition=partition,
                    state=ACTIVATED,
                    request_id=life.id,
                    from_group=life.from_group,
                    to_group=life.to_group,
                    effective_at=occurred,
                    receipt_id=receipt.id,
                    receipts_seen=(receipt.id,),
                    detail=f"vault confirmed activation at t={occurred}",
                )
        return latest

    # -- quorum helpers ---------------------------------------------------

    def group_capacity(self, group_id: str, at: int | None = None) -> Quorum:
        at = self.now if at is None else at
        return self.register.group_capacity(group_id, at)

    def request_witnesses(
        self, group_id: str, request_id: str, at: int | None = None
    ) -> Quorum:
        at = self.now if at is None else at
        return self.register.witness_quorum(self.fixtures, group_id, request_id, at)

    @staticmethod
    def _quorum_missing(quorum: Quorum) -> tuple[str, ...]:
        if quorum.met:
            return ()
        if quorum.unreachable_custodians:
            return (MEDIA_UNREACHABLE,)
        return (QUORUM_SHORT,)

    # -- partition status -------------------------------------------------

    def partition_status(self, partition: str, at: int | None = None) -> Decision:
        at = self.now if at is None else at
        groups = self._partition_groups(partition)
        activation = self.activation(partition, at)
        effective = self.group_at(partition, at, known_by=at)
        base = groups[0]

        capacity = self.group_capacity(effective.id, at)
        available = capacity.met
        missing: list[str] = []
        needs: list[str] = []
        owner: str | None = None

        if activation.state == UNKNOWN and not activation.confirmed:
            available = False
            missing.append(SWITCH_RESULT_UNKNOWN)
            needs.append(NEEDS_VAULT_RECEIPT)
            owner = OWNER_VAULT
        elif not capacity.met:
            missing.extend(self._quorum_missing(capacity))
            owner = OWNER_VAULT if MEDIA_UNREACHABLE in missing else None

        conditions: list[dict] = [
            {
                "code": "EFFECTIVE_GROUP_CAPABLE",
                "ok": capacity.met,
                "detail": self._quorum_payload(capacity),
            }
        ]

        target = self._group(activation.to_group) if activation.to_group else None
        target_capacity = self.group_capacity(target.id, at) if target else None
        takeover_missing: list[str] = []
        takeover_conditions: list[dict] = []
        if target is None:
            takeover_conditions.append(
                {
                    "code": "ACTIVATION_NOT_REQUESTED",
                    "ok": True,
                    "detail": "partition still uses its original group",
                }
            )
        else:
            if not activation.confirmed:
                code = activation.missing_code() or APPROVED_GROUP_UNCONFIRMED
                takeover_missing.append(code)
                takeover_conditions.append(
                    {"code": code, "ok": False, "detail": activation.detail}
                )
            else:
                takeover_conditions.append(
                    {"code": "ACTIVATION_CONFIRMED", "ok": True, "detail": activation.detail}
                )
            assert target_capacity is not None
            takeover_conditions.append(
                {
                    "code": "TARGET_GROUP_CAPABLE",
                    "ok": target_capacity.met,
                    "detail": self._quorum_payload(target_capacity),
                }
            )
            takeover_missing.extend(self._quorum_missing(target_capacity))
            if target_capacity.unreachable_custodians:
                takeover_conditions.append(
                    {
                        "code": MEDIA_UNREACHABLE,
                        "ok": False,
                        "detail": {
                            "group": target_capacity.group_id,
                            "people": list(target_capacity.unreachable_custodians),
                        },
                    }
                )

        if activation.state == UNKNOWN and not activation.confirmed:
            conditions.append(
                {"code": SWITCH_RESULT_UNKNOWN, "ok": False, "detail": activation.detail}
            )

        # A pending management request alone never makes the target effective.
        conditions.append(
            {
                "code": "ACTIVATION_STATE",
                "ok": activation.confirmed or activation.state in {NOT_REQUESTED, READY, REQUESTED},
                "detail": activation.as_dict(),
            }
        )

        return Decision(
            code="PARTITION_AVAILABLE" if available else "PARTITION_UNAVAILABLE",
            ok=available,
            subject=partition,
            partition=partition,
            group=effective.id,
            missing=tuple(dict.fromkeys(missing)),
            owner=owner,
            needs=tuple(dict.fromkeys(needs)),
            details={
                "partition": partition,
                "at": at,
                "base_group": base.id,
                "effective_group": effective.id,
                "issuing_group": effective.id,
                "activation": activation.as_dict(),
                "capacity": self._quorum_payload(capacity),
                "conditions": conditions,
                "takeover": {
                    "target_group": target.id if target else None,
                    "ready": not takeover_missing if target else None,
                    "missing": list(dict.fromkeys(takeover_missing)),
                    "conditions": takeover_conditions,
                },
                "partitions_are_independent": True,
            },
        )

    def partitions(self, at: int | None = None) -> list[Decision]:
        at = self.now if at is None else at
        return [
            self.partition_status(partition, at=at)
            for partition in sorted({group.partition for group in self.groups.values()})
        ]

    # -- rotation readiness ----------------------------------------------

    def rotation_readiness(
        self, partition: str, to_group: str | None = None, at: int | None = None
    ) -> Decision:
        """Can a new group take over this partition without losing service?"""

        at = self.now if at is None else at
        groups = self._partition_groups(partition)
        base = groups[0]
        activation = self.activation(partition, at)
        target_id = to_group or activation.to_group or base.id
        target = self._group(target_id)
        if target.partition != partition:
            raise EngineError(f"group {target_id} does not belong to {partition}")

        current = self.group_at(partition, at, known_by=at)
        current_capacity = self.group_capacity(current.id, at)
        target_capacity = self.group_capacity(target.id, at)

        conditions = [
            {
                "code": "TARGET_IN_PARTITION",
                "ok": True,
                "detail": {"group": target.id, "partition": partition},
            },
            {
                "code": "TARGET_GROUP_CAPABLE",
                "ok": target_capacity.met,
                "detail": self._quorum_payload(target_capacity),
            },
            {
                "code": "TARGET_MEDIA_REACHABLE",
                "ok": not target_capacity.unreachable_custodians,
                "detail": {"people": list(target_capacity.unreachable_custodians)},
            },
            {
                "code": "CURRENT_GROUP_STILL_SERVING",
                "ok": current_capacity.met,
                "detail": self._quorum_payload(current_capacity),
            },
        ]
        if activation.request_id and activation.to_group == target.id:
            if activation.confirmed:
                conditions.append(
                    {"code": "ACTIVATION_CONFIRMED", "ok": True, "detail": activation.as_dict()}
                )
            else:
                conditions.append(
                    {
                        "code": activation.missing_code() or APPROVED_GROUP_UNCONFIRMED,
                        "ok": False,
                        "detail": activation.as_dict(),
                    }
                )
        else:
            conditions.append(
                {
                    "code": "ACTIVATION_NOT_REQUESTED",
                    "ok": True,
                    "detail": "no activation request names this target yet",
                }
            )

        missing = tuple(item["code"] for item in conditions if not item["ok"])
        return Decision(
            code="TAKEOVER_READY" if not missing else "TAKEOVER_NOT_READY",
            ok=not missing,
            subject=partition,
            partition=partition,
            group=target.id,
            missing=missing,
            details={
                "partition": partition,
                "at": at,
                "current_group": current.id,
                "target_group": target.id,
                "current_capacity": self._quorum_payload(current_capacity),
                "target_capacity": self._quorum_payload(target_capacity),
                "activation": activation.as_dict(),
                "conditions": conditions,
                "note": (
                    "a target group may be counted ready only on its own distinct "
                    "custodians; approvals from the retiring group are not transferred"
                ),
            },
        )

    # -- issuance requests ------------------------------------------------

    def request_status(self, request_id: str, at: int | None = None) -> Decision:
        at = self.now if at is None else at
        try:
            request = self.issuance[request_id]
        except KeyError as exc:
            raise EngineError(f"unknown issuance request: {request_id}") from exc

        if request.requested > at:
            return self._not_yet_requested(request, at)

        receipts = self._known(self._receipts_for(request_id), at)
        terminal = self._latest_terminal(receipts)
        if terminal is not None:
            if terminal.state == "issued":
                return self._verify_receipt(request, terminal, at)
            if terminal.state in {"activated", "destroyed"}:
                return Decision(
                    code=UNKNOWN_RECEIPT,
                    ok=False,
                    subject=request_id,
                    partition=request.partition,
                    group=terminal.group,
                    missing=(UNKNOWN_RECEIPT,),
                    owner=OWNER_VAULT,
                    needs=(NEEDS_VAULT_RECEIPT,),
                    identity=self._identity(request),
                    details={
                        "request": self._request_payload(request),
                        "receipt": self._receipt_payload(terminal),
                        "note": (
                            f"receipt {terminal.id} is a {terminal.state} receipt, "
                            "not proof of issuance"
                        ),
                    },
                )
            if terminal.state == "rejected":
                return Decision(
                    code=REJECTED_BY_VAULT,
                    ok=False,
                    subject=request_id,
                    partition=request.partition,
                    group=terminal.group,
                    missing=(REJECTED_BY_VAULT,),
                    owner=OWNER_VAULT,
                    needs=(NEEDS_VAULT_RECEIPT,),
                    identity=self._identity(request),
                    details={
                        "request": self._request_payload(request),
                        "receipt": self._receipt_payload(terminal),
                        "note": "the vault rejected this issuance request",
                    },
                )
            # TERMINAL_STATES is exhausted above; anything else is open.
            raise EngineError(f"unexpected receipt state for {request_id}")

        latest = self._latest(receipts)
        if latest is not None and latest.state == "unknown":
            return self._open_decision(
                request,
                latest,
                UNKNOWN_RECEIPT,
                "the vault result is unknown; hold for review",
                at,
            )
        if latest is not None and latest.state == "ready":
            return self._open_decision(
                request,
                latest,
                AWAITING_VAULT,
                "the vault reports this request prepared but not signed",
                at,
            )
        return self._unsigned_decision(request, at)

    def _not_yet_requested(self, request: IssuanceRequest, at: int) -> Decision:
        activation = self.activation(request.partition, at)
        effective = self.group_at(request.partition, at, known_by=at)
        return Decision(
            code=NOT_YET_REQUESTED,
            ok=False,
            subject=request.id,
            partition=request.partition,
            group=effective.id,
            missing=(NOT_YET_REQUESTED,),
            identity=self._identity(request),
            details={
                "request": self._request_payload(request),
                "at": at,
                "effective_group": effective.id,
                "activation": activation.as_dict(),
                "note": "the request has not been submitted yet",
            },
        )

    def _open_decision(
        self,
        request: IssuanceRequest,
        receipt: VaultReceipt,
        code: str,
        note: str,
        at: int | None = None,
    ) -> Decision:
        at = self.now if at is None else at
        activation = self.activation(request.partition, at)
        return Decision(
            code=code,
            ok=False,
            subject=request.id,
            partition=request.partition,
            group=receipt.group,
            missing=(code,),
            owner=OWNER_VAULT,
            needs=(NEEDS_VAULT_RECEIPT,),
            identity=self._identity(request),
            details={
                "request": self._request_payload(request),
                "receipt": self._receipt_payload(receipt),
                "effective_group": self.group_at(
                    request.partition, at, known_by=at
                ).id,
                "activation": activation.as_dict(),
                "note": note,
            },
        )

    def _verify_receipt(
        self, request: IssuanceRequest, receipt: VaultReceipt, at: int
    ) -> Decision:
        checks: list[dict] = []
        try:
            group = self._group(receipt.group)
        except EngineError:
            group = None

        def check(code: str, ok: bool, detail) -> None:
            checks.append({"code": code, "ok": ok, "detail": detail})

        effective = self.group_at(request.partition, receipt.occurred, known_by=at)
        if group is None:
            at_signing = None
            witness_groups = self.register.witness_groups(self.fixtures, request.id)
            per_group = {}
        else:
            at_signing = self.request_witnesses(group.id, request.id, receipt.occurred)
            witness_groups = self.register.witness_groups(self.fixtures, request.id)
            per_group = {
                group_id: self._quorum_payload(
                    self.request_witnesses(group_id, request.id, at)
                )
                for group_id in witness_groups
            }

        check(
            "REQUEST_MATCHES_RECEIPT",
            group is not None
            and receipt.partition == request.partition
            and group.signer == request.signer
            and group.partition == request.partition,
            {
                "receipt_partition": receipt.partition,
                "request_partition": request.partition,
                "request_signer": request.signer,
                "group_signer": group.signer if group else None,
            },
        )
        check(
            "SIGNED_BY_EFFECTIVE_GROUP",
            group is not None and effective.id == group.id,
            {
                "signing_group": group.id if group else receipt.group,
                "effective_group_at_signing": effective.id,
            },
        )
        check(
            "SIGNED_AFTER_REQUEST",
            request.requested <= receipt.occurred,
            {"requested": request.requested, "occurred": receipt.occurred},
        )
        # A request submitted before the switch belongs to the retired group.
        # Producing its credential from the successor group is a replay, even
        # if the successor group itself was validly activated.
        switch = self._switch_before(receipt.partition, receipt.occurred, at)
        check(
            "NOT_REPLAYED_AFTER_SWITCH",
            not (
                switch is not None
                and group is not None
                and group.id == switch.to_group
                and request.requested <= switch.effective_at
            ),
            {
                "switch_effective_at": switch.effective_at if switch else None,
                "switch_from_group": switch.from_group if switch else None,
                "switch_to_group": switch.to_group if switch else None,
                "requested": request.requested,
                "signing_group": group.id if group else receipt.group,
            },
        )
        check(
            "CREDENTIAL_PRESENT",
            bool(receipt.credential),
            {"credential": receipt.credential},
        )
        check(
            "QUORUM_AT_SIGNING",
            bool(at_signing and at_signing.met),
            self._quorum_payload(at_signing) if at_signing else {"met": False},
        )

        priority = [
            ("NOT_REPLAYED_AFTER_SWITCH", REPLAYED_ON_SUCCESSOR_GROUP),
            ("SIGNED_BY_EFFECTIVE_GROUP", SIGNED_BY_INACTIVE_GROUP),
            ("REQUEST_MATCHES_RECEIPT", REQUEST_MISMATCH),
            ("SIGNED_AFTER_REQUEST", SIGNED_BEFORE_REQUEST),
            ("CREDENTIAL_PRESENT", NO_CREDENTIAL),
            ("QUORUM_AT_SIGNING", QUORUM_SHORT_AT_SIGNING),
        ]
        failed = next(
            (code for check_code, code in priority if not self._check_ok(checks, check_code)),
            None,
        )
        code = VERIFIED if failed is None else failed
        identity = self._identity(request)
        details = {
            "request": self._request_payload(request),
            "receipt": self._receipt_payload(receipt),
            "signing_group": group.id if group else receipt.group,
            "effective_group_at_signing": effective.id,
            "witness_groups": list(witness_groups),
            "per_group_quorum": per_group,
            "quorum_at_signing": (
                self._quorum_payload(at_signing) if at_signing else {"met": False}
            ),
            "checks": checks,
            "identity_binding": identity,
            "note": (
                "the credential stays bound to the subject it was issued to; "
                "a later group rotation does not rewrite that identity"
            ),
        }
        return Decision(
            code=code,
            ok=failed is None,
            subject=request.id,
            partition=request.partition,
            group=group.id if group else receipt.group,
            missing=(failed,) if failed else (),
            owner=OWNER_ORIGINAL_SIGNER if failed else None,
            needs=(
                (NEEDS_ORIGINAL_SIGNER_PROOF, NEEDS_CREDENTIAL_QUARANTINE)
                if failed
                else ()
            ),
            identity=identity,
            details=details,
        )

    @staticmethod
    def _check_ok(checks: list[dict], code: str) -> bool:
        for item in checks:
            if item["code"] == code:
                return bool(item["ok"])
        return False

    def _unsigned_decision(self, request: IssuanceRequest, at: int) -> Decision:
        activation = self.activation(request.partition, at)
        effective = self.group_at(request.partition, at, known_by=at)
        witness_groups = self.register.witness_groups(self.fixtures, request.id)
        valid_groups = self.register.valid_witness_groups(self.fixtures, request.id, at)
        per_group = {
            group_id: self._quorum_payload(self.request_witnesses(group_id, request.id, at))
            for group_id in witness_groups
        }
        capacity = self.group_capacity(effective.id, at)
        quorum = self.request_witnesses(effective.id, request.id, at)

        base_details = {
            "request": self._request_payload(request),
            "effective_group": effective.id,
            "activation": activation.as_dict(),
            "witness_groups": list(witness_groups),
            "valid_witness_groups": list(valid_groups),
            "per_group_quorum": per_group,
            "capacity": self._quorum_payload(capacity),
            "quorum": self._quorum_payload(quorum),
        }

        # A management request that has already taken effect separates the old
        # approval from the new group.  Never replay it there.
        if activation.effective_at is not None and request.requested <= activation.effective_at:
            base_details["note"] = (
                "the request and its original approval stay with the original "
                "signing group; it must not be replayed on the new group"
            )
            base_details["would_meet_if_rerouted"] = quorum.met
            return Decision(
                code=HELD_ACROSS_SWITCH,
                ok=False,
                subject=request.id,
                partition=request.partition,
                group=activation.from_group,
                missing=("RESULT_PROOF",),
                owner=OWNER_ORIGINAL_SIGNER,
                needs=(NEEDS_ORIGINAL_SIGNER_PROOF, NEEDS_VAULT_RECEIPT),
                identity=self._identity(request),
                details=base_details,
            )

        # A switch with an unknown outcome could already have moved the shares.
        if activation.state == UNKNOWN and not activation.confirmed:
            base_details["note"] = "the vault switch outcome is unknown; hold for review"
            return Decision(
                code=SWITCH_RESULT_UNKNOWN,
                ok=False,
                subject=request.id,
                partition=request.partition,
                group=effective.id,
                missing=(SWITCH_RESULT_UNKNOWN,),
                owner=OWNER_VAULT,
                needs=(NEEDS_VAULT_RECEIPT,),
                identity=self._identity(request),
                details=base_details,
            )

        def packed(code: str, note: str, *, ok: bool = False, missing=()) -> Decision:
            base_details["note"] = note
            return Decision(
                code=code,
                ok=ok,
                subject=request.id,
                partition=request.partition,
                group=effective.id,
                missing=tuple(missing),
                owner=(
                    OWNER_VAULT
                    if code in {MEDIA_UNREACHABLE, UNKNOWN_RECEIPT, AWAITING_VAULT}
                    else None
                ),
                needs=(
                    (NEEDS_CREDENTIAL_QUARANTINE,)
                    if code == MIXED_GROUP_EVIDENCE
                    else ()
                ),
                identity=self._identity(request),
                details=base_details,
            )

        if len(valid_groups) > 1:
            return packed(
                MIXED_GROUP_EVIDENCE,
                "witnesses from several groups are not one quorum",
                missing=(MIXED_GROUP_EVIDENCE,),
            )

        if valid_groups:
            evidence_group = valid_groups[0]
            if evidence_group != effective.id:
                if evidence_group == activation.to_group and not activation.confirmed:
                    code = activation.missing_code() or APPROVED_GROUP_UNCONFIRMED
                    return packed(
                        code,
                        "the approved new group has not been confirmed by the vault",
                        missing=(code,),
                    )
                if activation.from_group == evidence_group:
                    return packed(
                        STALE_GROUP_EVIDENCE,
                        (
                            f"the shares still belong to the previous group "
                            f"{evidence_group}; they cannot authorize {effective.id}"
                        ),
                        missing=(STALE_GROUP_EVIDENCE,),
                    )
                return packed(
                    WRONG_GROUP_EVIDENCE,
                    f"evidence belongs to {evidence_group}, not {effective.id}",
                    missing=(WRONG_GROUP_EVIDENCE,),
                )

        if not witness_groups:
            missing = self._quorum_missing(capacity) if not capacity.met else (NO_WITNESSES,)
            return packed(
                NO_WITNESSES,
                "no verified holder has approved this request",
                missing=missing,
            )

        if not capacity.met:
            missing = self._quorum_missing(capacity)
            return packed(
                MEDIA_UNREACHABLE if MEDIA_UNREACHABLE in missing else QUORUM_SHORT,
                "the effective group cannot field a quorum right now",
                missing=missing,
            )

        if quorum.pending_witnesses:
            return packed(
                WITNESSES_PENDING,
                "some approvals are not yet verified at this time",
                missing=(WITNESSES_PENDING,),
            )

        if not quorum.met:
            missing = self._quorum_missing(quorum)
            return packed(
                MEDIA_UNREACHABLE if MEDIA_UNREACHABLE in missing else QUORUM_SHORT,
                "this request does not yet have a distinct-person quorum",
                missing=missing,
            )

        return packed(
            READY_TO_SIGN,
            "approvals are sufficient; the vault still has to produce the credential",
            ok=True,
        )

    # -- credentials ------------------------------------------------------

    def credentials(self, at: int | None = None) -> dict:
        at = self.now if at is None else at
        rows = []
        for receipt in sorted(
            self.receipts.values(), key=lambda row: (row.occurred, row.id)
        ):
            if receipt.received > at or receipt.credential is None:
                continue
            request = self.issuance.get(receipt.request)
            if request is None:
                rows.append(
                    {
                        "credential": receipt.credential,
                        "receipt": receipt.id,
                        "request": receipt.request,
                        "partition": receipt.partition,
                        "group": receipt.group,
                        "signed_at": receipt.occurred,
                        "received_at": receipt.received,
                        "usable": False,
                        "code": "UNKNOWN_REQUEST",
                        "missing": ["UNKNOWN_REQUEST"],
                        "identity": None,
                        "checks": [],
                    }
                )
                continue
            decision = self._verify_receipt(request, receipt, at)
            rows.append(
                {
                    "credential": receipt.credential,
                    "receipt": receipt.id,
                    "request": receipt.request,
                    "partition": receipt.partition,
                    "group": receipt.group,
                    "signed_at": receipt.occurred,
                    "received_at": receipt.received,
                    "usable": decision.ok,
                    "code": decision.code,
                    "missing": list(decision.missing),
                    "needs": list(decision.needs),
                    "identity": decision.identity,
                    "checks": decision.details["checks"],
                }
            )
        return {
            "at": at,
            "credentials": rows,
            "usable": [row["credential"] for row in rows if row["usable"]],
            "quarantined": [row["credential"] for row in rows if not row["usable"]],
        }

    def credential(self, credential: str, at: int | None = None) -> dict:
        for row in self.credentials(at=at)["credentials"]:
            if row["credential"] == credential:
                return row
        raise EngineError(f"unknown credential: {credential}")

    # -- holder register --------------------------------------------------

    def holders(self, partition: str | None = None, at: int | None = None) -> dict:
        """Current per-person holdings, collapsed across media.

        Two registered media held by one person appear as one ``mediums``
        entry set and count once toward quorum.
        """

        at = self.now if at is None else at
        rows: dict[tuple[str, str], dict] = {}
        for holding in self.fixtures.holdings:
            group = self.groups.get(holding.group)
            if group is None:
                continue
            if partition is not None and group.partition != partition:
                continue
            state = self.register.state_at(holding, at)
            if state is None:
                continue
            key = (holding.group, holding.custodian)
            row = rows.setdefault(
                key,
                {
                    "group": holding.group,
                    "partition": group.partition,
                    "custodian": holding.custodian,
                    "mediums": [],
                    "shares": [],
                    "states": [],
                    "status": "confirmed",
                    "counts_once": True,
                },
            )
            row["mediums"].append(holding.medium)
            row["shares"].append(holding.share)
            row["states"].append(
                {
                    "holding": holding.id,
                    "status": state.status,
                    "observed": state.observed,
                }
            )
            if state.status != "confirmed":
                row["status"] = state.status

        out = []
        for row in rows.values():
            row["mediums"] = sorted(set(row["mediums"]))
            row["shares"] = sorted(set(row["shares"]))
            row["multiple_media"] = len(row["mediums"]) > 1
            out.append(row)
        out.sort(key=lambda row: (row["partition"], row["group"], row["custodian"]))
        return {
            "at": at,
            "partition": partition,
            "holders": out,
            "note": "a custodian counts once per group even with several registered media",
        }

    # -- destruction ------------------------------------------------------

    def _old_requests(
        self, partition: str, activation: Activation, at: int
    ) -> list[IssuanceRequest]:
        cutoff = activation.effective_at if activation.effective_at is not None else at
        return sorted(
            (
                row
                for row in self.fixtures.issuance
                if row.partition == partition and row.requested <= cutoff
            ),
            key=lambda row: (row.requested, row.id),
        )

    def _old_request_disposition(self, request: IssuanceRequest, at: int) -> dict:
        receipts = self._known(self._receipts_for(request.id), at)
        terminal = self._latest_terminal(receipts)
        if terminal is None:
            latest = self._latest(receipts)
            return {
                "request": request.id,
                "resolved": False,
                "state": latest.state if latest else "no-receipt",
                "receipt": latest.id if latest else None,
                "credential": None,
                "credential_usable": None,
                "requires": NEEDS_ORIGINAL_SIGNER_PROOF,
            }
        verification = (
            self._verify_receipt(request, terminal, at)
            if terminal.state == "issued"
            else None
        )
        return {
            "request": request.id,
            "resolved": True,
            "state": terminal.state,
            "receipt": terminal.id,
            "credential": terminal.credential,
            "credential_usable": verification.ok if verification else None,
            "credential_code": verification.code if verification else None,
            "requires": None,
        }

    def destruction_readiness(
        self,
        partition: str,
        old_group: str | None = None,
        new_group: str | None = None,
        at: int | None = None,
        requested: int | None = None,
    ) -> Decision:
        at = self.now if at is None else at
        groups = self._partition_groups(partition)
        base = groups[0]
        activation = self.activation(partition, at)
        old_id = old_group or activation.from_group or base.id
        new_id = new_group or activation.to_group
        if new_id is None:
            new = self._group(base.id)
            new_id = new.id
        else:
            new = self._group(new_id)
        old = self._group(old_id)
        if old.partition != partition or new.partition != partition:
            raise EngineError("old and new groups must belong to the partition")

        activation_ok = activation.confirmed and activation.to_group == new_id
        target_capacity = self.group_capacity(new_id, at)
        dispositions = [
            self._old_request_disposition(row, at)
            for row in self._old_requests(partition, activation, at)
        ]
        unresolved = [row["request"] for row in dispositions if not row["resolved"]]
        quarantined = [
            row["credential"]
            for row in dispositions
            if row["resolved"] and row["credential_usable"] is False
        ]

        conditions = [
            {
                "code": "NEW_GROUP_ACTIVATED",
                "ok": activation_ok,
                "detail": {
                    "activation": activation.as_dict(),
                    "expected_to_group": new_id,
                },
            },
            {
                "code": "OLD_GROUP_IS_PREVIOUS",
                "ok": old.id in {base.id, activation.from_group},
                "detail": {
                    "old_group": old.id,
                    "base_group": base.id,
                    "activation_from": activation.from_group,
                },
            },
            {
                "code": "NEW_GROUP_CAPABLE",
                "ok": target_capacity.met and not target_capacity.unreachable_custodians,
                "detail": self._quorum_payload(target_capacity),
            },
            {
                "code": "OLD_REQUESTS_ACCOUNTED",
                "ok": not unresolved,
                "detail": {
                    "requests": dispositions,
                    "unresolved": unresolved,
                },
            },
        ]
        if requested is not None:
            conditions.append(
                {
                    "code": "REQUEST_NOT_PREMATURE",
                    "ok": activation.effective_at is not None
                    and requested >= activation.effective_at,
                    "detail": {
                        "requested": requested,
                        "activation_effective_at": activation.effective_at,
                    },
                }
            )

        clearance = all(item["ok"] for item in conditions)
        missing = tuple(item["code"] for item in conditions if not item["ok"])
        return Decision(
            code="DESTRUCTION_CLEARANCE_GRANTED" if clearance else "DESTRUCTION_CLEARANCE_DENIED",
            ok=clearance,
            subject=partition,
            partition=partition,
            group=new_id,
            missing=missing,
            owner=OWNER_ORIGINAL_SIGNER if not clearance else None,
            needs=(NEEDS_ORIGINAL_SIGNER_PROOF,) if not clearance else (),
            details={
                "partition": partition,
                "at": at,
                "old_group": old.id,
                "new_group": new_id,
                "activation": activation.as_dict(),
                "conditions": conditions,
                "clearance_ok": clearance,
                "old_requests": dispositions,
                "quarantined_old_credentials": quarantined,
                "note": (
                    "clearance only permits submitting a permanent-destruction "
                    "approval; it is not proof that the vault destroyed anything"
                ),
            },
        )

    def destruction_status(self, lifecycle_id: str, at: int | None = None) -> Decision:
        at = self.now if at is None else at
        try:
            life = self.lifecycle[lifecycle_id]
        except KeyError as exc:
            raise EngineError(f"unknown lifecycle request: {lifecycle_id}") from exc
        if life.action != "destroy":
            raise EngineError(f"{lifecycle_id} is not a destruction request")

        readiness = self.destruction_readiness(
            life.partition,
            old_group=life.from_group,
            new_group=life.to_group,
            at=at,
            requested=life.requested,
        )
        receipts = self._known(self._receipts_for(life.id), at)
        terminal = self._latest_terminal(receipts)
        latest = self._latest(receipts)

        if terminal is not None and terminal.state == "destroyed":
            outcome = "DESTROYED"
            outcome_receipt = terminal
        elif terminal is not None and terminal.state == "rejected":
            outcome = "DESTRUCTION_REJECTED"
            outcome_receipt = terminal
        elif latest is not None and latest.state == "unknown":
            outcome = "UNKNOWN"
            outcome_receipt = latest
        elif latest is not None and latest.state == "ready":
            outcome = "READY"
            outcome_receipt = latest
        else:
            outcome = "NOT_ATTEMPTED"
            outcome_receipt = None

        incident = outcome == "DESTROYED" and not readiness.ok
        clearance_at_destruction = readiness
        if outcome == "DESTROYED" and readiness.ok:
            # Re-check clearance against the state that existed when the vault
            # actually destroyed the shares, not only against today's view.
            clearance_at_destruction = self.destruction_readiness(
                life.partition,
                old_group=life.from_group,
                new_group=life.to_group,
                at=outcome_receipt.occurred,
                requested=life.requested,
            )
            incident = not clearance_at_destruction.ok
        review_needs: list[str] = []
        owner: str | None = None
        if incident:
            code = DESTRUCTION_WITHOUT_CLEARANCE
            review_needs.append(NEEDS_SECURITY_REVIEW)
            owner = OWNER_SECURITY
            if not clearance_at_destruction.ok:
                review_needs.append(NEEDS_ORIGINAL_SIGNER_PROOF)
        elif outcome in {"UNKNOWN", "READY"}:
            code = DESTRUCTION_PENDING
            review_needs.append(NEEDS_VAULT_RECEIPT)
            owner = OWNER_VAULT
            if not readiness.ok:
                review_needs.append(NEEDS_ORIGINAL_SIGNER_PROOF)
        elif outcome == "DESTRUCTION_REJECTED":
            code = DESTRUCTION_REJECTED
            review_needs.append(NEEDS_VAULT_RECEIPT)
            owner = OWNER_VAULT
            if not readiness.ok:
                review_needs.append(NEEDS_ORIGINAL_SIGNER_PROOF)
        elif not readiness.ok:
            code = DESTRUCTION_BLOCKED
            review_needs.append(NEEDS_ORIGINAL_SIGNER_PROOF)
            owner = OWNER_ORIGINAL_SIGNER
        elif outcome == "DESTROYED":
            code = DESTRUCTION_CONFIRMED
        else:
            code = DESTRUCTION_CLEARED

        return Decision(
            code=code,
            ok=readiness.ok and not incident,
            subject=lifecycle_id,
            partition=life.partition,
            group=life.to_group,
            missing=(
                clearance_at_destruction.missing if incident else readiness.missing
            ),
            owner=owner,
            needs=tuple(dict.fromkeys(review_needs)),
            details={
                "lifecycle": {
                    "id": life.id,
                    "signer": life.signer,
                    "partition": life.partition,
                    "from_group": life.from_group,
                    "to_group": life.to_group,
                    "action": life.action,
                    "requested": life.requested,
                },
                "readiness": readiness.details,
                "clearance_at_destruction": clearance_at_destruction.details,
                "clearance_ok": readiness.ok,
                "vault_outcome": outcome,
                "vault_receipt": (
                    self._receipt_payload(outcome_receipt) if outcome_receipt else None
                ),
                "vault_receipts": [
                    self._receipt_payload(row)
                    for row in sorted(receipts, key=lambda row: (row.occurred, row.id))
                ],
                "incident": incident,
                "hold_for_review": outcome in {"UNKNOWN", "READY"}
                or (not readiness.ok),
                "note": (
                    "a management-side lifecycle request is not proof of "
                    "destruction; only a definitive vault receipt is"
                ),
            },
        )

    def destruction_requests(self, at: int | None = None) -> list[Decision]:
        return [
            self.destruction_status(row.id, at=at)
            for row in sorted(self.fixtures.lifecycle, key=lambda row: row.id)
            if row.action == "destroy"
        ]

    # -- review queue -----------------------------------------------------

    def review_queue(self, at: int | None = None) -> dict:
        at = self.now if at is None else at
        items: list[dict] = []

        partitions: list[dict] = []
        for partition in sorted({group.partition for group in self.groups.values()}):
            status = self.partition_status(partition, at=at)
            activation = self.activation(partition, at)
            partitions.append(
                {
                    "partition": partition,
                    "available": status.ok,
                    "effective_group": status.group,
                    "missing": list(status.missing),
                    "takeover_missing": status.details["takeover"]["missing"],
                    "activation_state": activation.state,
                }
            )
            if activation.request_id and not activation.confirmed:
                items.append(
                    {
                        "kind": "activation",
                        "subject": activation.request_id,
                        "partition": partition,
                        "state": activation.state,
                        "owner": OWNER_VAULT,
                        "needs": [NEEDS_VAULT_RECEIPT],
                        "detail": activation.detail,
                    }
                )

        for request in sorted(self.fixtures.issuance, key=lambda row: row.id):
            decision = self.request_status(request.id, at=at)
            if decision.code in {VERIFIED, READY_TO_SIGN}:
                continue
            needs = list(decision.needs)
            if not needs:
                needs = [NEEDS_VAULT_RECEIPT]
            items.append(
                {
                    "kind": "issuance",
                    "subject": request.id,
                    "partition": request.partition,
                    "state": decision.code,
                    "owner": decision.owner,
                    "needs": needs,
                    "detail": decision.details.get("note", decision.code),
                }
            )

        for row in self.credentials(at=at)["credentials"]:
            if row["usable"]:
                continue
            items.append(
                {
                    "kind": "credential",
                    "subject": row["credential"],
                    "partition": row["partition"],
                    "state": row["code"],
                    "owner": OWNER_ORIGINAL_SIGNER,
                    "needs": [NEEDS_CREDENTIAL_QUARANTINE],
                    "detail": f"received credential is not usable ({row['code']})",
                }
            )

        for life in sorted(self.fixtures.lifecycle, key=lambda row: row.id):
            if life.action != "destroy":
                continue
            decision = self.destruction_status(life.id, at=at)
            if decision.code == DESTRUCTION_CLEARED:
                continue
            needs = list(decision.needs) or [NEEDS_VAULT_RECEIPT]
            items.append(
                {
                    "kind": "destruction",
                    "subject": life.id,
                    "partition": life.partition,
                    "state": decision.code,
                    "owner": decision.owner,
                    "needs": needs,
                    "detail": (
                        "destruction happened without established clearance"
                        if decision.details["incident"]
                        else "destruction clearance is not established"
                    ),
                }
            )

        return {
            "at": at,
            "partitions": partitions,
            "items": items,
            "needs_original_signer": [
                item for item in items if NEEDS_ORIGINAL_SIGNER_PROOF in item["needs"]
            ],
            "needs_vault_receipt": [
                item for item in items if NEEDS_VAULT_RECEIPT in item["needs"]
            ],
        }


def load_engine(path: str | Path, now: int | None = None) -> Engine:
    return Engine.from_directory(path, now=now)
