"""Local, append-only workspace layered over the delivered fixtures.

The workspace stores *our own* management-side submissions (rotation requests,
issuance requests, share observations, witness approvals) and vault receipts
that were exported from the vault and imported verbatim.  Nothing here signs,
unseals or destroys anything; a management record is never promoted to vault
proof.

The base fixtures are never modified.  The overlay is a separate JSON document
that is validated against the same cross-source rules before use.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterable

from .model import (
    Fixtures,
    FixtureError,
    Holding,
    IssuanceRequest,
    LifecycleRequest,
    VaultReceipt,
    Witness,
    _load,
    HOLDING_FIELDS,
    ISSUANCE_FIELDS,
    LIFECYCLE_FIELDS,
    RECEIPT_FIELDS,
    WITNESS_FIELDS,
)

DEFAULT_WORKSPACE = Path("var") / "workspace.json"

_SECTIONS = {
    "lifecycle_requests": (LifecycleRequest, LIFECYCLE_FIELDS),
    "issuance": (IssuanceRequest, ISSUANCE_FIELDS),
    "holdings": (Holding, HOLDING_FIELDS),
    "witnesses": (Witness, WITNESS_FIELDS),
    "vault_receipts": (VaultReceipt, RECEIPT_FIELDS),
}


@dataclass(frozen=True)
class Workspace:
    path: Path
    lifecycle_requests: tuple[LifecycleRequest, ...] = ()
    issuance: tuple[IssuanceRequest, ...] = ()
    holdings: tuple[Holding, ...] = ()
    witnesses: tuple[Witness, ...] = ()
    vault_receipts: tuple[VaultReceipt, ...] = ()

    @classmethod
    def empty(cls, path: str | Path = DEFAULT_WORKSPACE) -> "Workspace":
        return cls(path=Path(path))

    @classmethod
    def load(cls, path: str | Path = DEFAULT_WORKSPACE) -> "Workspace":
        target = Path(path)
        if not target.exists():
            return cls.empty(target)
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise FixtureError(f"{target}: cannot read workspace: {exc}") from exc
        if not isinstance(data, dict):
            raise FixtureError(f"{target}: workspace must be a JSON object")
        unknown = set(data) - set(_SECTIONS)
        if unknown:
            raise FixtureError(f"{target}: unknown workspace sections {sorted(unknown)}")
        built = {}
        for name, (cls_, fields) in _SECTIONS.items():
            rows = data.get(name, [])
            if not isinstance(rows, list):
                raise FixtureError(f"{target}: {name} must be an array")
            for row in rows:
                if not isinstance(row, dict) or set(row) != set(fields):
                    raise FixtureError(
                        f"{target}: {name} row must have exactly {sorted(fields)}"
                    )
            built[name] = tuple(cls_(**row) for row in rows)
        return cls(path=target, **built)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "lifecycle_requests": [_row(r) for r in self.lifecycle_requests],
            "issuance": [_row(r) for r in self.issuance],
            "holdings": [_row(r) for r in self.holdings],
            "witnesses": [_row(r) for r in self.witnesses],
            "vault_receipts": [_row(r) for r in self.vault_receipts],
        }
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        os.replace(tmp, self.path)

    # -- append operations -------------------------------------------------

    def _with(self, **changes) -> "Workspace":
        return replace(self, **changes)

    def add_rotation(self, row: LifecycleRequest) -> "Workspace":
        return self._with(lifecycle_requests=self.lifecycle_requests + (row,))

    def add_issuance(self, row: IssuanceRequest) -> "Workspace":
        return self._with(issuance=self.issuance + (row,))

    def add_holding(self, row: Holding) -> "Workspace":
        return self._with(holdings=self.holdings + (row,))

    def add_witness(self, row: Witness) -> "Workspace":
        return self._with(witnesses=self.witnesses + (row,))

    def add_receipts(self, rows: Iterable[VaultReceipt]) -> "Workspace":
        return self._with(vault_receipts=self.vault_receipts + tuple(rows))

    def merge(self, fixtures: Fixtures) -> Fixtures:
        """Return the delivered fixtures plus this workspace, validated."""

        merged = Fixtures(
            groups=fixtures.groups,
            holdings=fixtures.holdings + self.holdings,
            witnesses=fixtures.witnesses + self.witnesses,
            issuance=fixtures.issuance + self.issuance,
            receipts=fixtures.receipts + self.vault_receipts,
            lifecycle=fixtures.lifecycle + self.lifecycle_requests,
            origin=fixtures.origin,
            time_unit=fixtures.time_unit,
            sample_ref=fixtures.sample_ref,
            sources=fixtures.sources,
        )
        Fixtures._check_invariants(
            merged.groups,
            merged.holdings,
            merged.witnesses,
            merged.issuance,
            merged.receipts,
            merged.lifecycle,
        )
        return merged


def _row(record) -> dict:
    return dict(record.__dict__)


def load_receipts_file(path: str | Path) -> tuple[VaultReceipt, ...]:
    """Read a vault-exported receipt array, refusing anything malformed."""

    rows = _load(Path(path), RECEIPT_FIELDS)
    return tuple(VaultReceipt(**row) for row in rows)


def next_id(prefix: str, existing: Iterable[str]) -> str:
    used = set(existing)
    number = 1
    while f"{prefix}-{number}" in used:
        number += 1
    return f"{prefix}-{number}"


__all__ = [
    "DEFAULT_WORKSPACE",
    "Workspace",
    "load_receipts_file",
    "next_id",
]
