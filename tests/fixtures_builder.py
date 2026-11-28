from pathlib import Path

from escrow_admin.model import (
    Fixtures,
    Group,
    Holding,
    IssuanceRequest,
    LifecycleRequest,
    VaultReceipt,
    Witness,
)


ROOT = Path(__file__).resolve().parents[1]
FEEDS = ROOT / "feeds"


def load_fixtures() -> Fixtures:
    return Fixtures.load(FEEDS)


def make_fixtures(
    *,
    groups,
    holdings,
    witnesses=(),
    issuance=(),
    receipts=(),
    lifecycle=(),
) -> Fixtures:
    """Build an in-memory fixture set from plain dictionaries."""

    def build(cls, rows):
        return tuple(cls(**row) for row in rows)

    return Fixtures(
        groups=build(Group, groups),
        holdings=build(Holding, holdings),
        witnesses=build(Witness, witnesses),
        issuance=build(IssuanceRequest, issuance),
        receipts=build(VaultReceipt, receipts),
        lifecycle=build(LifecycleRequest, lifecycle),
        origin="2026-11-27T00:00:00Z",
        time_unit="minute",
        sample_ref="vault_receipts/vr-1",
        sources={},
    )


def two_group_partition(
    *,
    old_status="confirmed",
    new_status="confirmed",
    activation_state=None,
    activation_receipt_at=30,
    witnesses=(),
    issuance=(),
    receipts=(),
    lifecycle=(),
    new_threshold=2,
    extra_holdings=(),
    extra_holdings_new=(),
):
    """A north-like partition with one old and one new group.

    ``activation_state`` may be ``None`` (no request), ``"requested"``,
    ``"ready"``, ``"unknown"``, ``"rejected"`` or ``"activated"``.
    """

    groups = [
        {"id": "g-old", "signer": "signer-1", "partition": "p", "threshold": 2, "starts": 1},
        {"id": "g-new", "signer": "signer-1", "partition": "p", "threshold": new_threshold, "starts": 20},
    ]
    holdings = [
        {"id": "h-olds1", "group": "g-old", "custodian": "a", "share": "s1", "medium": "m1", "status": old_status, "observed": 2},
        {"id": "h-olds2", "group": "g-old", "custodian": "b", "share": "s2", "medium": "m2", "status": "confirmed", "observed": 2},
        {"id": "h-news1", "group": "g-new", "custodian": "c", "share": "s3", "medium": "m3", "status": new_status, "observed": 21},
        {"id": "h-news2", "group": "g-new", "custodian": "d", "share": "s4", "medium": "m4", "status": "confirmed", "observed": 21},
    ]
    holdings.extend(extra_holdings)
    holdings.extend(extra_holdings_new)

    life = list(lifecycle)
    if activation_state is not None:
        life.append(
            {
                "id": "sw-1",
                "signer": "signer-1",
                "partition": "p",
                "from_group": "g-old",
                "to_group": "g-new",
                "action": "activate",
                "requested": 20,
            }
        )
        if activation_state in {"ready", "unknown", "rejected", "activated"}:
            state = {
                "ready": "ready",
                "unknown": "unknown",
                "rejected": "rejected",
                "activated": "activated",
            }[activation_state]
            receipts = [
                *receipts,
                {
                    "id": "vr-sw",
                    "partition": "p",
                    "group": "g-new",
                    "request": "sw-1",
                    "state": state,
                    "credential": None,
                    "occurred": 30,
                    "received": activation_receipt_at,
                },
            ]

    return make_fixtures(
        groups=groups,
        holdings=holdings,
        witnesses=witnesses,
        issuance=issuance,
        receipts=receipts,
        lifecycle=life,
    )


def witness_row(wid, custodian, group, holding, request, verified_at):
    return {
        "id": wid,
        "custodian": custodian,
        "group": group,
        "holding": holding,
        "request": request,
        "verified_at": verified_at,
    }


def issuance_row(rid, partition="p", subject="employee-1", requested=10, signer="signer-1"):
    return {
        "id": rid,
        "partition": partition,
        "signer": signer,
        "organization": "org-a",
        "purpose": "staff",
        "subject": subject,
        "requested": requested,
    }


def issued_receipt(rid, group, request, occurred=25, received=26, credential="cred-1", partition="p"):
    return {
        "id": rid,
        "partition": partition,
        "group": group,
        "request": request,
        "state": "issued",
        "credential": credential,
        "occurred": occurred,
        "received": received,
    }


__all__ = [
    "FEEDS",
    "ROOT",
    "issued_receipt",
    "issuance_row",
    "load_fixtures",
    "make_fixtures",
    "two_group_partition",
    "witness_row",
]
