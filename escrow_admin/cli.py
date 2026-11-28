"""Command-line views and workspace operations for the drill.

Read commands only evaluate the delivered feeds (plus any local workspace).
Write commands append to a separate workspace file; they never touch ``feeds``
and they never submit anything to the vault.
"""

from __future__ import annotations

import argparse
import json
import sys

from .engine import Engine, EngineError
from .model import FixtureError
from .session import WorkspaceSession


def _emit(payload) -> None:
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


def _engine(args) -> Engine:
    # Read commands see the same merged view as write commands: the delivered
    # feeds plus any operations already recorded in the local workspace.
    return WorkspaceSession(
        args.feeds, workspace=args.workspace, now=args.at
    ).engine()


def _session(args) -> WorkspaceSession:
    return WorkspaceSession(args.feeds, workspace=args.workspace, now=args.at)


def cmd_partitions(args) -> None:
    engine = _engine(args)
    if args.partition:
        _emit(engine.partition_status(args.partition, at=args.at).as_dict())
        return
    _emit({"at": engine.now, "partitions": [d.as_dict() for d in engine.partitions(at=args.at)]})


def cmd_readiness(args) -> None:
    engine = _engine(args)
    _emit(
        engine.rotation_readiness(
            args.partition, to_group=args.target, at=args.at
        ).as_dict()
    )


def cmd_requests(args) -> None:
    engine = _engine(args)
    if args.request_id:
        _emit(engine.request_status(args.request_id, at=args.at).as_dict())
        return
    _emit(
        {
            "at": engine.now,
            "requests": [
                engine.request_status(row.id, at=args.at).as_dict()
                for row in sorted(engine.fixtures.issuance, key=lambda row: row.id)
            ],
        }
    )


def cmd_credentials(args) -> None:
    engine = _engine(args)
    if args.credential:
        _emit(engine.credential(args.credential, at=args.at))
        return
    _emit(engine.credentials(at=args.at))


def cmd_holders(args) -> None:
    engine = _engine(args)
    _emit(engine.holders(partition=args.partition, at=args.at))


def cmd_destruction(args) -> None:
    engine = _engine(args)
    if args.lifecycle_id:
        _emit(engine.destruction_status(args.lifecycle_id, at=args.at).as_dict())
        return
    _emit(
        {
            "at": engine.now,
            "destructions": [d.as_dict() for d in engine.destruction_requests(at=args.at)],
        }
    )


def cmd_review(args) -> None:
    engine = _engine(args)
    _emit(engine.review_queue(at=args.at))


def cmd_rotate(args) -> None:
    session = _session(args)
    request = session.request_rotation(
        partition=args.partition,
        from_group=args.from_group,
        to_group=args.to_group,
        signer=args.signer,
        requested=args.requested,
    )
    session.save()
    engine = session.engine()
    _emit(
        {
            "recorded": dict(request.__dict__),
            "workspace": str(session.workspace.path),
            "note": (
                "recorded locally only; the outage window stays open until the "
                "vault exports an activation receipt"
            ),
            "readiness": engine.rotation_readiness(
                args.partition, to_group=args.to_group
            ).as_dict(),
        }
    )


def cmd_holding(args) -> None:
    session = _session(args)
    row = session.record_holding(
        group=args.group,
        custodian=args.custodian,
        share=args.share,
        medium=args.medium,
        status=args.status,
        observed=args.observed,
        holding_id=args.holding_id,
    )
    session.save()
    engine = session.engine()
    _emit(
        {
            "recorded": dict(row.__dict__),
            "workspace": str(session.workspace.path),
            "quorum": engine.group_capacity(args.group).distinct_people,
        }
    )


def cmd_witness(args) -> None:
    session = _session(args)
    row = session.record_witness(
        custodian=args.custodian,
        group=args.group,
        holding=args.holding,
        request=args.request,
        verified_at=args.verified_at,
        witness_id=args.witness_id,
    )
    session.save()
    engine = session.engine()
    _emit(
        {
            "recorded": dict(row.__dict__),
            "workspace": str(session.workspace.path),
            "request": engine.request_status(args.request).as_dict(),
        }
    )


def cmd_issue(args) -> None:
    session = _session(args)
    row = session.request_issuance(
        partition=args.partition,
        organization=args.organization,
        subject=args.subject,
        purpose=args.purpose,
        requested=args.requested,
        signer=args.signer,
    )
    session.save()
    engine = session.engine()
    _emit(
        {
            "recorded": dict(row.__dict__),
            "workspace": str(session.workspace.path),
            "status": engine.request_status(row.id).as_dict(),
        }
    )


def cmd_import_receipts(args) -> None:
    session = _session(args)
    rows = session.import_receipts(args.receipts_file)
    session.save()
    engine = session.engine()
    _emit(
        {
            "imported": [dict(row.__dict__) for row in rows],
            "workspace": str(session.workspace.path),
            "credentials": engine.credentials()["credentials"],
        }
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="escrow-admin",
        description=(
            "Read-only views plus guarded local recording for escrow "
            "signing-group rotation drills"
        ),
    )
    parser.add_argument("--feeds", default="feeds", help="directory holding the JSON feeds")
    parser.add_argument(
        "--at",
        type=int,
        default=None,
        help="evaluate the world at this minute offset (default: latest record)",
    )
    parser.add_argument(
        "--workspace",
        default="var/workspace.json",
        help="local overlay for new operations (never inside feeds/)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("partitions", help="per-partition availability and takeover state")
    p.add_argument("partition", nargs="?")
    p.set_defaults(func=cmd_partitions)

    p = sub.add_parser("readiness", help="can a target group take over a partition")
    p.add_argument("partition")
    p.add_argument("--target", default=None)
    p.set_defaults(func=cmd_readiness)

    p = sub.add_parser("requests", help="issuance request outcomes")
    p.add_argument("request_id", nargs="?")
    p.set_defaults(func=cmd_requests)

    p = sub.add_parser("credentials", help="received credentials and usability")
    p.add_argument("credential", nargs="?")
    p.set_defaults(func=cmd_credentials)

    p = sub.add_parser("holders", help="current per-person holdings")
    p.add_argument("--partition", default=None)
    p.set_defaults(func=cmd_holders)

    p = sub.add_parser("destruction", help="destruction clearance and vault outcome")
    p.add_argument("lifecycle_id", nargs="?")
    p.set_defaults(func=cmd_destruction)

    p = sub.add_parser("review", help="items awaiting vault or original-signer evidence")
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("rotate", help="record a new activation request locally")
    p.add_argument("partition")
    p.add_argument("--from-group", required=True)
    p.add_argument("--to-group", required=True)
    p.add_argument("--signer", required=True)
    p.add_argument("--requested", type=int, required=True)
    p.set_defaults(func=cmd_rotate)

    p = sub.add_parser("holding", help="record a share observation or personnel change")
    p.add_argument("--group", required=True)
    p.add_argument("--custodian", required=True)
    p.add_argument("--share", required=True)
    p.add_argument("--medium", required=True)
    p.add_argument(
        "--status",
        default="confirmed",
        choices=["confirmed", "unreachable", "lost", "revoked", "invalid"],
    )
    p.add_argument("--observed", type=int, required=True)
    p.add_argument("--holding-id", default=None)
    p.set_defaults(func=cmd_holding)

    p = sub.add_parser("witness", help="record one manager's verified approval")
    p.add_argument("--custodian", required=True)
    p.add_argument("--group", required=True)
    p.add_argument("--holding", required=True)
    p.add_argument("--request", required=True, dest="request")
    p.add_argument("--verified-at", type=int, required=True)
    p.add_argument("--witness-id", default=None)
    p.set_defaults(func=cmd_witness)

    p = sub.add_parser("issue", help="file a new regional issuance request")
    p.add_argument("--partition", required=True)
    p.add_argument("--organization", required=True)
    p.add_argument("--subject", required=True)
    p.add_argument("--purpose", default="staff")
    p.add_argument("--requested", type=int, required=True)
    p.add_argument("--signer", default=None)
    p.set_defaults(func=cmd_issue)

    p = sub.add_parser(
        "import-receipts", help="import a vault-exported receipt array"
    )
    p.add_argument("receipts_file")
    p.set_defaults(func=cmd_import_receipts)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.func(args)
    except (FixtureError, EngineError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
