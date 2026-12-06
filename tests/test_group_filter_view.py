"""The `g:` group filter — the group browser (build_view).

The owner's decision (2026-12-06): everything behind `g:` is ONE needle
matched against group LABELS (contains, case-insensitive, spaces are
literal — no sub-needle, no word-walk). Composition:
- 0 matches → an empty view with the miss footer;
- 2+ matches → a SELECTION list: one 📁 rollup row per group;
- 1 match → the member view: committed members as chain rows (real
  balances), landed-but-uncommitted in OPEN, future instances in
  PROJECTIE; the rollup is NOT a row (rollup_note carries it), and
  dangling member ids surface in the footer.

Store isolation: conftest covers journal + expected (autouse); groups +
recurrences point at tmp here (the _isolate pattern from
test_groups_rollup_render). Fictional data only; ids are content
hashes — captured from the stores, never assumed.
"""

from __future__ import annotations

from datetime import date

from financials import groups as groups_mod
from financials.commands import cmd_add
from financials.journal import Journal
from financials.ledger_view import build_view, find_groups_by_label, parse_group_filter
from financials.model import STATUS_EXPECTED, Transaction, save_expected
from financials.recurrences import Recurrence, instance_id, save_recurrences

TEST_TODAY = date(2026, 9, 28)


def _isolate(tmp_path, monkeypatch) -> Journal:
  """Same store isolation as test_tui._isolated (the group flow reads
  journal + expected + recurrences + groups + resolves rule instances
  through its OWN clock). Pinned config data_dir too: resolve_member
  (the id-validation inside add_member) reads the data_dir-derived
  stores, so an unpinned config would leak the real store paths — the
  hermetic-suite rule (no test ever touches a real store). The groups
  store is SEEDED: conftest only isolates journal+expected, so without
  an initial save the store file does not exist for the first test."""
  from financials import ledger_view as lv
  from financials.config import FinancialsConfig
  from financials.groups import save_groups

  monkeypatch.setattr(
    "financials.config.get_config",
    lambda: FinancialsConfig(categories=["Inkomsten", "Uitgaven", "Vast"], data_dir=tmp_path),
  )
  journal = Journal(tmp_path / "journal.jsonl")
  monkeypatch.setattr(lv, "command_journal", lambda: journal)
  monkeypatch.setattr(
    "financials.recurrences.recurrences_file", lambda: tmp_path / "recurrences.json"
  )
  monkeypatch.setattr("financials.model.expected_file", lambda: tmp_path / "expected.json")
  monkeypatch.setattr("financials.model.groups_file", lambda: tmp_path / "groups.json")
  monkeypatch.setattr("financials.recurrence_cli.TODAY", lambda: TEST_TODAY)
  save_groups([], path=tmp_path / "groups.json")
  return journal


# --- the g: grammar ------------------------------------------------------------


def test_parse_group_filter_matrix():
  """The body after g: is ONE label needle (spaces literal); bare g:
  = the empty body (ALL groups), not "mid-typing"."""
  assert parse_group_filter("g:master winkel") == "master winkel"
  assert parse_group_filter("g:master") == "master"
  assert parse_group_filter("g:") == ""
  assert parse_group_filter("g:  ") == ""
  assert parse_group_filter("G:master") is None  # lower-case only: documented
  assert parse_group_filter("huur") is None
  assert parse_group_filter("") is None


def test_find_groups_by_label_contains(tmp_path, monkeypatch):
  """Contains matching, case-insensitive; "" selects all; spaces are
  part of the needle (a label with spaces is reachable)."""
  _isolate(tmp_path, monkeypatch)
  groups_mod.create_group("Mastercard september")
  groups_mod.create_group("Visa augustus")
  groups_mod.create_group("Visa")

  assert [g.label for g in find_groups_by_label("visa")] == ["Visa augustus", "Visa"]
  assert [g.label for g in find_groups_by_label("visa aug")] == ["Visa augustus"]
  assert [g.label for g in find_groups_by_label("")] == [
    "Mastercard september",
    "Visa augustus",
    "Visa",
  ]
  assert find_groups_by_label("niks") == []


def test_plain_filter_is_untouched_by_g_parse(tmp_path, monkeypatch):
  """A plain needle composes the normal ledger view (the g: branch must
  not steal every filter)."""
  journal = _isolate(tmp_path, monkeypatch)
  cmd_add("2026-09-26", "Huur", "Uitgaven", -550.0, journal=journal)
  view = build_view(30, 0, filter="huur", today=TEST_TODAY)
  assert view.rollup_note == ""
  assert [t.description for t in view.actuals] == ["Huur"]


# --- the member composition ----------------------------------------------------


def test_group_members_view_all_families_and_bands(tmp_path, monkeypatch):
  """One member per family: committed (chain row, real balance),
  expected (dated today → OPEN), future expected (PROJECTIE), rule
  instance (future → PROJECTIE); the rollup is the note, not a row."""
  journal = _isolate(tmp_path, monkeypatch)
  _m, committed = cmd_add("2026-09-26", "Kaart", "Uitgaven", -40.0, journal=journal)
  _m2, anchor = cmd_add("2026-09-25", "Anker", "Inkomsten", 500.0, journal=journal)
  rule = Recurrence(
    description="Abonnement",
    category="Vast",
    amount=-9.99,
    frequency="monthly",
    day=20,
    start="2026-01-20",
  )
  save_recurrences([rule])
  rid = instance_id(rule, date(2026, 10, 20))
  # The dangling scenario the view must survive: a member VALID when
  # added whose store row vanishes afterwards (here: e9003 dropped from
  # the expected store after membership was written).
  groups_mod.create_group("Mastercard september")
  save_expected(
    [
      Transaction(
        id="e9001",
        date="2026-09-28",
        description="Jumbo",
        category="Uitgaven",
        amount_eur=-18.5,
        status=STATUS_EXPECTED,
      ),
      Transaction(
        id="e9002",
        date="2026-10-02",
        description="Tanken",
        category="Uitgaven",
        amount_eur=-52.0,
        status=STATUS_EXPECTED,
      ),
      Transaction(
        id="e9003",
        date="2026-09-28",
        description="Markt",
        category="Uitgaven",
        amount_eur=-4.0,
        status=STATUS_EXPECTED,
      ),
    ]
  )
  assert (
    groups_mod.add_member(
      "g0001",
      committed.id,
      "e9001",
      "e9002",
      rid,
      "e9003",  # valid NOW; dropped below → dangling at view time
    )
    == 0
  )
  save_expected(
    [
      Transaction(
        id="e9001",
        date="2026-09-28",
        description="Jumbo",
        category="Uitgaven",
        amount_eur=-18.5,
        status=STATUS_EXPECTED,
      ),
      Transaction(
        id="e9002",
        date="2026-10-02",
        description="Tanken",
        category="Uitgaven",
        amount_eur=-52.0,
        status=STATUS_EXPECTED,
      ),
    ]
  )

  view = build_view(30, 30, filter="g:mastercard", today=TEST_TODAY)

  assert "📁 Mastercard september" in view.rollup_note
  assert "(4)" in view.rollup_note  # the 4 RESOLVED members
  # Committed member: the ledger's row, balance carried.
  assert [t.id for t in view.group_members] == [committed.id]
  assert view.group_members[0].balance_checking is not None
  # OPEN: the e-entry dated today; PROJECTIE: future e + rule instance.
  assert [row[0].id for row in view.open] == ["e9001"]
  assert [row[0].id for row in view.future] == ["e9002", rid]
  # The rollup id is NOT among the rows.
  all_ids = [t.id for t in view.group_members] + [row[0].id for row in view.open + view.future]
  assert "g0001" not in all_ids
  # The vanished member surfaces in the footer, not silently.
  assert any("e9003" in line for line in view.footer)


def test_member_row_keys_are_the_usual_ids(tmp_path, monkeypatch):
  """The edit-usual contract: member row keys are the REAL ids (hash /
  e#### / r:-hash) — the TUI's _entries dispatch needs no new keys. The
  body matches LABELS only: a group id as the body matches nothing (the
  drill-in path always carries the label)."""
  journal = _isolate(tmp_path, monkeypatch)
  _m, committed = cmd_add("2026-09-26", "Winkel", "Uitgaven", -20.0, journal=journal)
  save_expected(
    [
      Transaction(
        id="e9001",
        date="2026-09-28",
        description="Jumbo",
        category="Uitgaven",
        amount_eur=-18.5,
        status=STATUS_EXPECTED,
      )
    ]
  )
  groups_mod.create_group("Mastercard")
  groups_mod.add_member("g0001", committed.id, "e9001")

  by_label = build_view(30, 30, filter="g:mastercard", today=TEST_TODAY)
  assert "Mastercard" in by_label.rollup_note
  keys = [t.id for t in by_label.group_members] + [row[0].id for row in by_label.open]
  assert committed.id in keys and "e9001" in keys

  by_id = build_view(30, 30, filter="g:g0001", today=TEST_TODAY)
  assert not by_id.group_members
  assert "g0001" in by_id.rollup_note  # the miss: the body carried back in the note


def test_ambiguous_body_is_the_selection_list(tmp_path, monkeypatch):
  """The owner's flow, fixed: `g:master` over two Mastercard groups is
  NOT a miss — it is the SELECTION list: one 📁 rollup row per group
  (label, count, total), nothing else; typing on (`g:mastercard sept`)
  narrows to one group's member view."""
  journal = _isolate(tmp_path, monkeypatch)
  cmd_add("2026-09-26", "Winkel", "Uitgaven", -20.0, journal=journal)
  groups_mod.create_group("Mastercard september")
  groups_mod.create_group("Mastercard oktober")

  selection = build_view(30, 0, filter="g:mastercard", today=TEST_TODAY)
  rows = [t.description for t in selection.actuals]
  assert len(rows) == 2
  assert all(r.startswith("📁 Mastercard") for r in rows)
  assert "(0)" in " ".join(rows)  # neither group has resolved members yet
  assert selection.rollup_note.startswith("Groepen (")
  assert not selection.group_members and not selection.open and not selection.future

  narrowed = build_view(30, 0, filter="g:mastercard sept", today=TEST_TODAY)
  assert "Mastercard september" in narrowed.rollup_note  # the member view


def test_selection_list_narrows_and_bare_g_lists_all(tmp_path, monkeypatch):
  """The selection list itself narrows by the same contains rule:
  'september' over THREE groups is a 2-match selection (both September
  groups); narrowing to one group's unique words flips to the member
  view (rollup in the note, not a row); bare g: lists ALL groups."""
  _isolate(tmp_path, monkeypatch)
  groups_mod.create_group("Mastercard september")
  groups_mod.create_group("Mastercard oktober")
  groups_mod.create_group("Visa september")

  narrowed = build_view(30, 0, filter="g:september", today=TEST_TODAY)
  labels = [t.description for t in narrowed.actuals]
  assert len(labels) == 2  # the two *september* groups, oktober gone
  assert labels[0].startswith("📁 Mastercard") and labels[1].startswith("📁 Visa")

  one = build_view(30, 0, filter="g:visa sept", today=TEST_TODAY)
  assert "Visa september" in one.rollup_note  # 1 match → the member view
  assert not one.actuals  # the rollup is the note; no members yet

  all_groups = build_view(30, 0, filter="g:", today=TEST_TODAY)
  assert len(all_groups.actuals) == 3


def test_unknown_body_is_an_empty_view_with_the_miss(tmp_path, monkeypatch):
  """A body no group label contains: an empty member view (not the
  unfiltered ledger) with the miss in the header strip."""
  journal = _isolate(tmp_path, monkeypatch)
  cmd_add("2026-09-26", "Huur", "Uitgaven", -550.0, journal=journal)

  view = build_view(30, 0, filter="g:niks", today=TEST_TODAY)
  assert view.rollup_note == "Geen groep voor 'g:niks'"
  assert not view.group_members and not view.open and not view.future
  assert not view.actuals


def test_totals_and_note_carry_the_rollup_math(tmp_path, monkeypatch):
  """The note's total is the resolved members' sum (dangling ids don't
  count either way); the rollup date convention (own date else members'
  max) lands in the footer."""
  journal = _isolate(tmp_path, monkeypatch)
  _m, a = cmd_add("2026-09-26", "Jumbo", "Uitgaven", -20.0, journal=journal)
  _m2, b = cmd_add("2026-09-27", "Cafe", "Uitgaven", -6.5, journal=journal)
  groups_mod.create_group("Mastercard")
  groups_mod.add_member("g0001", a.id, b.id)

  view = build_view(30, 0, filter="g:mastercard", today=TEST_TODAY)
  assert "totaal €-26,50" in view.rollup_note or "totaal -26,50" in view.rollup_note
  assert "2026-09-27" in " ".join(view.footer)  # members' max date as rollup date
