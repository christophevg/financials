"""Regression: resolve_row's group branch passed the g#### id STRING
where the rollup helper wanted the Group OBJECT — any action on a
group rollup row (the `c` confirm path first hit it) crashed with
`AttributeError: 'str' object has no attribute 'members'` because the
existence check threw the found Group away.

These tests exercise the pure resolver + confirm cores on fully
isolated stores (conftest covers journal + expected; groups +
recurrences point at tmp here) — never a live store, no TUI."""

from datetime import date, timedelta

from financials.journal import Journal
from financials.model import (
  STATUS_ACTUAL,
  STATUS_EXPECTED,
  Transaction,
  load_expected,
  save_expected,
)


def _isolate(tmp_path, monkeypatch):
  """conftest covers journal + expected; the group and recurrence
  stores resolve through their call-time choke points — tmp them."""
  from financials.groups import save_groups
  from financials.recurrences import save_recurrences

  groups_path = tmp_path / "groups.json"
  rec_path = tmp_path / "recurrences.json"
  save_groups([], path=groups_path)
  save_recurrences([], path=rec_path)
  monkeypatch.setattr("financials.model.groups_file", lambda: groups_path)
  monkeypatch.setattr("financials.recurrences.recurrences_file", lambda: rec_path)
  return tmp_path / "journal.jsonl"


def _seed(journal_path):
  """One committed anchor row (+500, today-5) — the balance seed; the
  members land after it (natural chronology for the confirm walk)."""
  from financials.commands import cmd_add

  _mutation, _entry = cmd_add(
    (date.today() - timedelta(days=5)).isoformat(),
    "Anker",
    "Inkomsten",
    500.0,
    journal=Journal(journal_path),
  )


def _landed_members() -> list[Transaction]:
  """Two LANDED expected rows (past dates) — group members the confirm
  walk commits. Seeded through save_expected (the store the flow
  reads); add_expected refuses past dates by design."""
  return [
    Transaction(
      id="e9001",
      date=(date.today() - timedelta(days=3)).isoformat(),
      description="Winkel",
      category_raw="Uitgaven",
      category="Uitgaven",
      subcategory_raw="",
      subcategory="",
      amount_eur=-120.5,
      status=STATUS_EXPECTED,
      linked_id="",
      source_line=0,
      note="expected entry",
    ),
    Transaction(
      id="e9002",
      date=(date.today() - timedelta(days=2)).isoformat(),
      description="Tanken",
      category_raw="Uitgaven",
      category="Uitgaven",
      subcategory_raw="",
      subcategory="",
      amount_eur=-40.25,
      status=STATUS_EXPECTED,
      linked_id="",
      source_line=0,
      note="expected entry",
    ),
  ]


def _seed_group() -> None:
  from financials.groups import Group, save_groups

  save_groups([Group(id="g0001", label="Card", members=["e9001", "e9002"])])


def test_resolve_row_group_branch_passes_the_group_object(tmp_path, monkeypatch):
  """The owner's crash: the family tuple handed the id string to the
  helper that wanted the Group — group.members blew up. Now: family
  'group' and the rollup row over the resolvable members."""
  journal_path = _isolate(tmp_path, monkeypatch)
  _seed(journal_path)
  save_expected(_landed_members())
  _seed_group()

  from financials.tui.actions import resolve_row

  family, row = resolve_row("g0001")
  assert family == "group"
  assert row.id == "g0001"
  assert row.description == "📁 Card (2)"
  assert row.amount_eur == -160.75
  assert row.status == STATUS_EXPECTED
  assert row.note == "groep: leden = e9001, e9002"


def test_confirm_group_rollup_multi_confirms_members(tmp_path, monkeypatch):
  """The action behind `c` on the rollup row: both LANDED members
  commit through _commit_expected, the expected store empties, the
  membership re-points to the committed ids, and a re-resolve reads
  the group as the committed (display-only) rollup."""
  journal_path = _isolate(tmp_path, monkeypatch)
  _seed(journal_path)
  save_expected(_landed_members())
  _seed_group()

  from financials.groups import load_groups
  from financials.journal import load_ledger
  from financials.tui.actions import confirm_row, resolve_row

  assert confirm_row("g0001", date.today()) == "g0001"
  assert load_expected() == []
  committed = [
    t for t in load_ledger(Journal(journal_path)).transactions
    if t.description in ("Winkel", "Tanken")
  ]
  assert len(committed) == 2
  # The membership re-points to the committed (content-hash) ids.
  assert sorted(load_groups()[0].members) == sorted(t.id for t in committed)
  # The resolved rollup is now the committed display rollup (actuals).
  family, row = resolve_row("g0001")
  assert family == "group"
  assert row.status == STATUS_ACTUAL
  assert row.amount_eur == -160.75


def test_resolve_row_unknown_group_id_refused(tmp_path, monkeypatch):
  """A g#### that exists nowhere (no group, no ledger hit) raises the
  ActionError the action layer renders — never a bare AttributeError."""
  _isolate(tmp_path, monkeypatch)

  import pytest

  from financials.tui.actions import ActionError, resolve_row

  with pytest.raises(ActionError):
    resolve_row("g0404")
