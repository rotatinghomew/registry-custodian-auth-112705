import json
import tempfile
import unittest
from pathlib import Path

from escrow_admin import EngineError
from escrow_admin.model import FixtureError
from escrow_admin.session import WorkspaceSession
from escrow_admin.store import Workspace

from fixtures_builder import FEEDS


class WorkspaceOverlay(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "workspace.json"
        self.session = WorkspaceSession(FEEDS, workspace=self.path, now=60)

    def tearDown(self):
        self._tmp.cleanup()

    def test_empty_workspace_matches_base(self):
        self.assertEqual(self.session.merged, self.session.fixtures)

    def test_new_issuance_is_pending_and_identity_bound(self):
        request = self.session.request_issuance(
            partition="north",
            organization="stock-a",
            subject="employee-11",
            requested=58,
        )
        self.session.save()
        engine = self.session.engine()
        status = engine.request_status(request.id)
        self.assertEqual(status.code, "NO_WITNESSES")
        self.assertEqual(status.missing, ("NO_WITNESSES",))
        self.assertEqual(status.identity["subject"], "employee-11")
        self.assertEqual(status.identity["organization"], "stock-a")
        self.assertEqual(status.partition, "north")

    def test_issuance_rejects_unknown_partition_or_signer(self):
        with self.assertRaises(EngineError):
            self.session.request_issuance(
                partition="west", organization="o", subject="s", requested=60
            )
        with self.assertRaises(EngineError):
            self.session.request_issuance(
                partition="north",
                organization="o",
                subject="s",
                requested=60,
                signer="someone-else",
            )

    def test_new_holding_can_complete_quorum(self):
        issue = self.session.request_issuance(
            partition="north", organization="stock-a", subject="employee-12", requested=56
        )
        self.session.record_holding(
            group="gr-n2",
            custodian="u11",
            share="s24",
            medium="chip-24",
            status="confirmed",
            observed=57,
            holding_id="hs-w-1",
        )
        self.session.record_witness(
            custodian="u11",
            group="gr-n2",
            holding="hs-w-1",
            request=issue.id,
            verified_at=58,
            witness_id="wi-w-1",
        )
        engine = self.session.engine()
        self.assertEqual(engine.group_capacity("gr-n2").distinct_people, 3)
        self.assertEqual(engine.request_status(issue.id).code, "QUORUM_SHORT")

    def test_personnel_change_reports_share_lost(self):
        before = self.session.engine().group_capacity("gr-n2")
        self.assertTrue(before.met)
        self.session.record_holding(
            group="gr-n2",
            custodian="u9",
            share="s21",
            medium="chip-21",
            status="lost",
            observed=59,
        )
        self.session.record_holding(
            group="gr-n2",
            custodian="u9",
            share="s22",
            medium="chip-22",
            status="lost",
            observed=59,
        )
        engine = self.session.engine()
        after = engine.group_capacity("gr-n2")
        self.assertFalse(after.met)
        north = engine.partition_status("north")
        self.assertEqual(north.code, "PARTITION_UNAVAILABLE")
        south = engine.partition_status("south")
        self.assertEqual(south.code, "PARTITION_AVAILABLE")

    def test_witness_must_match_registered_holder(self):
        issue = self.session.request_issuance(
            partition="north", organization="o", subject="s", requested=56
        )
        with self.assertRaises(EngineError):
            self.session.record_witness(
                custodian="u11",
                group="gr-n2",
                holding="hs-3",
                request=issue.id,
                verified_at=58,
            )

    def test_witness_requires_known_request(self):
        with self.assertRaises(EngineError):
            self.session.record_witness(
                custodian="u9",
                group="gr-n2",
                holding="hs-3",
                request="no-such-request",
                verified_at=58,
            )

    def test_rotation_must_start_from_serving_group(self):
        with self.assertRaises(EngineError):
            self.session.request_rotation(
                partition="north",
                from_group="gr-n1",
                to_group="gr-n2",
                signer="issuer-main",
                requested=60,
            )

    def test_rotation_rejects_retired_target(self):
        with self.assertRaises(EngineError):
            self.session.request_rotation(
                partition="south",
                from_group="gr-s2",
                to_group="gr-s1",
                signer="issuer-main",
                requested=60,
            )

    def test_import_receipts_is_validated(self):
        issue = self.session.request_issuance(
            partition="north", organization="o", subject="s", requested=56
        )
        self.session.save()
        export = Path(self._tmp.name) / "receipts.json"
        export.write_text(
            json.dumps(
                [
                    {
                        "id": "vr-new",
                        "partition": "north",
                        "group": "gr-n2",
                        "request": issue.id,
                        "state": "issued",
                        "credential": "cred-new",
                        "occurred": 59,
                        "received": 59,
                    }
                ]
            )
        )
        rows = self.session.import_receipts(export)
        self.assertEqual(rows[0].id, "vr-new")
        credential = self.session.engine().credential("cred-new")
        # The new request has no approvals, so the credential is not usable.
        self.assertFalse(credential["usable"])

    def test_import_receipts_rejects_duplicates(self):
        export = Path(self._tmp.name) / "receipts.json"
        export.write_text(
            json.dumps(
                [
                    {
                        "id": "vr-1",
                        "partition": "north",
                        "group": "gr-n2",
                        "request": "sw-n",
                        "state": "ready",
                        "credential": None,
                        "occurred": 33,
                        "received": 35,
                    }
                ]
            )
        )
        with self.assertRaises(EngineError):
            self.session.import_receipts(export)

    def test_workspace_never_overwrites_feeds(self):
        before = (FEEDS / "holdings.json").read_bytes()
        self.session.request_issuance(
            partition="north", organization="o", subject="s", requested=56
        )
        self.session.record_holding(
            group="gr-n2",
            custodian="u12",
            share="s25",
            medium="chip-25",
            status="confirmed",
            observed=57,
        )
        self.session.save()
        self.assertEqual((FEEDS / "holdings.json").read_bytes(), before)
        self.assertTrue(self.path.exists())

    def test_workspace_persists_across_sessions(self):
        self.session.request_issuance(
            partition="north", organization="stock-a", subject="employee-13", requested=56
        )
        self.session.save()
        reopened = WorkspaceSession(FEEDS, workspace=self.path, now=60)
        subjects = {
            row.subject
            for row in reopened.merged.issuance
            if row.partition == "north"
        }
        self.assertIn("employee-13", subjects)

    def test_malformed_workspace_is_rejected(self):
        self.path.write_text("{not json")
        with self.assertRaises(FixtureError):
            Workspace.load(self.path)

    def test_workspace_rows_must_match_schema(self):
        self.path.write_text(
            json.dumps({"issuance": [{"id": "x", "partition": "north"}]})
        )
        with self.assertRaises(FixtureError):
            Workspace.load(self.path)


class WorkspaceMerge(unittest.TestCase):
    def test_merge_validates_cross_source_references(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workspace.json"
            session = WorkspaceSession(FEEDS, workspace=path, now=60)
            # A receipt citing a request that does not exist must not merge.
            from escrow_admin.model import VaultReceipt

            session.workspace = session.workspace.add_receipts(
                (
                    VaultReceipt(
                        id="vr-bad",
                        partition="north",
                        group="gr-n2",
                        request="missing",
                        state="issued",
                        credential="cred-x",
                        occurred=60,
                        received=60,
                    ),
                )
            )
            with self.assertRaises(Exception):
                session.merged


class WorkspaceServesReadApi(unittest.TestCase):
    def test_api_sees_workspace_requests(self):
        from escrow_admin.api import Api

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workspace.json"
            session = WorkspaceSession(FEEDS, workspace=path, now=60)
            request = session.request_issuance(
                partition="north",
                organization="stock-a",
                subject="employee-15",
                requested=56,
            )
            session.save()
            api = Api(FEEDS, workspace=path)
            status, payload = api.handle("/requests", {})
            self.assertEqual(status, 200)
            ids = {row["subject"] for row in payload["requests"]}
            self.assertIn(request.id, ids)
            status, payload = api.handle(f"/requests/{request.id}", {})
            self.assertEqual(payload["identity"]["subject"], "employee-15")


class WorkspaceCliRoundTrip(unittest.TestCase):
    def test_cli_reads_back_recorded_operations(self):
        import io
        from contextlib import redirect_stdout

        from escrow_admin import cli

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workspace.json"
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli.main(
                    [
                        "--feeds",
                        str(FEEDS),
                        "--workspace",
                        str(path),
                        "issue",
                        "--partition",
                        "north",
                        "--organization",
                        "stock-a",
                        "--subject",
                        "employee-16",
                        "--requested",
                        "56",
                    ]
                )
            self.assertEqual(code, 0)
            request_id = json.loads(out.getvalue())["recorded"]["id"]

            out = io.StringIO()
            with redirect_stdout(out):
                code = cli.main(
                    [
                        "--feeds",
                        str(FEEDS),
                        "--workspace",
                        str(path),
                        "requests",
                        request_id,
                    ]
                )
            self.assertEqual(code, 0)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["identity"]["subject"], "employee-16")


if __name__ == "__main__":
    unittest.main()
