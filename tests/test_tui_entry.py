"""Tests for financials.tui.entry (Phase B): the unified entry form.

Covered: the date shorthand parser (pure), the no-focus open (space
closes, Tab starts the walk), the full walk with a save on the actual
family, the no-op preview (unchanged submit touches nothing), the
C-mode dispatch (expected row: commit-to-actual; future-date refusal),
and the future rule-instance choice modal (rule edit / occurrence
exception / no-op gate / esc).

Store isolation: conftest covers journal + expected; recurrences are
isolated per-file in test_tui.py (this module imports its helpers).
"""

from __future__ import annotations

import asyncio
from datetime import date

from financials.commands import cmd_add
from financials.journal import load_ledger
from financials.model import STATUS_EXPECTED, Transaction, load_expected, save_expected
from financials.recurrences import Recurrence, load_recurrences, save_recurrences
from financials.tui.entry import EntryScreen, FutureInstanceChoice, parse_date_input
from test_tui import (
  TEST_TODAY,
  LedgerTUI,
  _categories,
  _cursor_on,
  _isolated,
  _pin_expected_today,
  _seed,
)

# --- the date shorthand (pure) -------------------------------------------------


def test_parse_date_shorthand():
  """`.` = today; +n/-n = relative; d/m = current year; d/m/yyyy =
  full; ISO as-is; anything else None."""
  today = date(2026, 12, 5)
  assert parse_date_input(".", today) == date(2026, 12, 5)
  assert parse_date_input("+3", today) == date(2026, 12, 8)
  assert parse_date_input("-1", today) == date(2026, 12, 4)
  assert parse_date_input("1/12", today) == date(2026, 12, 1)
  assert parse_date_input("1/12/2027", today) == date(2027, 12, 1)
  assert parse_date_input("2026-01-31", today) == date(2026, 1, 31)
  assert parse_date_input("gisteren", today) is None
  assert parse_date_input("13/13", today) is None  # month 13
  assert parse_date_input("", today) is None


# --- the dialog mechanics (pilot) -----------------------------------------------


def test_tab_starts_walk_and_saves_actual_edit(tmp_path, monkeypatch):
  """The Tab-first flow: open → nothing focused → tab → Datum focused →
  a description edit walks through → Bedrag submits → cmd_update ran
  (the journal holds the new text) and the cursor re-landed."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      _cursor_on(app, "Boodschappen")
      await pilot.press("enter")
      await pilot.pause()
      dialog = app.screen
      assert isinstance(dialog, EntryScreen)
      assert app.focused is None
      await pilot.press("tab")
      await pilot.pause()
      assert app.focused is dialog._fields["entry-date"]
      await pilot.press("enter")  # date unchanged → walk on
      await pilot.press("enter")  # description unchanged → walk on
      await pilot.press("enter")  # category unchanged → walk on
      # On Bedrag now: type the change and submit.
      assert app.focused is dialog._fields["entry-amount"]
      dialog._fields["entry-description"].value = "Boodschappen edit"
      await pilot.press("enter")  # submit (walk tail)
      await pilot.pause()
      # A save: the description changed in the journal, cursor re-lands.
      ledger = load_ledger(journal)
      assert any(t.description == "Boodschappen edit" for t in ledger.transactions)
      assert app.query_one("#ledger-table").selected_id() is not None
      assert not isinstance(app.screen, EntryScreen)

  asyncio.run(scenario())


def test_unchanged_submit_is_a_pure_preview(tmp_path, monkeypatch):
  """Enter-walking the whole form with every field unchanged dismisses
  None: no toast, no rebuild, the journal untouched."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      _cursor_on(app, "Boodschappen")
      await pilot.press("enter")
      await pilot.pause()
      dialog = app.screen
      assert isinstance(dialog, EntryScreen)
      before = len(load_ledger(journal).transactions)
      # Submit with nothing focused (Enter on the screen itself).
      await pilot.press("enter")
      await pilot.pause()
      assert not isinstance(app.screen, EntryScreen)
      assert len(load_ledger(journal).transactions) == before
      assert list(app._notifications) == []  # no save → no toast

  asyncio.run(scenario())


def test_enter_with_nothing_focused_submits_change(tmp_path, monkeypatch):
  """Enter without the walk still saves a typed change (the keyboard
  confirm)."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      _cursor_on(app, "Boodschappen")
      await pilot.press("enter")
      await pilot.pause()
      dialog = app.screen
      assert isinstance(dialog, EntryScreen)
      dialog._fields["entry-description"].value = "Direct submit"
      await pilot.press("enter")  # nothing focused → submit as-is
      await pilot.pause()
      assert any(t.description == "Direct submit" for t in load_ledger(journal).transactions)

  asyncio.run(scenario())


# --- C-mode (confirm-with-edits) ----------------------------------------------


def test_c_on_landed_expected_commits_with_edits(tmp_path, monkeypatch):
  """`C` on a landed e####: the form in confirm-mode; a small date
  shift + edited amount commits through _commit_expected (the e-row
  retires, the actual lands with the edited values)."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)
  _pin_expected_today(monkeypatch)
  save_expected(
    [
      Transaction(
        id="e9001",
        date="2026-09-28",
        description="Cadeau",
        category="Uitgaven",
        amount_eur=-25.0,
        status=STATUS_EXPECTED,
      )
    ]
  )

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      _cursor_on(app, "Cadeau")
      await pilot.press("C")
      await pilot.pause()
      dialog = app.screen
      assert isinstance(dialog, EntryScreen)
      assert dialog._mode == "confirm"
      await pilot.press("tab")  # into the datum field
      await pilot.pause()
      dialog._fields["entry-date"].value = "2026-09-27"
      dialog._fields["entry-amount"].value = "-24.50"
      # Walk: Enter on datum resolves+advances; the rest submit.
      await pilot.press("enter")
      await pilot.press("enter")
      await pilot.press("enter")
      await pilot.press("enter")  # bedrag submits
      await pilot.pause()
      committed = [
        t
        for t in load_ledger(journal).transactions
        if t.description == "Cadeau" and t.date == date(2026, 9, 27)
      ]
      assert len(committed) == 1
      assert committed[0].postings.get("checking") == -24.5
      assert load_expected() == []  # the e-row retired

  asyncio.run(scenario())


def test_c_refuses_a_future_confirmed_date(tmp_path, monkeypatch):
  """Confirm-mode refuses a date ahead of today inline (an actual never
  lies ahead), nothing journaled, the dialog stays open."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)
  _pin_expected_today(monkeypatch)
  save_expected(
    [
      Transaction(
        id="e9001",
        date="2026-09-28",
        description="Cadeau",
        category="Uitgaven",
        amount_eur=-25.0,
        status=STATUS_EXPECTED,
      )
    ]
  )

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      _cursor_on(app, "Cadeau")
      await pilot.press("C")
      await pilot.pause()
      dialog = app.screen
      assert isinstance(dialog, EntryScreen)
      dialog._fields["entry-date"].value = "2026-09-29"  # ahead of today
      await pilot.press("enter")  # nothing focused → submit
      await pilot.pause()
      error_text = str(dialog.query_one("#entry-error").render())
      assert "toekomstige" in error_text
      assert load_expected() != []  # untouched
      assert isinstance(app.screen, EntryScreen)  # still open

  asyncio.run(scenario())


def test_c_on_group_row_refuses_with_toast(tmp_path, monkeypatch):
  """Group rollups are display rows: `C` (and space/enter) toast the
  refusal and never push a form."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      # Simulate the cursor on a g-row: _selected_entry returns the
      # rollup id family directly (a g-row in _entries has its entry
      # tuple; any row works — the refusal fires on the id prefix).
      first_key = next(iter(app._entries))
      app._selected_entry = lambda: ("g0001", app._entries[first_key])
      await pilot.press("C")
      await pilot.pause()
      assert any("alleen-lezen" in str(m.message) for m in app._notifications)
      assert not isinstance(app.screen, EntryScreen)

  asyncio.run(scenario())


def test_date_shorthand_resolves_in_the_walk(tmp_path, monkeypatch):
  """Entering `.` in the Datum field resolves to the pinned today and
  the walk carries the resolved value."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      _cursor_on(app, "Boodschappen")
      await pilot.press("enter")
      await pilot.pause()
      dialog = app.screen
      assert isinstance(dialog, EntryScreen)
      await pilot.press("tab")
      dialog._fields["entry-date"].value = "."
      await pilot.press("enter")  # resolves + advances
      assert dialog._fields["entry-date"].value == TEST_TODAY.isoformat()

  asyncio.run(scenario())


def test_saved_edit_relands_centered_on_the_edited_row(tmp_path, monkeypatch):
  """After a real edit the cursor re-lands on the edited row AND the
  row is vertically centered: enough rows in the seed that the viewport
  shows rows above AND below the edited one."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  # Enough rows ABOVE the edit target that centering must actually
  # scroll, plus an expected entry + a rule so OPEN/PROJECTIE rows sit
  # BELOW it (a last-row anchor can never center — it clamps).
  cmd_add("2026-08-15", "Oud", "Uitgaven", -10.0, journal=journal)
  cmd_add("2026-08-16", "Oud twee", "Uitgaven", -11.0, journal=journal)
  cmd_add("2026-08-17", "Oud drie", "Uitgaven", -12.0, journal=journal)
  cmd_add("2026-08-18", "Oud vier", "Uitgaven", -13.0, journal=journal)
  cmd_add("2026-08-19", "Oud vijf", "Uitgaven", -14.0, journal=journal)
  cmd_add("2026-08-20", "Oud zes", "Uitgaven", -15.0, journal=journal)
  cmd_add("2026-09-25", "Reparatie", "Uitgaven", -40.0, journal=journal)
  _seed(journal)  # Huur 09-26 + Boodschappen 09-27 (the edit target)
  save_expected(
    [
      Transaction(
        id="e9001",
        date="2026-09-28",
        description="Cadeau",
        category="Uitgaven",
        amount_eur=-25.0,
        status=STATUS_EXPECTED,
      )
    ]
  )
  save_recurrences(
    [
      Recurrence(
        description="Sport",
        category="Uitgaven",
        amount=-30.0,
        frequency="monthly",
        day=5,
        start="2026-01-01",
      )
    ]
  )

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      await pilot.pause()
      _cursor_on(app, "Boodschappen")
      await pilot.press("enter")
      await pilot.pause()
      dialog = app.screen
      assert isinstance(dialog, EntryScreen)
      dialog._fields["entry-description"].value = "Boodschappen edit"
      await pilot.press("enter")  # nothing focused → submit as-is
      await pilot.pause()
      # The save: the cursor is back on the edited row (ids are
      # content hashes — find the row by its rendered merged text).
      merged = table.get_row_at(table.cursor_row)[1].plain
      assert merged == "Boodschappen edit / Uitgaven"
      edited = table.cursor_row
      assert not isinstance(app.screen, EntryScreen)
      # Centered: rows visible above AND below the edited row. One row
      # = one line now, so the math is row-index direct.
      viewport = table.scrollable_content_region.height
      top = max(0, edited - (viewport - 1) // 2)
      assert table.scroll_y == top
      assert table.scroll_y < edited  # rows above stay visible

  asyncio.run(scenario())


# --- future rule instances: the choice modal (CLI parity) ----------------------


def _seed_future_rule(journal) -> Recurrence:
  """The monthly rule with a future instance (2026-10-01 > TEST_TODAY);
  the landed 2026-09-01 instance also exists (same description)."""
  rule = Recurrence(
    description="Abonnement",
    category="Uitgaven",
    amount=-15.0,
    frequency="monthly",
    day=1,
    start="2026-01-01",
  )
  save_recurrences([rule])
  return rule


async def _open_future_instance(app, pilot) -> tuple[EntryScreen, str]:
  """Open the entry form on the projected Oct-1 instance (row id = the
  r:-content hash); returns the dialog and that id."""
  from datetime import date as _date

  from financials.recurrences import instance_id as _iid

  rules = load_recurrences()
  projected_id = _iid(rules[0], _date(2026, 10, 1))
  table = app.query_one("#ledger-table")
  table.move_cursor(row=table.get_row_index(projected_id), scroll=False)
  await pilot.press("enter")  # edit mode: rule edits forward to confirm
  await pilot.pause()
  return app.screen, projected_id


def test_edit_future_instance_opens_the_choice_modal(tmp_path, monkeypatch):
  """Edit-saving a future rule instance used to refuse with 'bevestigen
  met een toekomstige datum kan niet'; now the CLI-parity modal offers
  the rule edit and the occurrence exception."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)
  _seed_future_rule(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      dialog, _projected_id = await _open_future_instance(app, pilot)
      assert isinstance(dialog, EntryScreen)
      # Save with an amount change (only-date would take the no-op gate):
      dialog._fields["entry-amount"].value = "-18.00"
      await pilot.press("enter")  # nothing focused → submit
      await pilot.pause()
      choice_screen = app.screen
      assert isinstance(choice_screen, FutureInstanceChoice)

  asyncio.run(scenario())


def test_edit_future_instance_choice_rule_edits_the_rule(tmp_path, monkeypatch):
  """Choice 1: the form's desc/cat/amount land on the RULE; the group
  membership follows BOTH re-minted ids (the owner's doubling report:
  a single-occurrence re-point left the sibling instance stale and it
  escaped the group rollup as an extra non-group row)."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)
  rule = _seed_future_rule(journal)
  from datetime import date as _date

  from financials.recurrences import instance_id as _iid

  projected_id = _iid(rule, _date(2026, 10, 1))
  sibling_id = _iid(rule, _date(2026, 11, 1))  # a SECOND member from the same rule
  from financials.groups import Group, load_groups, save_groups

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      dialog, _old_id = await _open_future_instance(app, pilot)
      # The group is seeded AFTER the dialog opened (a whole-group rollup
      # row swallows the sole member's own row — the form must open on
      # the instance row, not the rollup); the save path reads the store
      # fresh, so the membership follows. BOTH rule instances are members
      # — the owner's scene (a credit-card statement group).
      save_groups([Group(id="g0001", label="Card", members=[projected_id, sibling_id])])
      dialog._fields["entry-amount"].value = "-18.00"
      await pilot.press("enter")
      await pilot.pause()
      assert isinstance(app.screen, FutureInstanceChoice)
      await pilot.press("1")
      await pilot.pause()
      assert not isinstance(app.screen, FutureInstanceChoice)
      rules = load_recurrences()
      assert len(rules) == 1
      assert rules[0].description == "Abonnement"
      assert rules[0].amount == -18.0  # the rule took the form's amount
      assert rules[0].exceptions == []  # no exception on the rule path
      # BOTH members re-pointed: the edited occurrence AND its sibling.
      new_id = _iid(rules[0], _date(2026, 10, 1))
      new_sibling = _iid(rules[0], _date(2026, 11, 1))
      assert load_groups()[0].members == [new_id, new_sibling]
      # No committed flow happened.
      assert not isinstance(app.screen, EntryScreen)
      # The main view hides BOTH instances behind the rollup: the
      # collapsed projection carries no raw instance row for this rule
      # (the pre-fix doubling) — only the group's rollup row.
      from financials.ledger_view import build_view as _build_view

      view = _build_view(days=3, project=40, today=TEST_TODAY)
      walked = [t for t, _c, _s in view.open + view.future]
      leaked = [t for t in walked if t.id in (projected_id, sibling_id)]
      assert leaked == []
      rollup_ids = [t.id for t in walked if t.id.startswith("g")]
      assert "g0001" in rollup_ids
      # Nothing committed: the journal keeps its seed rows only.
      from financials.journal import load_ledger

      landed = [
        e for e in load_ledger(journal).transactions if e.description == "Abonnement"
      ]
      assert landed == []

  asyncio.run(scenario())


def test_edit_future_instance_choice_2_leaves_rule_and_exceptions_instance(tmp_path, monkeypatch):
  """Choice 2: the occurrence leaves the rule as an expected row (the
  edited date) and the ORIGINAL date joins the rule's exceptions; the
  group re-points to the e#### id."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)
  rule = _seed_future_rule(journal)
  from datetime import date as _date

  from financials.recurrences import instance_id as _iid

  projected_id = _iid(rule, _date(2026, 10, 1))
  from financials.groups import Group, load_groups, save_groups

  _pin_expected_today(monkeypatch)  # add_expected's gate stays future

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      dialog, _old_id = await _open_future_instance(app, pilot)
      # Group seeded after the dialog opened (a sole-member group rollup
      # swallows the member row); the save path reads the store fresh.
      save_groups([Group(id="g0001", label="Card", members=[projected_id])])
      dialog._fields["entry-date"].value = "2026-10-05"
      await pilot.press("enter")  # date set; walk stays open
      await pilot.press("enter")  # description unchanged
      await pilot.press("enter")  # category unchanged
      await pilot.press("enter")  # amount unchanged → submit (future)
      await pilot.pause()
      assert isinstance(app.screen, FutureInstanceChoice)
      await pilot.press("2")
      await pilot.pause()
      assert not isinstance(app.screen, FutureInstanceChoice)
      # The rule keeps its values and gains the exemption (the ORIGINAL
      # date, not the moved one).
      rules = load_recurrences()
      assert len(rules) == 1
      assert rules[0].description == "Abonnement"
      assert rules[0].amount == -15.0
      assert rules[0].exceptions == ["2026-10-01"]
      # The expected row carries the edited date.
      expected_rows = load_expected()
      assert [e.date for e in expected_rows] == ["2026-10-05"]
      assert [e.description for e in expected_rows] == ["Abonnement"]
      # The group re-pointed to the new e#### id.
      assert load_groups()[0].members == [expected_rows[0].id]

  asyncio.run(scenario())


def test_edit_future_instance_date_only_rule_choice_is_a_noop_note(tmp_path, monkeypatch):
  """A date-only edit + choice 1 cannot apply (a rule has no date): the
  modal refuses with the sentinel and the dialog explains inline, still
  open; nothing touched anywhere."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)
  _seed_future_rule(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      dialog, _projected_id = await _open_future_instance(app, pilot)
      dialog._fields["entry-date"].value = "2026-11-01"  # only the date moves
      await pilot.press("enter")
      await pilot.press("enter")
      await pilot.press("enter")
      await pilot.press("enter")  # submit (future)
      await pilot.pause()
      assert isinstance(app.screen, FutureInstanceChoice)
      await pilot.press("1")
      await pilot.pause()
      # Back on the (still-open) entry dialog with the explanation.
      assert isinstance(app.screen, EntryScreen)
      error_text = str(app.screen.query_one("#entry-error").render())
      assert "alleen de datum" in error_text
      from financials.model import load_expected as _load_expected

      assert _load_expected() == []
      assert load_recurrences()[0].exceptions == []

  asyncio.run(scenario())


def test_edit_future_instance_modal_esc_returns_to_the_form(tmp_path, monkeypatch):
  """Esc on the modal returns to the entry form untouched: no save, no
  modal pending, the dialog's values intact."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)
  _seed_future_rule(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      dialog, _projected_id = await _open_future_instance(app, pilot)
      dialog._fields["entry-amount"].value = "-18.00"
      await pilot.press("enter")
      await pilot.pause()
      assert isinstance(app.screen, FutureInstanceChoice)
      await pilot.press("escape")
      await pilot.pause()
      assert isinstance(app.screen, EntryScreen)
      assert app.screen._fields["entry-amount"].value == "-18.00"
      error_text = str(app.screen.query_one("#entry-error").render()) or ""
      assert "alleen de datum" not in error_text
      assert load_recurrences()[0].amount == -15.0

  asyncio.run(scenario())


def test_edit_land_rule_instance_still_commits_without_modal(tmp_path, monkeypatch):
  """The landed-instance flow is untouched: edit-save on the Sep-1
  instance (date ≤ today) commits WITHOUT any modal."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)
  rule = _seed_future_rule(journal)
  from datetime import date as _date

  from financials.recurrences import instance_id as _iid

  landed_id = _iid(rule, _date(2026, 9, 1))  # ≤ TEST_TODAY (09-28)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      table = app.query_one("#ledger-table")
      table.move_cursor(row=table.get_row_index(landed_id), scroll=False)
      await pilot.press("enter")
      await pilot.pause()
      dialog = app.screen
      assert isinstance(dialog, EntryScreen)
      dialog._fields["entry-amount"].value = "-18.00"
      await pilot.press("enter")  # submit → landed rule path commits
      await pilot.pause()
      from financials.journal import load_ledger

      ledger = load_ledger(journal)
      committed = [e for e in ledger.transactions if e.postings.get("checking") == -18.0]
      assert len(committed) == 1
      assert not isinstance(app.screen, FutureInstanceChoice)

  asyncio.run(scenario())
