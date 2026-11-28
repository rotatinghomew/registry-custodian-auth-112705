"""Read-only engine plus a guarded local workspace for new drill operations."""

from __future__ import annotations

from pathlib import Path

from .engine import Engine, EngineError
from .model import (
    Fixtures,
    Holding,
    IssuanceRequest,
    LifecycleRequest,
    VaultReceipt,
    Witness,
)
from .store import DEFAULT_WORKSPACE, Workspace, load_receipts_file, next_id


class WorkspaceSession:
    """Combines the delivered fixtures with an operator's local overlay.

    No method here talks to the vault.  Uploading a receipt means importing a
    file the vault exported; it does not create a vault result.
    """

    def __init__(
        self,
        feeds: str | Path,
        workspace: str | Path | None = None,
        now: int | None = None,
    ):
        self.fixtures = Fixtures.load(feeds)
        self.workspace = Workspace.load(workspace or DEFAULT_WORKSPACE)
        self.now = now

    @property
    def merged(self) -> Fixtures:
        return self.workspace.merge(self.fixtures)

    def engine(self) -> Engine:
        return Engine(self.merged, now=self.now)

    def save(self) -> None:
        self.workspace.save()

    # -- new rotation -----------------------------------------------------

    def request_rotation(
        self,
        *,
        partition: str,
        from_group: str,
        to_group: str,
        signer: str,
        requested: int,
    ) -> LifecycleRequest:
        fixtures = self.merged
        groups = {group.id: group for group in fixtures.groups}
        for group_id in (from_group, to_group):
            if group_id not in groups:
                raise EngineError(f"unknown group: {group_id}")
            if groups[group_id].partition != partition:
                raise EngineError(
                    f"group {group_id} does not belong to partition {partition}"
                )
        if from_group == to_group:
            raise EngineError("rotation needs two different groups")
        if (signer, partition) not in {
            (group.signer, group.partition) for group in fixtures.groups
        }:
            raise EngineError(f"{signer} is not a signer for {partition}")

        current = Engine(fixtures, now=requested).group_at(
            partition, requested, known_by=requested
        )
        if from_group != current.id:
            raise EngineError(
                f"partition {partition} uses {current.id} at t={requested}; "
                f"a new rotation must start from the group still in service"
            )
        retired = {
            row.from_group
            for row in fixtures.lifecycle
            if row.partition == partition and row.action == "activate"
        }
        if to_group in retired:
            raise EngineError(
                f"group {to_group} has already been retired in {partition}; "
                "reactivating it would need a fresh share provisioning, "
                "not a rotation"
            )

        lifecycle_ids = {row.id for row in fixtures.lifecycle}
        request = LifecycleRequest(
            id=_next_free("sw", lifecycle_ids),
            signer=signer,
            partition=partition,
            from_group=from_group,
            to_group=to_group,
            action="activate",
            requested=requested,
        )
        self.workspace = self.workspace.add_rotation(request)
        return request

    # -- personnel changes ------------------------------------------------

    def record_holding(
        self,
        *,
        group: str,
        custodian: str,
        share: str,
        medium: str,
        status: str,
        observed: int,
        holding_id: str | None = None,
    ) -> Holding:
        if status not in {"confirmed", "unreachable", "lost", "revoked", "invalid"}:
            raise EngineError(f"unknown holding status: {status}")
        fixtures = self.merged
        if group not in {row.id for row in fixtures.groups}:
            raise EngineError(f"unknown group: {group}")
        existing = {row.id for row in fixtures.holdings}
        holding = Holding(
            id=holding_id or _next_free("hs", existing, "hs-w"),
            group=group,
            custodian=custodian,
            share=share,
            medium=medium,
            status=status,
            observed=observed,
        )
        # A reassignment is expressed as a new observation of the same share,
        # so the previous holder stops counting from ``observed`` onward.
        self.workspace = self.workspace.add_holding(holding)
        return holding

    def record_witness(
        self,
        *,
        custodian: str,
        group: str,
        holding: str,
        request: str,
        verified_at: int,
        witness_id: str | None = None,
    ) -> Witness:
        fixtures = self.merged
        if request not in {row.id for row in fixtures.issuance}:
            raise EngineError(f"unknown issuance request: {request}")
        holding_row = next(
            (row for row in fixtures.holdings if row.id == holding), None
        )
        if holding_row is None:
            raise EngineError(f"unknown holding: {holding}")
        if (holding_row.custodian, holding_row.group) != (custodian, group):
            raise EngineError(
                f"holding {holding} belongs to {holding_row.custodian}/"
                f"{holding_row.group}, not {custodian}/{group}"
            )
        existing = {row.id for row in fixtures.witnesses}
        witness = Witness(
            id=witness_id or _next_free("wi", existing, "wi-w"),
            custodian=custodian,
            group=group,
            holding=holding,
            request=request,
            verified_at=verified_at,
        )
        self.workspace = self.workspace.add_witness(witness)
        return witness

    # -- regional issuance ------------------------------------------------

    def request_issuance(
        self,
        *,
        partition: str,
        organization: str,
        subject: str,
        purpose: str = "staff",
        requested: int,
        signer: str | None = None,
    ) -> IssuanceRequest:
        fixtures = self.merged
        partition_groups = [group for group in fixtures.groups if group.partition == partition]
        if not partition_groups:
            raise EngineError(f"unknown partition: {partition}")
        signer = signer or partition_groups[0].signer
        if not any(
            group.partition == partition and group.signer == signer
            for group in fixtures.groups
        ):
            raise EngineError(f"{signer} does not issue for {partition}")
        if purpose != "staff":
            raise EngineError("this drill only issues staff credentials")

        existing = {row.id for row in fixtures.issuance}
        request = IssuanceRequest(
            id=_next_free("fs", existing, "fs-w"),
            partition=partition,
            signer=signer,
            organization=organization,
            purpose=purpose,
            subject=subject,
            requested=requested,
        )
        self.workspace = self.workspace.add_issuance(request)
        return request

    # -- vault receipts ---------------------------------------------------

    def import_receipts(self, path: str | Path) -> tuple[VaultReceipt, ...]:
        rows = load_receipts_file(path)
        known = {row.id for row in self.merged.receipts}
        duplicates = [row.id for row in rows if row.id in known]
        if duplicates:
            raise EngineError(
                "receipts already known: " + ", ".join(sorted(duplicates))
            )
        # Validate the merged view before persisting anything.
        candidate = self.workspace.add_receipts(rows)
        candidate.merge(self.fixtures)
        self.workspace = candidate
        return rows


def _next_free(prefix: str, existing: set[str], prefix_override: str | None = None) -> str:
    base = prefix_override or prefix
    return next_id(base, existing)


__all__ = ["WorkspaceSession", "next_id"]
