"""Share-register and witness arithmetic.

Two rules dominate this module:

* A share is a *reference*.  Its state is whatever the observations at or
  before the question time say.  A later ``lost`` observation revokes earlier
  ``confirmed`` ones, and a reassignment transfers the share to a new
  custodian.
* Quorum is counted over distinct custodians.  Two chips in one pocket are one
  person, no matter how many witness rows point at them.
"""

from __future__ import annotations

from dataclasses import dataclass

from .model import Fixtures, Group, Holding, Witness


CONFIRMED = "confirmed"
UNREACHABLE = "unreachable"
LOST = "lost"
REVOKED = "revoked"
INVALID = "invalid"

# Severity when two observations share the same timestamp.  Non-confirmed
# observations win: a conflicting register never authorizes more than the
# weaker record allows.
_SEVERITY = {
    CONFIRMED: 0,
    UNREACHABLE: 1,
    LOST: 2,
    REVOKED: 2,
    INVALID: 2,
}

# A share in any of these states cannot authorize anything from now on.
BLOCKING_STATUSES = frozenset({LOST, REVOKED, INVALID, UNREACHABLE})


@dataclass(frozen=True)
class ShareState:
    status: str
    custodian: str
    observed: int
    source_id: str


@dataclass(frozen=True)
class Quorum:
    """Distinct-person quorum for one group at one moment."""

    group_id: str
    threshold: int
    custodians: tuple[str, ...]
    holding_ids: tuple[str, ...]
    missing_people: int
    met: bool
    unreachable_custodians: tuple[str, ...] = ()
    pending_witnesses: tuple[str, ...] = ()
    rejected: tuple[tuple[str, str], ...] = ()  # (witness_id, reason)

    @property
    def distinct_people(self) -> int:
        return len(self.custodians)


class Register:
    """Time-aware view over the holding observations."""

    def __init__(self, fixtures: Fixtures):
        self.groups: dict[str, Group] = {group.id: group for group in fixtures.groups}
        self.holdings: dict[str, Holding] = {h.id: h for h in fixtures.holdings}
        # A share number identifies one share within a group.  Repeated
        # observations, even under different row ids, belong to one timeline.
        self._shares: dict[tuple[str, str], list[Holding]] = {}
        for holding in fixtures.holdings:
            self._shares.setdefault(self.share_key(holding), []).append(holding)
        for rows in self._shares.values():
            rows.sort(key=lambda row: (row.observed, row.id))

    @staticmethod
    def share_key(holding: Holding) -> tuple[str, str]:
        return (holding.group, holding.share)

    def share_ids(self) -> tuple[tuple[str, str], ...]:
        return tuple(sorted(self._shares))

    def _observations_through(self, key: tuple[str, str], at: int) -> list[Holding]:
        rows = self._shares.get(key, [])
        return [row for row in rows if row.observed <= at]

    def state_at_key(self, key: tuple[str, str], at: int) -> ShareState | None:
        rows = self._observations_through(key, at)
        if not rows:
            return None
        latest = max(row.observed for row in rows)
        tied = [row for row in rows if row.observed == latest]
        # Conservative tie-break: the weakest observation at that instant wins.
        chosen = max(tied, key=lambda row: (_SEVERITY.get(row.status, 3), row.id))
        return ShareState(chosen.status, chosen.custodian, chosen.observed, chosen.id)

    def state_at(self, holding: Holding, at: int) -> ShareState | None:
        return self.state_at_key(self.share_key(holding), at)

    def confirmed_at(self, holding: Holding, at: int) -> bool:
        state = self.state_at(holding, at)
        return state is not None and state.status == CONFIRMED

    def group_capacity(self, group_id: str, at: int) -> Quorum:
        """People who presently hold at least one confirmed share of a group."""

        group = self.groups[group_id]
        people: dict[str, str] = {}
        unreachable: set[str] = set()
        for key in self.share_ids():
            if key[0] != group_id:
                continue
            state = self.state_at_key(key, at)
            if state is None:
                continue
            if state.status == CONFIRMED:
                people.setdefault(state.custodian, state.source_id)
            elif state.status == UNREACHABLE:
                unreachable.add(state.custodian)
        custodians = tuple(sorted(people))
        return Quorum(
            group_id=group_id,
            threshold=group.threshold,
            custodians=custodians,
            holding_ids=tuple(people[c] for c in custodians),
            missing_people=max(0, group.threshold - len(custodians)),
            met=len(custodians) >= group.threshold,
            unreachable_custodians=tuple(sorted(unreachable - set(people))),
        )

    def witness_quorum(
        self,
        fixtures: Fixtures,
        group_id: str,
        request_id: str,
        at: int,
    ) -> Quorum:
        """Distinct, currently valid witnesses a group supplied for a request.

        Witness rows from other groups are never consulted here.
        """

        group = self.groups[group_id]
        people: dict[str, str] = {}
        unreachable: set[str] = set()
        pending: list[str] = []
        rejected: list[tuple[str, str]] = []
        for witness in fixtures.witnesses:
            if witness.request != request_id or witness.group != group_id:
                continue
            if witness.verified_at > at:
                pending.append(witness.id)
                continue
            holding = self.holdings.get(witness.holding)
            if holding is None:
                rejected.append((witness.id, "holding-not-registered"))
                continue
            if holding.group != witness.group:
                rejected.append((witness.id, "witness-does-not-match-holding"))
                continue
            at_verification = self.state_at(holding, witness.verified_at)
            if (
                at_verification is None
                or at_verification.status != CONFIRMED
                or at_verification.custodian != witness.custodian
            ):
                rejected.append((witness.id, "share-not-valid-when-witnessed"))
                continue
            now = self.state_at(holding, at)
            if (
                now is None
                or now.status != CONFIRMED
                or now.custodian != witness.custodian
            ):
                if now is not None and now.status == UNREACHABLE:
                    unreachable.add(witness.custodian)
                else:
                    rejected.append((witness.id, "share-no-longer-valid"))
                continue
            people.setdefault(witness.custodian, witness.holding)

        custodians = tuple(sorted(people))
        return Quorum(
            group_id=group_id,
            threshold=group.threshold,
            custodians=custodians,
            holding_ids=tuple(people[c] for c in custodians),
            missing_people=max(0, group.threshold - len(custodians)),
            met=len(custodians) >= group.threshold,
            unreachable_custodians=tuple(sorted(unreachable - set(people))),
            pending_witnesses=tuple(sorted(pending)),
            rejected=tuple(rejected),
        )

    def witness_groups(self, fixtures: Fixtures, request_id: str) -> tuple[str, ...]:
        return tuple(
            sorted({w.group for w in fixtures.witnesses if w.request == request_id})
        )

    def valid_witness_groups(
        self, fixtures: Fixtures, request_id: str, at: int
    ) -> tuple[str, ...]:
        """Groups that supplied at least one still-valid witness for a request.

        Invalid rows never contribute a group, so a lapsed witness from the
        retiring group cannot by itself look like cross-group mixing.
        """

        groups: set[str] = set()
        for group_id in self.witness_groups(fixtures, request_id):
            if self._valid_witnesses(fixtures, group_id, request_id, at):
                groups.add(group_id)
        return tuple(sorted(groups))

    def _valid_witnesses(
        self, fixtures: Fixtures, group_id: str, request_id: str, at: int
    ) -> list[Witness]:
        valid: list[Witness] = []
        for witness in fixtures.witnesses:
            if witness.request != request_id or witness.group != group_id:
                continue
            if witness.verified_at > at:
                continue
            holding = self.holdings.get(witness.holding)
            if holding is None or holding.group != witness.group:
                continue
            before = self.state_at(holding, witness.verified_at)
            now = self.state_at(holding, at)
            if (
                before is not None
                and now is not None
                and before.status == CONFIRMED
                and now.status == CONFIRMED
                and before.custodian == witness.custodian
                and now.custodian == witness.custodian
            ):
                valid.append(witness)
        return valid

    def partition_groups(self, partition: str) -> tuple[Group, ...]:
        return tuple(
            sorted(
                (g for g in self.groups.values() if g.partition == partition),
                key=lambda g: (g.starts, g.id),
            )
        )

    def share_states(self, group_id: str, at: int) -> list[tuple[tuple[str, str], ShareState]]:
        rows = []
        for key in self.share_ids():
            if key[0] != group_id:
                continue
            state = self.state_at_key(key, at)
            if state is not None:
                rows.append((key, state))
        return rows
