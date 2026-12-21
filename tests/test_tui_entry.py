"""Tests for financials.tui.entry (Phase B): the unified entry form.

Covered: the date shorthand parser (pure), the no-focus open (space
closes, Tab starts the walk), the full walk with a save on the actual
family, the no-op preview (unchanged submit touches nothing), and the
C-mode dispatch (expected row: commit-to-actual; future-date refusal).

Store isolation: conftest covers journal + expected; recurrences are
isolated per-file in test_tui.py (this module imports its helpers).
"""

from __future__ import annotations

import asyncio
from datetime import date

from financials.commands import cmd_add
from financials.journal import load_ledger
from financials.model import STATUS_EXPECTED, Transaction, load_expected, save_expected
from financials.recurrences import Recurrence, save_recurrences
from financials.tui.entry import EntryScreen, parse_date_input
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
      # content hashes — find the row by its rendered line 2).
      merged = table.get_row_at(table.cursor_row)[1].plain
      assert merged.splitlines()[-1] == "Boodschappen edit / Uitgaven"
      edited = table.cursor_row
      assert not isinstance(app.screen, EntryScreen)
      # Centered: rows visible above AND below the edited row. The
      # scroll offset is a line offset in the mixed-height table; with
      # only entry rows (2 lines each) the math is direct.
      viewport = table.scrollable_content_region.height
      edited_line = edited * 2
      top_line = max(0, edited_line - (viewport - 2) // 2)
      expected_start = 0
      for height in (2,) * edited:
        if expected_start + height > top_line:
          break
        expected_start += height
      assert table.scroll_y == expected_start
      assert table.scroll_y < edited_line  # rows above stay visible

  asyncio.run(scenario())
