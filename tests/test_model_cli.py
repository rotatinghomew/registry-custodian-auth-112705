import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from escrow_admin import cli
from escrow_admin.model import FixtureError, Fixtures

from fixtures_builder import FEEDS


def write_feed(directory: Path, name: str, rows) -> None:
    (directory / (name + ".json")).write_text(
        json.dumps(rows, ensure_ascii=False), encoding="utf-8"
    )


class FeedValidation(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "index.json").write_text(
            json.dumps(
                {
                    "time_origin": "2026-11-27T00:00:00Z",
                    "time_unit": "minute",
                    "sample_ref": "groups/g1",
                    "sources": {
                        "groups": "a",
                        "holdings": "b",
                        "witnesses": "c",
                        "issuance": "d",
                        "vault_receipts": "e",
                        "lifecycle_requests": "f",
                    },
                }
            ),
            encoding="utf-8",
        )
        write_feed(
            self.root,
            "groups",
            [{"id": "g1", "signer": "s", "partition": "p", "threshold": 2, "starts": 1}],
        )
        write_feed(
            self.root,
            "holdings",
            [
                {
                    "id": "h1",
                    "group": "g1",
                    "custodian": "a",
                    "share": "x",
                    "medium": "m",
                    "status": "confirmed",
                    "observed": 1,
                }
            ],
        )
        write_feed(self.root, "witnesses", [])
        write_feed(self.root, "issuance", [])
        write_feed(self.root, "vault_receipts", [])
        write_feed(self.root, "lifecycle_requests", [])

    def tearDown(self):
        self._tmp.cleanup()

    def test_minimal_valid_fixture_loads(self):
        fixtures = Fixtures.load(self.root)
        self.assertEqual(len(fixtures.groups), 1)

    def test_unknown_group_is_rejected(self):
        write_feed(
            self.root,
            "holdings",
            [
                {
                    "id": "h1",
                    "group": "ghost",
                    "custodian": "a",
                    "share": "x",
                    "medium": "m",
                    "status": "confirmed",
                    "observed": 1,
                }
            ],
        )
        with self.assertRaises(FixtureError):
            Fixtures.load(self.root)

    def test_duplicate_ids_are_rejected(self):
        row = {
            "id": "h1",
            "group": "g1",
            "custodian": "a",
            "share": "x",
            "medium": "m",
            "status": "confirmed",
            "observed": 1,
        }
        write_feed(self.root, "holdings", [row, dict(row)])
        with self.assertRaises(FixtureError):
            Fixtures.load(self.root)

    def test_extra_field_is_rejected(self):
        write_feed(
            self.root,
            "holdings",
            [
                {
                    "id": "h1",
                    "group": "g1",
                    "custodian": "a",
                    "share": "x",
                    "medium": "m",
                    "status": "confirmed",
                    "observed": 1,
                    "extra": True,
                }
            ],
        )
        with self.assertRaises(FixtureError):
            Fixtures.load(self.root)

    def test_missing_file_is_reported(self):
        (self.root / "witnesses.json").unlink()
        with self.assertRaises(FixtureError):
            Fixtures.load(self.root)

    def test_receipt_citing_unknown_request_is_rejected(self):
        write_feed(
            self.root,
            "vault_receipts",
            [
                {
                    "id": "r1",
                    "partition": "p",
                    "group": "g1",
                    "request": "nope",
                    "state": "activated",
                    "credential": None,
                    "occurred": 1,
                    "received": 2,
                }
            ],
        )
        with self.assertRaises(FixtureError):
            Fixtures.load(self.root)


class Cli(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_partitions(self):
        code, out, _ = self.run_cli("--feeds", str(FEEDS), "partitions")
        self.assertEqual(code, 0)
        payload = json.loads(out)
        codes = {row["subject"]: row["code"] for row in payload["partitions"]}
        self.assertEqual(codes, {"north": "PARTITION_AVAILABLE", "south": "PARTITION_AVAILABLE"})

    def test_request(self):
        code, out, _ = self.run_cli("--feeds", str(FEEDS), "requests", "fs-2")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["code"], "HELD_ACROSS_SWITCH")

    def test_review(self):
        code, out, _ = self.run_cli("--feeds", str(FEEDS), "review")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["items"])

    def test_error_exit_code(self):
        code, _, err = self.run_cli("--feeds", str(FEEDS), "partitions", "nowhere")
        self.assertEqual(code, 2)
        self.assertIn("unknown partition", err)

    def test_time_travel_flag(self):
        code, out, _ = self.run_cli(
            "--feeds", str(FEEDS), "--at", "38", "partitions", "north"
        )
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["group"], "gr-n1")
        self.assertIn("SWITCH_RESULT_UNKNOWN", payload["missing"])


if __name__ == "__main__":
    unittest.main()
