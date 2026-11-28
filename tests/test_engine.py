import unittest

from escrow_admin import Engine, EngineError

from fixtures_builder import (
    issued_receipt,
    issuance_row,
    load_fixtures,
    two_group_partition,
    witness_row,
)


class DeliveredFixtureOutcomes(unittest.TestCase):
    """What the delivered drill data must conclude."""

    @classmethod
    def setUpClass(cls):
        cls.fixtures = load_fixtures()

    def engine(self, now=None):
        return Engine(self.fixtures, now=now)

    def test_both_partitions_serving_from_new_groups(self):
        engine = self.engine()
        north = engine.partition_status("north")
        south = engine.partition_status("south")
        self.assertEqual(north.code, "PARTITION_AVAILABLE")
        self.assertEqual(north.group, "gr-n2")
        self.assertTrue(north.details["activation"]["state"] == "ACTIVATED")
        self.assertEqual(south.code, "PARTITION_AVAILABLE")
        self.assertEqual(south.group, "gr-s2")

    def test_unknown_then_activated_receipt_resolves_at_receipt_time(self):
        engine = self.engine()
        self.assertEqual(engine.activation("north", 34).state, "REQUESTED")
        self.assertEqual(engine.activation("north", 35).state, "READY")
        self.assertEqual(engine.activation("north", 38).state, "UNKNOWN")
        self.assertEqual(engine.activation("north", 41).state, "UNKNOWN")
        activated = engine.activation("north", 42)
        self.assertEqual(activated.state, "ACTIVATED")
        self.assertEqual(activated.effective_at, 41)

    def test_old_group_credential_signed_without_quorum_is_quarantined(self):
        engine = self.engine()
        # u6's share was reported lost at t=35, before the t=36 signature.
        credential = engine.credential("cred-11")
        self.assertFalse(credential["usable"])
        self.assertEqual(credential["code"], "QUORUM_SHORT_AT_SIGNING")
        self.assertIn("credential-quarantine", credential["needs"])
        # The identity binding is still reported unchanged.
        self.assertEqual(credential["identity"]["subject"], "employee-7")
        self.assertEqual(credential["identity"]["organization"], "stock-a")

    def test_south_credential_remains_usable(self):
        engine = self.engine()
        credential = engine.credential("cred-33")
        self.assertTrue(credential["usable"])
        self.assertEqual(credential["code"], "VERIFIED")
        self.assertEqual(credential["identity"]["subject"], "employee-4")
        self.assertEqual(engine.credentials()["usable"], ["cred-33"])

    def test_request_crossing_switch_is_held_with_original_group(self):
        engine = self.engine()
        decision = engine.request_status("fs-2")
        self.assertEqual(decision.code, "HELD_ACROSS_SWITCH")
        self.assertEqual(decision.group, "gr-n1")
        self.assertTrue(decision.details["would_meet_if_rerouted"])
        self.assertIn("original-signer", decision.owner)

    def test_request_before_switch_with_short_quorum_is_not_ready(self):
        engine = self.engine()
        self.assertEqual(engine.request_status("fs-1").code, "QUORUM_SHORT_AT_SIGNING")

    def test_south_request_verified(self):
        engine = self.engine()
        self.assertEqual(engine.request_status("fs-3").code, "VERIFIED")

    def test_two_media_for_one_custodian_count_once(self):
        engine = self.engine()
        capacities = {
            q.group_id: q
            for q in (engine.group_capacity(g, 33) for g in ("gr-n1", "gr-n2"))
        }
        # u5 and u6 were the two people in gr-n1; u6 holds hs-2 only.
        self.assertEqual(capacities["gr-n1"].distinct_people, 2)
        self.assertEqual(capacities["gr-n1"].custodians, ("u5", "u6"))
        north_holders = engine.holders("north")["holders"]
        u9 = next(row for row in north_holders if row["custodian"] == "u9")
        self.assertEqual(u9["shares"], ["s21", "s22"])
        self.assertTrue(u9["multiple_media"])
        self.assertTrue(u9["counts_once"])

    def test_destruction_after_unresolved_request_is_an_incident(self):
        engine = self.engine()
        decision = engine.destruction_status("de-n")
        self.assertEqual(decision.code, "DESTRUCTION_WITHOUT_CLEARANCE")
        self.assertTrue(decision.details["incident"])
        self.assertEqual(decision.details["vault_outcome"], "DESTROYED")
        self.assertIn("security", decision.owner)

    def test_management_request_alone_is_not_destruction_proof(self):
        engine = self.engine(now=50)
        decision = engine.destruction_status("de-n")
        self.assertEqual(decision.details["vault_outcome"], "UNKNOWN")
        self.assertNotEqual(decision.code, "DESTRUCTION_CONFIRMED")
        self.assertTrue(decision.details["hold_for_review"])

    def test_review_queue_names_owner_and_need(self):
        engine = self.engine()
        queue = engine.review_queue()
        subjects = {(item["kind"], item["subject"]) for item in queue["items"]}
        self.assertIn(("issuance", "fs-2"), subjects)
        self.assertIn(("credential", "cred-11"), subjects)
        self.assertIn(("destruction", "de-n"), subjects)
        for item in queue["items"]:
            self.assertTrue(item["owner"])
            self.assertTrue(item["needs"])

    def test_partitions_keep_separate_availability(self):
        # North is still uncertain at t=38 while south is already switched.
        engine = self.engine(now=38)
        north = engine.partition_status("north")
        south = engine.partition_status("south")
        self.assertEqual(north.code, "PARTITION_UNAVAILABLE")
        self.assertEqual(north.group, "gr-n1")
        self.assertIn("SWITCH_RESULT_UNKNOWN", north.missing)
        self.assertEqual(south.code, "PARTITION_AVAILABLE")
        self.assertEqual(south.group, "gr-s2")
        self.assertFalse(engine.partition_status("south").details["takeover"]["missing"])

    def test_lost_share_does_not_stop_a_healthy_partition(self):
        engine = self.engine(now=36)
        north = engine.partition_status("north")
        south = engine.partition_status("south")
        self.assertEqual(north.code, "PARTITION_UNAVAILABLE")
        self.assertEqual(north.missing, ("QUORUM_SHORT",))
        self.assertEqual(south.code, "PARTITION_AVAILABLE")


class EngineSemantics(unittest.TestCase):
    def test_mixed_group_witnesses_never_make_quorum(self):
        fixtures = two_group_partition(
            witnesses=[
                witness_row("w1", "a", "g-old", "h-olds1", "r1", 25),
                witness_row("w2", "c", "g-new", "h-news1", "r1", 25),
            ],
            issuance=[issuance_row("r1")],
        )
        decision = Engine(fixtures).request_status("r1")
        self.assertEqual(decision.code, "MIXED_GROUP_EVIDENCE")
        self.assertFalse(decision.ok)

    def test_two_media_by_one_person_cannot_satisfy_threshold(self):
        fixtures = two_group_partition(
            witnesses=[
                witness_row("w1", "a", "g-old", "h-olds1", "r1", 5),
                witness_row("w2", "a", "g-old", "h-olds1", "r1", 6),
            ],
            issuance=[issuance_row("r1")],
        )
        decision = Engine(fixtures).request_status("r1")
        self.assertEqual(decision.code, "QUORUM_SHORT")

    def test_same_person_two_media_still_counts_once(self):
        fixtures = two_group_partition(
            extra_holdings=[
                {
                    "id": "h-olds1b",
                    "group": "g-old",
                    "custodian": "a",
                    "share": "s1b",
                    "medium": "m1b",
                    "status": "confirmed",
                    "observed": 2,
                }
            ],
            witnesses=[
                witness_row("w1", "a", "g-old", "h-olds1", "r1", 5),
                witness_row("w2", "a", "g-old", "h-olds1b", "r1", 6),
                witness_row("w3", "b", "g-old", "h-olds2", "r1", 7),
            ],
            issuance=[issuance_row("r1")],
        )
        decision = Engine(fixtures).request_status("r1")
        self.assertEqual(decision.code, "READY_TO_SIGN")
        self.assertEqual(decision.details["quorum"]["distinct_people"], 2)

    def test_unreachable_media_is_distinct_from_short_quorum(self):
        fixtures = two_group_partition(
            extra_holdings=[
                {
                    "id": "h-olds2-unreachable",
                    "group": "g-old",
                    "custodian": "b",
                    "share": "s2",
                    "medium": "m2",
                    "status": "unreachable",
                    "observed": 12,
                }
            ],
            witnesses=[
                witness_row("w1", "a", "g-old", "h-olds1", "r1", 5),
                witness_row("w2", "b", "g-old", "h-olds2", "r1", 6),
            ],
            issuance=[issuance_row("r1")],
        )
        decision = Engine(fixtures, now=13).request_status("r1")
        self.assertEqual(decision.code, "MEDIA_UNREACHABLE")
        self.assertNotEqual(decision.code, "QUORUM_SHORT")

    def test_lost_share_stops_authorizing_later_requests(self):
        fixtures = two_group_partition(
            extra_holdings=[
                {
                    "id": "h-olds2b",
                    "group": "g-old",
                    "custodian": "b",
                    "share": "s2",
                    "medium": "m2",
                    "status": "lost",
                    "observed": 12,
                }
            ],
            witnesses=[
                witness_row("w1", "a", "g-old", "h-olds1", "r1", 5),
                witness_row("w2", "b", "g-old", "h-olds2b", "r1", 13),
            ],
            issuance=[issuance_row("r1")],
        )
        # The witness is rejected because the share was already lost, so the
        # request is short rather than silently satisfied.
        decision = Engine(fixtures, now=14).request_status("r1")
        self.assertEqual(decision.code, "QUORUM_SHORT")

    def test_new_group_approval_without_activation_is_not_issuing_authority(self):
        fixtures = two_group_partition(
            activation_state="requested",
            witnesses=[
                witness_row("w1", "c", "g-new", "h-news1", "r1", 25),
                witness_row("w2", "d", "g-new", "h-news2", "r1", 26),
            ],
            issuance=[issuance_row("r1", requested=22)],
        )
        decision = Engine(fixtures, now=35).request_status("r1")
        self.assertEqual(decision.code, "APPROVED_GROUP_UNCONFIRMED")

    def test_ready_is_not_activated(self):
        fixtures = two_group_partition(activation_state="ready")
        engine = Engine(fixtures, now=35)
        self.assertEqual(engine.activation("p").state, "READY")
        self.assertEqual(engine.partition_status("p").group, "g-old")

    def test_unknown_switch_holds_issuance(self):
        fixtures = two_group_partition(
            activation_state="unknown",
            issuance=[issuance_row("r1", requested=22)],
        )
        decision = Engine(fixtures, now=35).request_status("r1")
        self.assertEqual(decision.code, "SWITCH_RESULT_UNKNOWN")
        self.assertEqual(decision.owner, "vault")

    def test_activation_failure_keeps_old_group_serving(self):
        fixtures = two_group_partition(
            activation_state="rejected",
            witnesses=[
                witness_row("w1", "a", "g-old", "h-olds1", "r1", 5),
                witness_row("w2", "b", "g-old", "h-olds2", "r1", 6),
            ],
            issuance=[issuance_row("r1")],
        )
        engine = Engine(fixtures, now=35)
        self.assertEqual(engine.activation("p").state, "REJECTED")
        status = engine.partition_status("p")
        self.assertEqual(status.group, "g-old")
        self.assertEqual(engine.request_status("r1").code, "READY_TO_SIGN")

    def test_unconfirmed_target_does_not_borrow_other_partition(self):
        fixtures = two_group_partition(
            activation_state="ready",
            witnesses=[
                witness_row("w1", "c", "g-new", "h-news1", "r1", 25),
                witness_row("w2", "d", "g-new", "h-news2", "r1", 26),
            ],
            issuance=[issuance_row("r1", requested=22)],
        )
        engine = Engine(fixtures, now=35)
        readiness = engine.rotation_readiness("p", to_group="g-new")
        self.assertFalse(readiness.ok)
        self.assertIn("APPROVED_GROUP_UNCONFIRMED", readiness.missing)

    def test_destruction_cleared_only_after_switch_and_accounted_requests(self):
        fixtures = two_group_partition(
            activation_state="activated",
            witnesses=[
                witness_row("w1", "a", "g-old", "h-olds1", "old-req", 5),
                witness_row("w2", "b", "g-old", "h-olds2", "old-req", 6),
            ],
            issuance=[
                issuance_row("old-req", requested=10),
                issuance_row("after-req", requested=35),
            ],
            receipts=[
                issued_receipt("old-issued", "g-old", "old-req", occurred=15, received=16),
                issued_receipt("after-issued", "g-new", "after-req", occurred=38, received=39),
            ],
            lifecycle=[
                {
                    "id": "de-1",
                    "signer": "signer-1",
                    "partition": "p",
                    "from_group": "g-old",
                    "to_group": "g-new",
                    "action": "destroy",
                    "requested": 45,
                }
            ],
        )
        engine = Engine(fixtures, now=50)
        decision = engine.destruction_status("de-1")
        self.assertEqual(decision.code, "DESTRUCTION_CLEARED")
        self.assertTrue(decision.ok)

    def test_destruction_cleared_still_not_proof(self):
        fixtures = two_group_partition(
            activation_state="activated",
            lifecycle=[
                {
                    "id": "de-1",
                    "signer": "signer-1",
                    "partition": "p",
                    "from_group": "g-old",
                    "to_group": "g-new",
                    "action": "destroy",
                    "requested": 45,
                }
            ],
        )
        decision = Engine(fixtures, now=50).destruction_status("de-1")
        self.assertNotEqual(decision.code, "DESTRUCTION_CONFIRMED")
        self.assertIn("not proof", decision.details["note"])

    def test_credential_identity_unaffected_by_rotation(self):
        fixtures = two_group_partition(
            activation_state="activated",
            witnesses=[
                witness_row("w1", "a", "g-old", "h-olds1", "r-old", 5),
                witness_row("w2", "b", "g-old", "h-olds2", "r-old", 6),
            ],
            issuance=[issuance_row("r-old", subject="employee-9", requested=1)],
            receipts=[
                issued_receipt(
                    "vr-old", "g-old", "r-old", occurred=10, received=11, credential="c-9"
                )
            ],
        )
        engine = Engine(fixtures, now=50)
        credential = engine.credential("c-9")
        self.assertTrue(credential["usable"])
        self.assertEqual(credential["identity"]["subject"], "employee-9")
        self.assertEqual(credential["checks"][1]["code"], "SIGNED_BY_EFFECTIVE_GROUP")

    def test_credential_signed_after_switch_by_old_group_is_rejected(self):
        fixtures = two_group_partition(
            activation_state="activated",
            witnesses=[
                witness_row("w1", "a", "g-old", "h-olds1", "r-old", 5),
                witness_row("w2", "b", "g-old", "h-olds2", "r-old", 6),
            ],
            issuance=[issuance_row("r-old", requested=1)],
            receipts=[
                issued_receipt("vr-old", "g-old", "r-old", occurred=44, received=46)
            ],
        )
        decision = Engine(fixtures, now=50).credential("cred-1")
        self.assertFalse(decision["usable"])
        self.assertEqual(decision["code"], "SIGNED_BY_INACTIVE_GROUP")

    def test_replayed_old_request_on_new_group_is_flagged(self):
        fixtures = two_group_partition(
            activation_state="activated",
            witnesses=[
                witness_row("w1", "c", "g-new", "h-news1", "r-old", 25),
                witness_row("w2", "d", "g-new", "h-news2", "r-old", 26),
            ],
            issuance=[issuance_row("r-old", requested=1)],
            receipts=[
                issued_receipt("vr-replay", "g-new", "r-old", occurred=44, received=46)
            ],
        )
        engine = Engine(fixtures, now=50)
        request = engine.request_status("r-old", at=50)
        self.assertEqual(
            request.code,
            "REPLAYED_ON_SUCCESSOR_GROUP",
        )
        self.assertFalse(engine.credential("cred-1")["usable"])

    def test_signature_receipt_without_credential_is_not_usable(self):
        fixtures = two_group_partition(
            witnesses=[
                witness_row("w1", "a", "g-old", "h-olds1", "r1", 5),
                witness_row("w2", "b", "g-old", "h-olds2", "r1", 6),
            ],
            issuance=[issuance_row("r1")],
            receipts=[
                {
                    "id": "vr-r1",
                    "partition": "p",
                    "group": "g-old",
                    "request": "r1",
                    "state": "issued",
                    "credential": None,
                    "occurred": 25,
                    "received": 26,
                }
            ],
        )
        decision = Engine(fixtures, now=30).request_status("r1")
        self.assertEqual(decision.code, "NO_CREDENTIAL")
        self.assertFalse(decision.ok)

    def test_unknown_destruction_holds_for_review(self):
        fixtures = two_group_partition(
            activation_state="activated",
            lifecycle=[
                {
                    "id": "de-1",
                    "signer": "signer-1",
                    "partition": "p",
                    "from_group": "g-old",
                    "to_group": "g-new",
                    "action": "destroy",
                    "requested": 45,
                }
            ],
            receipts=[
                {
                    "id": "vr-de",
                    "partition": "p",
                    "group": "g-old",
                    "request": "de-1",
                    "state": "unknown",
                    "credential": None,
                    "occurred": 46,
                    "received": 47,
                }
            ],
        )
        decision = Engine(fixtures, now=50).destruction_status("de-1")
        self.assertEqual(decision.code, "DESTRUCTION_PENDING")
        self.assertTrue(decision.details["hold_for_review"])
        self.assertIn("vault-receipt", decision.needs)

    def test_unknown_engine_identifiers_raise(self):
        engine = Engine(load_fixtures())
        with self.assertRaises(EngineError):
            engine.partition_status("nowhere")
        with self.assertRaises(EngineError):
            engine.request_status("nope")
        with self.assertRaises(EngineError):
            engine.credential("nope")


if __name__ == "__main__":
    unittest.main()
