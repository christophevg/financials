"""Tests for the TUI (step 1): build_view knobs + pilot-driven app tests.

Store isolation: the TUI flow reads journal + expected + recurrences +
groups. Conftest's autouse fixture covers journal + expected; the tests
isolate the other two stores here. Today is passed into the app
explicitly (LedgerTUI(today=...)), so no date patching is needed. The
add flow (tui/add.py) additionally READS the config (approved
categories) — patched per-test (categories can be personal).
"""

from __future__ import annotations

import asyncio
from datetime import date

from textual.widgets import Static

from financials.commands import cmd_add
from financials.config import FinancialsConfig
from financials.journal import Journal
from financials.ledger_view import build_view
from financials.model import STATUS_EXPECTED, Transaction, save_expected
from financials.recurrences import Recurrence, load_recurrences, save_recurrences
from financials.tui import KIND_COMMITTED, LedgerTUI
from financials.tui.add import (
  _FIELD_ORDER,
  AddScreen,
  CategoryAutocomplete,
  _Field,
)
from financials.tui.entry import EntryScreen

TEST_TODAY = date(2026, 9, 28)


def _pin_expected_today(monkeypatch) -> None:
  """Pin the TODAY-clock of the EXPECTED store's future gate (expected.
  add_expected reads its own module-global datetime.date) to TEST_TODAY:
  both the AddScreen's future-dispatch check and add_expected's gate must
  agree, or a save the screen accepts is refused by the gate (a literal
  future date goes stale relative to the real clock)."""
  FakeDate = type(
    "FakeDate",
    (date,),
    {"today": classmethod(lambda cls: TEST_TODAY)},
  )
  monkeypatch.setattr("financials.expected.date", FakeDate)


def _isolated(monkeypatch, tmp_path) -> Journal:
  """Point every store the TUI flow reads at tmp_path, and pin the
  recurrence flows' TODAY: rule-instance resolution (_find_instance) and
  commit use their own clock, not the view's `today` argument."""
  from financials import ledger_view as lv

  journal = Journal(tmp_path / "journal.jsonl")
  monkeypatch.setattr(lv, "command_journal", lambda: journal)
  monkeypatch.setattr(
    "financials.recurrences.recurrences_file", lambda: tmp_path / "recurrences.json"
  )
  monkeypatch.setattr("financials.model.expected_file", lambda: tmp_path / "expected.json")
  monkeypatch.setattr("financials.model.groups_file", lambda: tmp_path / "groups.json")
  monkeypatch.setattr("financials.recurrence_cli.TODAY", lambda: TEST_TODAY)
  return journal


def _categories(monkeypatch, tmp_path) -> None:
  """Pinned category list (config can be personal — never live)."""
  monkeypatch.setattr(
    "financials.config.get_config",
    lambda: FinancialsConfig(categories=["Inkomsten", "Uitgaven", "Overdracht"], data_dir=tmp_path),
  )


# --- build_view knobs --------------------------------------------------------


def test_days_back_bounds_the_actuals_window(tmp_path, monkeypatch):
  """days_back=3 keeps exactly [today-2, today]; older rows stay out."""
  journal = _isolated(monkeypatch, tmp_path)
  cmd_add("2026-09-24", "Te oud", "Uitgaven", -10.0, journal=journal)
  cmd_add("2026-09-26", "Huur", "Uitgaven", -550.0, journal=journal)
  cmd_add("2026-09-27", "Boodschappen", "Uitgaven", -65.0, journal=journal)
  view = build_view(days=30, project=0, days_back=3, today=TEST_TODAY)
  names = [t.description for t in view.actuals]
  assert "Huur" in names and "Boodschappen" in names and "Te oud" not in names


def test_days_back_default_keeps_the_list_window(tmp_path, monkeypatch):
  """Without days_back the window is exactly `days` (the list behavior)."""
  journal = _isolated(monkeypatch, tmp_path)
  cmd_add("2026-09-10", "Salaris", "Inkomsten", 2000.0, journal=journal)
  view = build_view(days=3, project=0, today=TEST_TODAY)
  assert view.actuals == []


def test_projection_horizon_extends_the_cut(tmp_path, monkeypatch):
  """projection_horizon=year end keeps December instances that a
  project=0 cut would drop."""
  journal = _isolated(monkeypatch, tmp_path)
  cmd_add("2026-09-20", "Salaris", "Inkomsten", 2000.0, journal=journal)
  save_recurrences(
    [
      Recurrence(
        description="Huur",
        category="Uitgaven",
        amount=-550.0,
        frequency="monthly",
        day=1,
        start="2026-01-01",
      )
    ]
  )
  view = build_view(
    days=3,
    project=0,
    projection_horizon=date(2026, 12, 31),
    today=TEST_TODAY,
  )
  future_dates = [row[0].date for row in view.future]
  assert "2026-10-01" in future_dates and "2026-12-01" in future_dates


def test_tui_horizon_crosses_the_years_end(tmp_path, monkeypatch):
  """The TUI's projection_horizon is a rolling 365 days from today: on a
  late-December `today` a JANUARY instance must render with a real
  balance — the old date(today.year, 12, 31) wall cut the table at the
  year's last instance."""
  journal = _isolated(monkeypatch, tmp_path)
  cmd_add("2026-12-20", "Salaris", "Inkomsten", 2000.0, journal=journal)
  save_recurrences(
    [
      Recurrence(
        description="Huur",
        category="Uitgaven",
        amount=-550.0,
        frequency="monthly",
        day=1,
        start="2026-01-01",
      )
    ]
  )
  late_today = date(2026, 12, 30)
  view = build_view(
    days=3,
    project=0,
    projection_horizon=date(2027, 12, 30),  # = today + 365 days
    today=late_today,
  )
  rows = {(row[0].date, row[0].description): row for row in view.future}
  jan = rows[("2027-01-01", "Huur")]
  assert jan[1] is not None  # a real projected checking balance
  assert jan[1] < 2000.0  # Huur moved it down from the Salaris seed
  feb = rows[("2027-02-01", "Huur")]
  assert feb[1] is not None
  assert feb[1] == round(jan[1] - 550.0, 2)  # the walk continues, same rule


# --- the Textual app (pilot) ---------------------------------------------------


def _seed(journal: Journal) -> None:
  cmd_add("2026-09-26", "Huur", "Uitgaven", -550.0, journal=journal)
  cmd_add("2026-09-27", "Boodschappen", "Uitgaven", -65.0, journal=journal)


def test_app_renders_rows_and_sections(tmp_path, monkeypatch):
  journal = _isolated(monkeypatch, tmp_path)
  _seed(journal)
  save_expected(
    [
      Transaction(
        id="e9001",
        date="2026-09-27",
        description="Cadeau",
        category="Uitgaven",
        amount_eur=-25.0,
        status=STATUS_EXPECTED,
      )
    ]
  )

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test():
      table = app.query_one("#ledger-table")
      # 2 actuals + 1 section separator (OPEN) + 1 open row; no rules in
      # this seed, so no PROJECTIE section. No history rows in this seed
      # (both rows are inside the 3-day window).
      assert table.row_count == 4
      assert "e9001" in table.row_ids
      assert None in table.row_ids  # separators are not entries

  asyncio.run(scenario())


# --- step 3: the add dialog ---------------------------------------------------


def test_a_opens_add_dialog(tmp_path, monkeypatch):
  """`a` from the ledger view opens the AddScreen (date pre-filled with
  today, focus on the date field); Esc cancels back to the ledger."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.press("a")
      await pilot.pause()
      screen = app.screen
      assert isinstance(screen, AddScreen)
      assert screen._fields["add-date"].value == TEST_TODAY.isoformat()
      assert screen._fields["add-date"].has_focus
      await pilot.press("escape")
      await pilot.pause()
      assert not isinstance(app.screen, AddScreen)

  asyncio.run(scenario())


def test_add_dialog_layout_pairs_are_unshifted(tmp_path, monkeypatch):
  """The autocomplete floats at SCREEN level (overlay): the form grid
  holds exactly 5 label+input pairs, one row each, all inputs in the
  same column. Regression gate: a grid child autocomplete consumed a
  cell and shifted every pair after Categorie (owner screenshot). Also
  locks the 5-row cap (library default is 12): six categories in the
  config → the list shows 5 (auto-shrinks below the cap)."""
  journal = _isolated(monkeypatch, tmp_path)
  # Six categories so the 5-row cap actually engages (3 would
  # auto-shrink the list below it).
  monkeypatch.setattr(
    "financials.config.get_config",
    lambda: FinancialsConfig(
      categories=["Aaa", "Bbb", "Ccc", "Ddd", "Eee", "Uitgaven"],
      data_dir=tmp_path,
    ),
  )
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.press("a")
      await pilot.pause()
      screen = app.screen
      assert isinstance(screen, AddScreen)
      # Exactly 10 in-flow grid children (2 per field row) — no
      # autocomplete riding a row.
      children = screen.query("#add-grid > *")
      assert len(children) == 10, f"grid children: {[w.id or type(w).__name__ for w in children]}"
      # The autocomplete exists, at screen level (not a grid child).
      assert screen.query_one("#add-category-ac") is not None
      assert not screen.query("#add-grid > #add-category-ac")
      # The five inputs sit in five distinct rows, in field order, all
      # in the same (value) column.
      inputs = [screen.query_one(f"#{fid}", _Field) for fid in _FIELD_ORDER]
      ys = [inp.region.y for inp in inputs]
      assert ys == sorted(ys) and len(set(ys)) == 5
      assert len({inp.region.x for inp in inputs}) == 1
      # Out-of-flow overlay: opening the dropdown must not move the
      # form (the form shifted up when the dropdown grew the centered
      # auto-height dialog before `position: absolute`).
      dialog = screen.query_one("#add-dialog")
      y_before = dialog.region.y
      ac = screen.query_one("#add-category-ac", CategoryAutocomplete)
      screen._fields["add-category"].focus()
      await pilot.pause()
      assert ac.display  # dropdown open
      assert dialog.region.y == y_before  # the form did not move
      # Visible rows capped at 1 (owner tuning, 2026-09-28: only the
      # best fuzzy match shows — zero vertical shift in the real
      # terminal, and typing 1-2 letters + Enter enters the category
      # fastest; the library default was 12).
      assert ac.option_list.size.height == 1

  asyncio.run(scenario())


def test_add_dialog_saves_and_refocuses_new_row(tmp_path, monkeypatch):
  """The happy path: fill the form, submit — the journal gains the
  entry, the dialog closes, and the cursor lands on the NEW row."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.press("a")
      await pilot.pause()
      screen = app.screen
      assert isinstance(screen, AddScreen)
      screen._fields["add-description"].value = "Kafe"
      screen._fields["add-category"].value = "Uitgaven"
      screen._fields["add-amount"].value = "-38.93"
      await pilot.pause()
      # Enter walks date → description → category (exact value, the
      # dropdown is hidden → Submitted → accepted) → amount; Enter on
      # the saldo field submits (blank = accept the projection).
      await pilot.press("enter", "enter", "enter", "enter", "enter")
      await pilot.pause()
      assert not isinstance(app.screen, AddScreen)  # dialog closed
      table = app.query_one("#ledger-table")
      new_id = table.selected_id()
      assert new_id is not None
      # The cursor sits on the new row: Kafe / Uitgaven, -38.93.
      cells = table.get_row_at(table.cursor_row)
      assert cells[0].plain == TEST_TODAY.isoformat()
      assert "Kafe" in cells[1].plain and "Uitgaven" in cells[1].plain
      assert cells[2].plain == "-38.93"
      # The journal holds the new entry.
      from financials.journal import load_ledger

      ledger = load_ledger(journal)
      assert ledger.find(new_id)[0].description == "Kafe"

  asyncio.run(scenario())


def test_add_category_dropdown_fuzzy_completes_and_advances(tmp_path, monkeypatch):
  """The real category path: focus the field → the dropdown offers ALL
  approved categories (empty input); typing narrows fuzzily; Enter
  completes the highlighted match and advances to Bedrag; finishing
  the form saves the entry."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.press("a")
      await pilot.pause()
      screen = app.screen
      assert isinstance(screen, AddScreen)
      await pilot.press("enter", "enter")  # date → description → category
      await pilot.pause()
      ac = screen.query_one("#add-category-ac", CategoryAutocomplete)
      # Empty input + focus → the full approved list is offered.
      assert ac.display
      assert ac.option_list.option_count == 3
      await pilot.press("u", "i", "t")  # fuzzy: only Uitgaven matches
      await pilot.pause()
      assert ac.option_list.option_count == 1
      screen._fields["add-description"].value = "Kafe"  # still blank
      await pilot.press("enter")  # complete + advance (library intercept)
      await pilot.pause()
      assert screen._fields["add-category"].value == "Uitgaven"
      assert screen._fields["add-amount"].has_focus
      # Finish the form and submit.
      screen._fields["add-amount"].value = "-38.93"
      await pilot.press("enter", "enter")
      await pilot.pause()
      assert not isinstance(app.screen, AddScreen)
      from financials.journal import load_ledger

      assert any(t.description == "Kafe" for t in load_ledger(journal).transactions)

  asyncio.run(scenario())


def test_add_escape_hides_dropdown_then_cancels(tmp_path, monkeypatch):
  """Two-stage escape: Esc with the dropdown visible hides it (dialog
  stays); a second Esc cancels the dialog with nothing saved."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.press("a")
      await pilot.pause()
      screen = app.screen
      assert isinstance(screen, AddScreen)
      await pilot.press("enter", "enter")  # walk to the category field
      await pilot.pause()
      ac = screen.query_one("#add-category-ac", CategoryAutocomplete)
      assert ac.display  # the dropdown is open
      await pilot.press("escape")
      await pilot.pause()
      assert not ac.display  # hidden only — the dialog stays open
      assert isinstance(app.screen, AddScreen)
      await pilot.press("escape")
      await pilot.pause()
      assert not isinstance(app.screen, AddScreen)
      # Nothing saved (the seed's 2 rows only).
      from financials.journal import load_ledger

      assert len(load_ledger(journal).transactions) == 2

  asyncio.run(scenario())


def test_add_dialog_rejects_bad_category_then_saves(tmp_path, monkeypatch):
  """A non-approved category shows an inline error and saves nothing;
  after fixing the field, resubmitting saves."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.press("a")
      await pilot.pause()
      screen = app.screen
      assert isinstance(screen, AddScreen)
      screen._fields["add-description"].value = "Kafe"
      screen._fields["add-category"].value = "NietGoedgekeurd"
      screen._fields["add-amount"].value = "-5.00"
      await pilot.pause()
      await pilot.press("enter", "enter", "enter", "enter", "enter")
      await pilot.pause()
      # Still open, nothing saved: the category step refused (not an
      # approved category) — the seed's 2 rows are unchanged (no
      # expected content in this seed → no OPEN section).
      assert isinstance(app.screen, AddScreen)
      table = app.query_one("#ledger-table")
      assert len(table.row_ids) == 2
      # Fix the category; focus is still on the category field — Enter
      # accepts the exact value, then walks on.
      screen._fields["add-category"].value = "Uitgaven"
      await pilot.pause()
      await pilot.press("enter", "enter", "enter")
      await pilot.pause()
      assert not isinstance(app.screen, AddScreen)
      assert "Kafe" in table.get_row_at(table.cursor_row)[1].plain

  asyncio.run(scenario())


def test_add_dialog_future_date_goes_to_expected(tmp_path, monkeypatch):
  """A future date routes to the expected register (no journal entry):
  the dialog closes, the new expected row sits in PROJECTIE, cursor on
  it, and the journal is untouched."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.press("a")
      await pilot.pause()
      screen = app.screen
      assert isinstance(screen, AddScreen)
      # Pin add_expected's future gate to TEST_TODAY: the date below is NOT a
      # rule instance (a computed date would drift out of the pinned
      # projection horizon once the real clock advances ~3 months), and the
      # gate must agree with the screen's own future-dispatch (pinned
      # today), else the save the screen accepts is refused.
      _pin_expected_today(monkeypatch)
      screen._fields["add-date"].value = "2026-10-01"
      screen._fields["add-description"].value = "Verjaardag"
      screen._fields["add-category"].value = "Uitgaven"
      screen._fields["add-amount"].value = "-100.00"
      await pilot.press("enter", "enter", "enter", "enter", "enter")
      await pilot.pause()
      assert not isinstance(app.screen, AddScreen)
      table = app.query_one("#ledger-table")
      new_id = table.selected_id()
      assert new_id is not None and new_id.startswith("e")
      # The cursor sits on the new row in the projection section.
      cells = table.get_row_at(table.cursor_row)
      assert cells[0].plain == "2026-10-01"
      assert "Verjaardag" in cells[1].plain
      # The journal is untouched (expected is a separate store).
      from financials.journal import load_ledger

      assert all(t.description != "Verjaardag" for t in load_ledger(journal).transactions)

  asyncio.run(scenario())


def test_add_dialog_escape_aborts_midway(tmp_path, monkeypatch):
  """Esc from a field cancels with nothing saved (the CLI's 'q') — the
  app itself does NOT quit (the field's escape binding wins over the
  app's quit binding)."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.press("a")
      await pilot.pause()
      screen = app.screen
      assert isinstance(screen, AddScreen)
      screen._fields["add-description"].value = "Kafe"
      await pilot.press("enter")  # move off the date field
      await pilot.pause()
      await pilot.press("escape")  # cancel mid-form
      await pilot.pause()
      # Back on the ledger's default screen (no quit, no dialog).
      assert app.screen is app.screen_stack[0]
      from financials.journal import load_ledger

      assert all(t.description != "Kafe" for t in load_ledger(journal).transactions)

  asyncio.run(scenario())


def test_cursor_moves_and_clamps(tmp_path, monkeypatch):
  journal = _isolated(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      last = table.row_count - 1
      await pilot.pause()  # let the deferred initial-position callback run
      # Initial position: no projection in this seed → the anchor is
      # the last row (cursor starts there, viewport from the top).
      assert table.cursor_row == last
      await pilot.press("k")  # one row up
      assert table.cursor_row == last - 1
      await pilot.press("j")  # back down, clamped at the bottom
      await pilot.press("j")
      assert table.cursor_row == last
      await pilot.press("home")
      assert table.cursor_row == 0
      await pilot.press("end")
      assert table.cursor_row == last

  asyncio.run(scenario())


def test_history_scrolls_in_above_the_window(tmp_path, monkeypatch):
  """The table holds the full committed history; the cursor anchors on
  the first actual row (the default window), and k/↑ from there walks
  back into history down to the first transaction."""
  journal = _isolated(monkeypatch, tmp_path)
  # One row older than the 3-day window, one inside it.
  cmd_add("2026-09-20", "Salaris", "Inkomsten", 2000.0, journal=journal)
  cmd_add("2026-09-27", "Boodschappen", "Uitgaven", -65.0, journal=journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      await pilot.pause()  # let the deferred initial-position callback run
      # 1 history row (09-20) + 1 actual (09-27); no separators (no
      # open rows, no projection in this seed). Journaled ids are
      # content hashes; assert the Datum column per position instead.
      assert table.row_count == 2
      assert table.get_row_at(0)[0].plain == "2026-09-20"
      assert table.get_row_at(1)[0].plain == "2026-09-27"
      # No PROJECTIE section here: the anchor is the last row, so the
      # cursor starts there (the 10-rows-above rule clamps at the top).
      assert table.cursor_row == 1
      # Scroll up into history, clamped at the first transaction.
      await pilot.press("k")
      assert table.cursor_row == 0
      await pilot.press("k")
      assert table.cursor_row == 0

  asyncio.run(scenario())


def test_initial_position_anchored_on_projection(tmp_path, monkeypatch):
  """On open, the cursor rests on the entry closest to today,
  vertically centered: rows dated before it in the upper half, the
  coming rows in the lower half (clamped at the table top this early)."""
  journal = _isolated(monkeypatch, tmp_path)
  # Older history (3 rows) + actuals (2 rows) + an expected entry (the
  # OPEN section) + a monthly rule (the PROJECTIE section).
  cmd_add("2026-08-01", "Oud", "Uitgaven", -10.0, journal=journal)
  cmd_add("2026-09-26", "Huur", "Uitgaven", -550.0, journal=journal)
  cmd_add("2026-09-27", "Boodschappen", "Uitgaven", -65.0, journal=journal)
  save_expected(
    [
      Transaction(
        id="e9001",
        date="2026-09-27",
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
      await pilot.pause()  # let the deferred initial-position callback run
      # Rows: 1 history + 2 actuals + 1 OPEN sep + 2 open rows (e9001
      # + the rule's 09-05 instance inside the grace lookback)
      # + 1 PROJECTIE sep + instances across the rolling 365-day
      # horizon (2026-10 … 2027-09, twelve monthly instances)
      # = 19 rows; the closest-to-TEST_TODAY (09-28) ENTRY is the
      # 09-27 Boodschappen actual (1 day back; no row closer on
      # either side).
      assert table.row_count == 19
      # The cursor row renders Boodschappen (committed rows carry
      # hashed ids — find rows by rendered text, not by row key).
      merged = table.get_row_at(table.cursor_row)[1].plain
      assert merged.splitlines()[-1] == "Boodschappen / Uitgaven"
      anchor = table.cursor_row
      # Centering: the anchor's view top minus half-viewport lines,
      # snapped to a row start — row 0 starts at line 0.
      anchor_line = anchor * 2  # no separators above the anchor: 2-line rows
      top_line = max(0, anchor_line - (table.scrollable_content_region.height - 2) // 2)
      start = 0
      for height in (2,) * anchor:
        if start + height > top_line:
          break
        start += height
      assert table.scroll_y == start
      assert table.scroll_y <= anchor_line  # the anchor is on screen

  asyncio.run(scenario())


def test_initial_position_tie_prefers_today_or_later(tmp_path, monkeypatch):
  """A row dated exactly today outranks its neighbours; with no row ON
  today, the future-side row wins the equal-distance tie."""
  journal = _isolated(monkeypatch, tmp_path)
  cmd_add("2026-09-25", "Huur", "Uitgaven", -550.0, journal=journal)
  cmd_add("2026-09-26", "Gisteren", "Uitgaven", -5.0, journal=journal)
  save_recurrences(
    [
      Recurrence(
        description="Sport",
        category="Uitgaven",
        amount=-30.0,
        frequency="weekly",
        day=TEST_TODAY.isoweekday(),
        start="2026-09-28",
      )
    ]
  )

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      await pilot.pause()
      # Gisteren is 2 days back; the rule's first instance is ON
      # TEST_TODAY — distance 0 beats the 2-day-back row outright
      # (line 2 of the merged column is "description / category").
      assert table.get_row_at(table.cursor_row)[1].plain.splitlines()[-1].startswith("Sport")

  asyncio.run(scenario())


def test_initial_position_on_a_ledger_with_group_rollup(tmp_path, monkeypatch):
  """The owner's live case: an UNCOMMITTED group collapses into ONE
  📁 rollup row in the PLAIN ledger (id g####, dated after today). That
  row must NOT hijack the landing (the old any-group-row branch did)
  and must COUNT as a dated candidate: the anchor is the nearest row —
  the 09-30 instance (delta 2) beats the rollup on 10-01 (delta 3) and
  the 09-20 Salaris (delta 8)."""
  from financials.groups import add_member, create_group
  from financials.recurrences import instance_id

  journal = _isolated(monkeypatch, tmp_path)
  cmd_add("2026-09-20", "Salaris", "Inkomsten", 2000.0, journal=journal)
  card = Recurrence(
    description="Card",
    category="Uitgaven",
    amount=-40.0,
    frequency="monthly",
    day=1,
    start="2026-01-01",
  )
  sub = Recurrence(
    description="Abonnement",
    category="Vast",
    amount=-9.99,
    frequency="monthly",
    day=30,
    start="2026-01-30",
  )
  save_recurrences([card, sub])
  card_oct = instance_id(card, date(2026, 10, 1))
  create_group("Mastercard october")
  add_member("g0001", card_oct)  # collapses into the rollup

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      await pilot.pause()
      # The rollup renders in the plain ledger (no g-needle active)…
      assert app._filter == ""
      assert any(
        rid and table.get_row_at(i)[1].plain.splitlines()[-1].startswith("📁")
        for i, rid in enumerate(table.row_ids)
      )
      # …but the anchor is the NEAREST dated row: the 09-30
      # Abonnement instance (delta 2 < rollup's 3 < Salaris' 8).
      merged = table.get_row_at(table.cursor_row)[1].plain.splitlines()[-1]
      assert merged.startswith("Abonnement")

  asyncio.run(scenario())


def test_enter_opens_entry_form(tmp_path, monkeypatch):
  """Enter on an entry row opens the Phase B entry form (the editable
  replacement of the readonly detail): prefilled with the row, nothing
  focused; space closes the preview, Esc too."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  cmd_add("2026-09-27", "Boodschappen", "Uitgaven", -65.0, journal=journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      await pilot.pause()
      # Land on the actual row (no projection in this seed → last row).
      table.move_cursor(row=table.row_count - 1, scroll=False)
      await pilot.press("enter")
      await pilot.pause()
      # The dialog is the active screen, prefilled with the row.
      dialog = app.screen
      assert isinstance(dialog, EntryScreen)
      assert dialog._t.description == "Boodschappen"
      assert dialog._kind == KIND_COMMITTED
      assert dialog._fields["entry-date"].value == "2026-09-27"
      # Nothing focused on open: space closes the preview directly.
      assert app.focused is None
      await pilot.press("space")
      await pilot.pause()
      assert app.screen is not dialog  # back on the ledger view

  asyncio.run(scenario())


def test_enter_on_separator_is_a_noop(tmp_path, monkeypatch):
  """Enter on a section separator row (no entry behind it) does
  nothing: no dialog, still the ledger view."""
  journal = _isolated(monkeypatch, tmp_path)
  cmd_add("2026-09-27", "Boodschappen", "Uitgaven", -65.0, journal=journal)
  save_expected(
    [
      Transaction(
        id="e9001",
        date="2026-09-27",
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
      table = app.query_one("#ledger-table")
      await pilot.pause()
      sep_row = table.get_row_index("sep-open")
      table.move_cursor(row=sep_row, scroll=False)
      await pilot.press("enter")
      await pilot.pause()
      assert not isinstance(app.screen, EntryScreen)

  asyncio.run(scenario())


# --- Phase A: quick actions (nudge, confirm, delete) ---------------------------

from financials.tui import DeleteModal  # noqa: E402


def _cursor_on(app, description: str) -> str:
  """Move the row cursor onto the row whose merged column starts with the
  description (line 2 of the row = description/category); returns the
  row's id. get_row takes a row KEY (not an index) — get_row_at(i)."""
  table = app.query_one("#ledger-table")
  for index, entry_id in enumerate(table.row_ids):
    if entry_id is None:
      continue
    text = table.get_row_at(index)[1].plain
    if text.splitlines()[-1].startswith(description):
      table.move_cursor(row=index, scroll=False)
      return entry_id
  raise AssertionError(f"rij niet gevonden: {description}")


def test_shift_down_nudges_an_actual_row_one_day(tmp_path, monkeypatch):
  """Shift+↓ on a journaled actual: one UpdateMutation moves the date +
  1 day; the table rebuilds and the cursor re-lands on the same row."""
  journal = _isolated(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      row_id = _cursor_on(app, "Boodschappen")
      await pilot.press("shift+down")
      await pilot.pause()
      # The store shifted (find by description — hash ids stay stable).
      from financials.journal import load_ledger

      ledger = load_ledger(journal)
      dates = [e.date.isoformat() for e in ledger.transactions if e.description == "Boodschappen"]
      assert dates == ["2026-09-28"]
      # The cursor re-landed on the moved row.
      assert app.query_one("#ledger-table").selected_id() == row_id

  asyncio.run(scenario())


def test_shift_down_past_today_is_refused_with_a_toast(tmp_path, monkeypatch):
  """An actual never moves into the future: a row already ON today gets
  +1 refused — the nudge is refused, the store untouched, cursor stays."""
  from financials.journal import load_ledger

  journal = _isolated(monkeypatch, tmp_path)
  _seed(journal)  # latest actual = 2026-09-27, today = 2026-09-28
  cmd_add("2026-09-28", "Kafe", "Uitgaven", -4.0, journal=journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      _cursor_on(app, "Kafe")  # already ON today: +1 would be future
      await pilot.press("shift+down")
      await pilot.pause()
      ledger = load_ledger(journal)
      dates = [e.date.isoformat() for e in ledger.transactions if e.description == "Kafe"]
      assert dates == ["2026-09-28"]
      # The warning toast carries the refusal reason.
      assert any("nooit in de toekomst" in str(m.message) for m in app._notifications)

  asyncio.run(scenario())


def test_shift_nudge_refused_on_expected_and_rule_rows(tmp_path, monkeypatch):
  """Expected rows and projected rule instances don't nudge (the
  entry-modus / the rule owns their dates)."""
  journal = _isolated(monkeypatch, tmp_path)
  _seed(journal)
  rule = Recurrence(
    description="Abonnement",
    category="Uitgaven",
    amount=-15.0,
    frequency="monthly",
    day=28,
    start="2026-01-01",
  )
  save_recurrences([rule])
  # landed instance (TEST_TODAY, day=28) → OPEN section

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      _cursor_on(app, "Abonnement")
      await pilot.press("shift+down")
      await pilot.pause()
      # The rule store is untouched (no exception recorded).
      from financials.recurrences import load_recurrences

      assert load_recurrences()[0].exceptions == []

  asyncio.run(scenario())


def test_c_confirms_a_landed_rule_instance_zero_prompt(tmp_path, monkeypatch):
  """`c` on a landed rule instance commits it with the rule's values
  (commit_instance): the journal gains the actual, no dialog opened."""
  journal = _isolated(monkeypatch, tmp_path)
  _seed(journal)
  rule = Recurrence(
    description="Abonnement",
    category="Uitgaven",
    amount=-15.0,
    frequency="monthly",
    day=28,
    start="2026-01-01",
  )
  save_recurrences([rule])

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      _cursor_on(app, "Abonnement")
      await pilot.press("c")
      await pilot.pause()
      from financials.journal import load_ledger

      ledger = load_ledger(journal)
      committed = [e for e in ledger.transactions if e.description == "Abonnement"]
      assert len(committed) == 1
      assert committed[0].postings.get("checking") == -15.0
      # No modal opened (zero-prompt): still the ledger view under any
      # toast — the screen count is unchanged after the rebuild.
      assert not isinstance(app.screen, (EntryScreen, DeleteModal))

  asyncio.run(scenario())


def test_c_on_future_rule_instance_is_refused(tmp_path, monkeypatch):
  """A future instance is not confirmable zero-prompt: the refusal toast
  names the reason and nothing is journaled."""
  journal = _isolated(monkeypatch, tmp_path)
  _seed(journal)
  rule = Recurrence(
    description="Abonnement",
    category="Uitgaven",
    amount=-15.0,
    frequency="monthly",
    day=1,
    start="2026-01-01",
  )
  save_recurrences([rule])  # next instance 2026-10-01 → PROJECTIE
  from datetime import date as _date

  from financials.recurrences import instance_id as _iid

  projected_id = _iid(rule, _date(2026, 10, 1))

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      # Cursor onto the PROJECTED Oct-1 instance by its row id (the landed
      # Sep-1 instance shares the description — id is unambiguous).
      table = app.query_one("#ledger-table")
      table.move_cursor(row=table.get_row_index(projected_id), scroll=False)
      await pilot.press("c")
      await pilot.pause()
      from financials.journal import load_ledger

      ledger = load_ledger(journal)
      # Nothing landed: the rule's instance is virtual, no commit may
      # exist for it (the rule seeds no journal rows).
      landed = [e for e in ledger.transactions if e.description == "Abonnement"]
      assert landed == []
      assert any("nog toekomst" in str(m.message) for m in app._notifications)

  asyncio.run(scenario())


def test_c_confirms_a_landed_expected_row(tmp_path, monkeypatch):
  """`c` on a landed e####: the actual lands, the e-row retires (the
  id re-points), cursor on the committed row."""
  journal = _isolated(monkeypatch, tmp_path)
  _seed(journal)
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
      await pilot.press("c")
      await pilot.pause()
      from financials.model import load_expected

      assert load_expected() == []  # retired
      from financials.journal import load_ledger

      ledger = load_ledger(journal)
      landed = [e for e in ledger.transactions if e.description == "Cadeau"]
      assert len(landed) == 1
      # The cursor re-landed on the committed row (new hash id ≠ e9001).
      landed_id = landed[0].id
      assert app.query_one("#ledger-table").selected_id() == landed_id

  asyncio.run(scenario())


def test_backspace_opens_the_delete_modal_and_ja_deletes(tmp_path, monkeypatch):
  """backspace on an actual row opens the modal; typing 'ja' + Enter
  journals the delete; the row disappears from the table."""
  journal = _isolated(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      _cursor_on(app, "Boodschappen")
      await pilot.press("backspace")
      await pilot.pause()
      assert isinstance(app.screen, DeleteModal)
      from textual.widgets import Input

      modal = app.screen
      modal.query_one("#delete-confirm", Input).value = "ja"
      await pilot.press("enter")
      await pilot.pause()
      from financials.journal import load_ledger

      ledger = load_ledger(journal)
      assert not [e for e in ledger.transactions if e.description == "Boodschappen"]
      table = app.query_one("#ledger-table")
      assert "Boodschappen" not in "".join(
        table.get_row_at(i)[1].plain for i in range(table.row_count)
      )

  asyncio.run(scenario())


def test_delete_modal_bare_enter_is_never_yes(tmp_path, monkeypatch):
  """The CLI's gate: an empty confirm input + Enter = cancel, nothing
  removed, modal closed."""
  journal = _isolated(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      _cursor_on(app, "Boodschappen")
      await pilot.press("backspace")
      await pilot.pause()
      await pilot.press("enter")  # empty input → not 'ja'
      await pilot.pause()
      from financials.journal import load_ledger

      ledger = load_ledger(journal)
      assert [e for e in ledger.transactions if e.description == "Boodschappen"]
      assert not isinstance(app.screen, DeleteModal)

  asyncio.run(scenario())


def test_backspace_on_rule_instance_suppresses_the_occurrence(tmp_path, monkeypatch):
  """backspace on a projected r: row: after 'ja' the instance's date
  joins the rule's exceptions (the rule keeps running)."""
  journal = _isolated(monkeypatch, tmp_path)
  _seed(journal)
  rule = Recurrence(
    description="Abonnement",
    category="Uitgaven",
    amount=-15.0,
    frequency="monthly",
    day=28,
    start="2026-01-01",
  )
  save_recurrences([rule])

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      # Cursor onto the LANDED Sep-28 instance by id (the projected
      # Oct-28 row shares the description — the id is unambiguous).
      from financials.recurrences import instance_id as _iid

      table = app.query_one("#ledger-table")
      table.move_cursor(row=table.get_row_index(_iid(rule, TEST_TODAY)), scroll=False)
      await pilot.press("backspace")
      await pilot.pause()
      from textual.widgets import Input

      modal = app.screen
      modal.query_one("#delete-confirm", Input).value = "ja"
      await pilot.press("enter")
      await pilot.pause()
      from financials.recurrences import load_recurrences

      assert load_recurrences()[0].exceptions == [TEST_TODAY.isoformat()]

  asyncio.run(scenario())


# --- Phase C: the rule form (`r`) ----------------------------------------------


def rule_screen(app):  # type: ignore[no-untyped-def]
  """The pushed RuleScreen (the caller has already pressed `r`)."""
  from financials.tui.rules import RuleScreen

  screen = app.screen
  assert isinstance(screen, RuleScreen)
  return screen


def test_r_opens_rule_form_with_defaults_and_esc_cancels(tmp_path, monkeypatch):
  """`r` opens the RuleScreen with the CLI's defaults (frequentie
  monthly, dag/maand/start from the pinned TEST_TODAY, end empty);
  Esc cancels — no rule is stored."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.press("r")
      await pilot.pause()
      screen = rule_screen(app)
      assert screen._fields["rule-frequency"].value == "monthly"
      assert screen._fields["rule-day"].value == "28"
      assert screen._fields["rule-month"].value == "9"
      assert screen._fields["rule-start"].value == "2026-09-28"
      assert screen._fields["rule-end"].value == ""
      # Opens with nothing focused (the entry.py contract — space closes).
      assert not screen._fields["rule-description"].has_focus
      await pilot.press("escape")
      await pilot.pause()
      assert not isinstance(app.screen, type(screen))  # closed
      assert load_recurrences() == []  # nothing stored

  asyncio.run(scenario())


def test_rule_form_monthly_save_expands_projection(tmp_path, monkeypatch):
  """The happy monthly path: fill omschrijving/categorie/bedrag, Enter
  the rest (defaults) — the rule persists with the CLI defaults (day
  28, start today) and the rebuilt view's PROJECTIE shows Oct-28 (the
  Sep-28 instance is today → OPEN/actuals window, not PROJECTIE)."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.press("r")
      await pilot.pause()
      screen = rule_screen(app)
      screen._fields["rule-description"].value = "Cursus"
      screen._fields["rule-category"].value = "Uitgaven"
      screen._fields["rule-amount"].value = "-45.00"
      await pilot.pause()
      # Enter-walk: description → category → amount → frequency →
      # day → month → start → end-submits. (Category exact → accepted.)
      await pilot.press("enter", "enter", "enter", "enter", "enter", "enter", "enter", "enter")
      await pilot.pause()
      from financials.tui.rules import RuleScreen as RS

      assert not isinstance(app.screen, RS)  # dialog closed
      rules = load_recurrences()
      assert len(rules) == 1
      rule = rules[0]
      assert rule.description == "Cursus"
      assert rule.category == "Uitgaven"
      assert rule.amount == -45.0
      assert rule.frequency == "monthly"
      assert rule.day == 28
      assert rule.start == "2026-09-28"
      # The projection re-expanded: the rule's first FUTURE instance is
      # visible in the table (row keys carry r:-ids).
      table = app.query_one("#ledger-table")
      from financials.recurrences import instance_id as _iid

      assert _iid(rule, date(2026, 10, 28)) in table.row_ids

  asyncio.run(scenario())


def test_rule_form_weekly_anchor_snaps_start(tmp_path, monkeypatch):
  """Weekly + a weekday token in the Start field: the token snaps the
  anchor forward (`vr` from 2026-09-28 = Monday → 2026-10-02)."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.press("r")
      await pilot.pause()
      screen = rule_screen(app)
      screen._fields["rule-description"].value = "Boodschappen-auto"
      screen._fields["rule-category"].value = "Uitgaven"
      screen._fields["rule-amount"].value = "-60.00"
      screen._fields["rule-frequency"].value = "weekly"
      screen._fields["rule-start"].value = "vr"
      await pilot.pause()
      await pilot.press("enter", "enter", "enter", "enter", "enter", "enter", "enter", "enter")
      await pilot.pause()
      rules = load_recurrences()
      assert len(rules) == 1
      assert rules[0].frequency == "weekly"
      assert rules[0].start == "2026-10-02"  # Friday on/after 2026-09-28

  asyncio.run(scenario())


def test_rule_form_rejections_render_inline(tmp_path, monkeypatch):
  """Untouched submit (bedrag 0) and a non-approved category are
  refused INLINE (the dialog stays open, nothing is stored); the
  error Static carries the reason."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.press("r")
      await pilot.pause()
      screen = rule_screen(app)
      # Untouched: enter-with-nothing-focused submits as-is → rejected.
      await pilot.press("enter")
      await pilot.pause()
      error = str(screen.query_one("#rule-error", Static).render())
      assert "bedrag" in error
      assert load_recurrences() == []  # nothing stored
      # Bad category: typed value refused on the walk, dialog stays.
      # (Submit #1 focused the amount field — its walk starts THERE:
      # 6 Enters = amount→freq→day→month→start→end→submit.)
      screen._fields["rule-description"].value = "Test"
      screen._fields["rule-category"].value = "NietGoedgekeurd"
      screen._fields["rule-amount"].value = "-10.00"
      await pilot.pause()
      await pilot.press("enter", "enter", "enter", "enter", "enter", "enter")
      await pilot.pause()
      error = str(screen.query_one("#rule-error", Static).render())
      assert "goedgekeurd" in error
      assert isinstance(app.screen, type(screen))  # still open
      assert load_recurrences() == []

  asyncio.run(scenario())


# --- Phase C: the `/` filter -----------------------------------------------------


def test_slash_filter_live_filters_and_esc_clears(tmp_path, monkeypatch):
  """`/` opens the bar; typing rebuilds the view per keystroke (only
  matching rows remain, in every section); Esc clears back to the
  unfiltered view. Balances never move (build_view's view-aid
  contract) — the checking column of a surviving row is identical.
  Entry ids are content hashes — captured from the table, never
  assumed."""
  journal = _isolated(monkeypatch, tmp_path)
  _seed(journal)
  cmd_add("2026-09-25", "Salaris", "Inkomsten", 2000.0, journal=journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      table = app.query_one("#ledger-table")
      rows_before = table.row_count
      # The Huur row, pre-filter: (id, checking cell) as (id, balance cell).
      huur_id = next(
        rid
        for rid in table.row_ids
        if rid and "Huur" in table.get_row_at(table.row_ids.index(rid))[1].plain
      )
      saldo_before = table.get_row_at(table.row_ids.index(huur_id))[3].plain
      await pilot.press("slash")
      await pilot.pause()
      bar = app.query_one("#filter-bar")
      assert bar.has_focus
      # Typing live-filters: only Huur rows survive (case-insensitive).
      # The rebuild is debounced (0.12 s after the last keystroke) —
      # sleep past it; pilot.pause() does not wait for timers.
      await pilot.press("h", "u", "u", "r")
      await pilot.pause()
      assert bar.value == "huur"
      import asyncio as _asyncio

      await _asyncio.sleep(0.2)  # > _FILTER_DEBOUNCE_SECONDS
      await pilot.pause()
      cells = table.get_row_at(table.cursor_row)
      assert "Huur" in cells[1].plain
      names = [table.get_row_at(i)[1].plain for i in range(table.row_count) if table.row_ids[i]]
      assert all("huur" in n.lower() for n in names)
      assert table.row_count < rows_before
      # The surviving row's balance column is untouched.
      row = table.get_row_at(table.row_ids.index(huur_id))
      assert row[3].plain == saldo_before
      # Esc clears: back to the full unfiltered view.
      await pilot.press("escape")
      await pilot.pause()
      assert bar.value == ""
      assert table.row_count == rows_before
      assert app._filter == ""

  asyncio.run(scenario())


def test_filter_keeps_on_enter_and_cursor_survives(tmp_path, monkeypatch):
  """Enter in the bar keeps the filter (the view stays filtered, focus
  back to the table); the cursor re-lands on its row when the row
  survives a later, narrower filter."""
  journal = _isolated(monkeypatch, tmp_path)
  _seed(journal)
  cmd_add("2026-09-20", "Huur december", "Uitgaven", -1.0, journal=journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=30, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      table = app.query_one("#ledger-table")
      # Park the cursor on the Boodschappen row (its id is a hash —
      # address by description).
      target_id = next(
        rid
        for rid in table.row_ids
        if rid and "Boodschappen" in table.get_row_at(table.row_ids.index(rid))[1].plain
      )
      table.move_cursor(row=table.get_row_index(target_id), scroll=False)
      await pilot.press("slash")
      await pilot.pause()
      await pilot.press("b", "o", "o")
      await pilot.pause()
      # "boo" narrows to Boodschappen (not the Huur rows).
      cells = table.get_row_at(table.cursor_row)
      assert "Boodschappen" in cells[1].plain
      assert table.selected_id() == target_id
      # Enter keeps the filter and the cursor.
      await pilot.press("enter")
      await pilot.pause()
      assert app._filter == "boo"
      assert table.selected_id() == target_id
      assert not app.query_one("#filter-bar").has_focus  # back to the table

  asyncio.run(scenario())


def test_filter_ignores_dialog_inputs(tmp_path, monkeypatch):
  """The app-level Changed handler only acts on the filter bar: typing
  in the add dialog's inputs must not rebuild the ledger view."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      table = app.query_one("#ledger-table")
      rows_before = table.row_count
      await pilot.press("a")
      await pilot.pause()
      from financials.tui.add import AddScreen

      screen = app.screen
      assert isinstance(screen, AddScreen)
      screen._fields["add-description"].value = "x"
      await pilot.pause()
      # No rebuild fired: the row count is unchanged and the filter
      # state untouched.
      assert app.query_one("#ledger-table").row_count == rows_before
      assert app._filter == ""

  asyncio.run(scenario())


# --- the g: group browser in the TUI (the owner's 2026-12-06 design) -------------


def test_group_browser_drill_in_selection_member_edit(tmp_path, monkeypatch):
  """The owner's flow, on the one-needle rule: `/` + `g:mc` over two
  matching groups → the SELECTION list (one 📁 row per group; Enter on
  a group row DRILLS IN — the bar becomes that label, the member view
  composes with real member rows); Enter on a member row (after the
  bar is accepted away) opens the usual entry form and a save stays in
  the group view with the cursor re-landed; `/` pre-fills the bar, Esc
  unwinds to the full main view. Ids captured from the stores, never
  assumed."""
  journal = _isolated(monkeypatch, tmp_path)
  _seed(journal)
  cmd_add("2026-09-25", "Salaris", "Inkomsten", 2000.0, journal=journal)
  jumbo_id = cmd_add("2026-09-26", "Jumbo", "Uitgaven", -20.0, journal=journal)[1].id
  cafe_id = cmd_add("2026-09-26", "Cafe", "Uitgaven", -6.0, journal=journal)[1].id
  cmd_add("2026-11-01", "Tanken", "Uitgaven", -60.0, journal=journal)
  from financials import groups as groups_mod

  groups_mod.create_group("MC november")
  groups_mod.add_member("g0001", jumbo_id, cafe_id)
  groups_mod.create_group("MC oktober")

  async def scenario() -> None:
    app = LedgerTUI(days_back=3, today=TEST_TODAY)
    async with app.run_test() as pilot:
      await pilot.pause()
      table = app.query_one("#ledger-table")
      rows_main = table.row_count
      # `/` + the token via the bar: TWO matches → the selection list.
      await pilot.press("slash")
      await pilot.pause()
      for ch in "g:mc":
        await pilot.press(ch)
      await pilot.pause()
      import asyncio as _asyncio

      await _asyncio.sleep(0.2)  # > the debounce: the composition switch fires
      await pilot.pause()
      assert app._view.rollup_note.startswith("Groepen (2)")
      assert app._view.actuals and not app._view.group_members
      names = [table.get_row_at(i)[1].plain for i in range(table.row_count) if table.row_ids[i]]
      assert any("MC november (2)" in n for n in names)
      assert any("MC oktober (0)" in n for n in names)
      # The cursor landed on the first group row (the drill-in target).
      assert app._is_group_row(table.selected_id() or "")
      # The bar still has focus (typing); Enter #1 = accept (the filter
      # stays, focus back to the table, cursor re-lands on the group row
      # through the g: reload) — THEN Enter #2 on the group row: DRILL IN.
      await pilot.press("enter")
      await pilot.pause()
      assert not app.query_one("#filter-bar").has_focus
      assert app._filter == "g:mc"
      assert app._is_group_row(table.selected_id() or "")
      await pilot.press("enter")
      await _asyncio.sleep(0.05)
      await pilot.pause()
      assert app._filter == "g:MC november"
      assert app.query_one("#filter-bar").value == "g:MC november"
      assert len(app._view.group_members) == 2
      assert app._view.actuals == []  # the rollup is the note, not a row
      names = [table.get_row_at(i)[1].plain for i in range(table.row_count) if table.row_ids[i]]
      assert any("Jumbo" in n for n in names) and any("Cafe" in n for n in names)
      # The cursor landed at the top (the members section) and the table
      # holds focus (the drill handed it back — the bar isn't focused);
      # onto the Jumbo member row, Enter: the usual entry form (edit).
      jumbo_row = next(
        i
        for i in range(table.row_count)
        if table.row_ids[i] and "Jumbo" in table.get_row_at(i)[1].plain
      )
      table.move_cursor(row=jumbo_row, scroll=False)
      await pilot.press("enter")
      await pilot.pause()
      assert isinstance(app.screen, EntryScreen)
      # The edit walk: Tab starts it (nothing is focused on open);
      # through date/description/category, change the amount, submit
      # (the walk's tail). A real change → save + rebuild.
      entry_screen = app.screen
      await pilot.press("tab", "tab", "tab", "tab")  # → the amount field
      await pilot.pause()
      entry_screen._fields["entry-amount"].value = "-21.00"
      await pilot.press("enter")  # the walk's tail submits
      await pilot.pause()
      assert app._filter == "g:MC november"
      member_amounts = [t.amount_eur for t in app._view.group_members]
      assert sorted(member_amounts) == [-21.0, -6.0]  # the save re-composed the view
      # Esc-in-the-bar clears back to the main view (full composition):
      # `/` re-opens the bar pre-filled, Esc on it clears.
      await pilot.press("slash")
      await pilot.pause()
      assert app.query_one("#filter-bar").value == "g:MC november"
      await pilot.press("escape")
      await pilot.pause()
      assert app._filter == ""
      assert app._view.group_members == []
      assert app.query_one("#ledger-table").row_count == rows_main

  asyncio.run(scenario())
