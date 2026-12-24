"""Tests for the TUI's mouse multi-select (`s`, ctrl/meta+click,
shift+click range) and the group-from-selection flow (`g` →
GroupCreateScreen → create_group_from_selection).

Store isolation: the TUI flow reads journal + expected + recurrences +
groups — _isolated pins all four (the shape of test_tui._isolated)
plus the approved categories (config can be personal — never live;
synthetic names only).

The shift semantics under test (locked by the owner): the ANCHOR is
the row under the CURSOR; shift+click ADDS the band cursor→clicked
(never replaces); the clicked row becomes the new anchor. Ctrl/meta
toggles in/out. Separators and group rollups are skipped (range) or
refused (single).
"""

from __future__ import annotations

import asyncio
from datetime import date

import pytest
from textual.coordinate import Coordinate
from textual.widgets import Static

from financials.commands import cmd_add
from financials.config import FinancialsConfig
from financials.groups import (
  Group,
  create_group_with_members,
  load_groups,
  save_groups,
)
from financials.journal import Journal
from financials.tui import GroupCreateScreen, LedgerTUI

TEST_TODAY = date(2026, 9, 28)


def _isolated(monkeypatch, tmp_path) -> Journal:
  """Point every store the TUI flow reads at tmp_path (see module doc).
  TWO journal choke points: ledger_view's (the view's boot) AND
  commands' (the groups' resolve_member chain + the CLI writers read
  through commands.command_journal)."""
  from financials import ledger_view as lv

  journal = Journal(tmp_path / "journal.jsonl")
  monkeypatch.setattr(lv, "command_journal", lambda: journal)
  monkeypatch.setattr("financials.commands.command_journal", lambda: journal)
  monkeypatch.setattr("financials.model.expected_file", lambda: tmp_path / "expected.json")
  monkeypatch.setattr(
    "financials.recurrences.recurrences_file", lambda: tmp_path / "recurrences.json"
  )
  monkeypatch.setattr("financials.model.groups_file", lambda: tmp_path / "groups.json")
  return journal


def _open_row() -> None:
  """One expected-store row dated BEFORE the test today → the OPEN band
  (written straight to the store: add_expected only accepts future
  dates, and its gate reads the REAL clock)."""
  from financials.model import STATUS_EXPECTED, Transaction, save_expected

  save_expected(
    [
      Transaction(
        id="e0001",
        date="2026-09-27",
        description="Open post",
        category_raw="Uitgaven",
        category="Uitgaven",
        amount_eur=-9.0,
        status=STATUS_EXPECTED,
      )
    ]
  )


def _categories(monkeypatch, tmp_path) -> None:
  monkeypatch.setattr(
    "financials.config.get_config",
    lambda: FinancialsConfig(categories=["Inkomsten", "Uitgaven", "Overdracht"], data_dir=tmp_path),
  )


def _seed(journal: Journal, n: int = 4) -> list[str]:
  """n synthetic committed rows (2026-09-24 .. down) → their ids."""
  ids = []
  for i in range(n):
    _mutation, entry = cmd_add(
      f"2026-09-{24 - i:02d}", f"Kostpost {i}", "Uitgaven", -5.0, journal=journal
    )
    ids.append(entry.id or "")
  return ids


def _click(table, row: int, *, shift: bool = False, ctrl: bool = False, meta: bool = False):
  """A synthetic Click on a row's Datum cell. The modifier booleans are
  the parser's product; .style.meta carries {"row": n} — the same
  per-cell meta injection the renderer does (the router reads exactly
  this)."""
  from textual import events
  from textual.style import Style

  return events.Click(
    widget=table,
    x=2,
    y=row,
    delta_x=0,
    delta_y=0,
    button=1,
    shift=shift,
    meta=meta,
    ctrl=ctrl,
    style=Style.from_meta({"row": row, "column": 0}),
  )


def _cell_style(table, rid: str) -> str:
  """The Datum cell's style of the row with id `rid` (get_cell takes
  the COLUMN KEY — ordered_columns yields Columns, not keys)."""
  row = table.row_ids.index(rid)
  key = table.coordinate_to_cell_key(Coordinate(row, 0)).row_key
  column = table.ordered_columns[0]
  return str(table.get_cell(key, column.key or column.label).style)


# --- the single-row toggle (`s` + ctrl/meta-click share the delta) ------------


def test_s_toggles_a_row_into_the_selection(tmp_path, monkeypatch):
  """`s` on an entry row: the id joins _selection, the row's cells carry
  reverse, and the footer counts 1."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      app.action_toggle_select()
      await pilot.pause()
      assert len(app._selection) == 1
      rid = next(iter(app._selection))
      assert "reverse" in _cell_style(app.query_one("#ledger-table"), rid)
      footer = app.query_one("#kasboek-footer", Static)
      assert "1 geselecteerd" in str(footer.content)

  asyncio.run(scenario())


def test_s_toggles_back_out_and_the_footer_stops_counting(tmp_path, monkeypatch):
  """Twice `s` on the same row: out again, zero selected, footer strip
  gone, the cell back to its plain style."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      # Settle: the initial centering (call_after_refresh) must fire
      # before any toggle (a late re-land on the row would RowSelected
      # again and open the form — swallowing the second press).
      await asyncio.sleep(0.1)
      await pilot.pause()
      app.action_toggle_select()
      await pilot.pause()
      rid = next(iter(app._selection))
      app.action_toggle_select()
      await pilot.pause()
      assert app._selection == set()
      assert "reverse" not in _cell_style(table, rid)
      footer = app.query_one("#kasboek-footer", Static)
      assert "geselecteerd" not in str(footer.content)

  asyncio.run(scenario())


def test_s_restyle_survives_a_rebuild(tmp_path, monkeypatch):
  """The selection set persists; a later rebuild re-applies reverse
  through _add_entry."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  ids = _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      table.move_cursor(row=table.row_ids.index(ids[0]))
      app.action_toggle_select()
      await pilot.pause()
      app._load_view(focus_id=ids[0])
      await pilot.pause()
      assert "reverse" in _cell_style(table, ids[0])
      assert app._selection == {ids[0]}

  asyncio.run(scenario())


# --- the modifier-click router (Table-level) ---------------------------------


def test_ctrl_click_moves_the_cursor_and_selects_both(tmp_path, monkeypatch):
  """ctrl+click with the cursor on an entry row: the clicked row joins,
  the CURSOR ROW joins implicitly (empty selection), and the cursor
  MOVES to the clicked row (the owner's ask — the anchor follows)."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  ids = _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      await asyncio.sleep(0.1)
      await pilot.pause()
      anchor_row = table.row_ids.index(ids[0])
      table.move_cursor(row=anchor_row)
      await pilot.pause()
      other_row = table.row_ids.index(ids[2])
      table.post_message(_click(table, other_row, ctrl=True))
      await pilot.pause()
      assert table.cursor_row == other_row  # the cursor followed
      assert app._selection == {ids[0], ids[2]}

  asyncio.run(scenario())


def test_first_ctrl_click_takes_the_cursor_row_implicitly(tmp_path, monkeypatch):
  """The owner's UX rule: ctrl+click on an EMPTY selection adds the
  cursor row too (cursor A, ctrl-click B = {A, B}); the next ctrl-click
  toggles only its own row (ctrl-click C = {A, C})."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  ids = _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      await asyncio.sleep(0.1)
      await pilot.pause()
      row_a = table.row_ids.index(ids[0])
      table.move_cursor(row=row_a)
      await pilot.pause()
      # First ctrl-click on an empty selection: A (cursor) + B (clicked)
      table.post_message(_click(table, table.row_ids.index(ids[2]), ctrl=True))
      await pilot.pause()
      assert app._selection == {ids[0], ids[2]}
      # Second ctrl-click: toggles only the clicked row
      table.post_message(_click(table, table.row_ids.index(ids[3]), ctrl=True))
      await pilot.pause()
      assert app._selection == {ids[0], ids[2], ids[3]}
      # Toggling C again removes just C
      table.post_message(_click(table, table.row_ids.index(ids[3]), ctrl=True))
      await pilot.pause()
      assert app._selection == {ids[0], ids[2]}

  asyncio.run(scenario())


def test_meta_click_toggles_like_ctrl(tmp_path, monkeypatch):
  """meta (Option) +click: the same toggle path as ctrl — and on an
  empty selection it implicitly takes the cursor row too (the shared
  branch)."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  ids = _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      await asyncio.sleep(0.1)
      await pilot.pause()
      cursor_row = table.row_ids.index(ids[1])
      table.move_cursor(row=cursor_row)
      await pilot.pause()
      table.post_message(_click(table, cursor_row, meta=True))
      await pilot.pause()
      # Clicked == cursor row: no implicit double-add, plain toggle
      assert app._selection == {ids[1]}

  asyncio.run(scenario())


def test_shift_click_adds_the_range_from_the_cursor_and_lands_the_anchor(tmp_path, monkeypatch):
  """shift+click two rows down: all three join (grow-only); the clicked
  row becomes the anchor; a second shift+click further down extends
  from there (no replace)."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  ids = _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      row0 = table.row_ids.index(ids[0])
      table.move_cursor(row=row0)
      await pilot.pause()
      row2 = table.row_ids.index(ids[2])
      table.post_message(_click(table, row2, shift=True))
      await pilot.pause()
      assert app._selection == {ids[0], ids[1], ids[2]}
      assert table.cursor_row == row2  # the clicked row is the new anchor
      row3 = table.row_ids.index(ids[3])
      table.post_message(_click(table, row3, shift=True))
      await pilot.pause()
      assert app._selection == {ids[0], ids[1], ids[2], ids[3]}
      assert table.cursor_row == row3

  asyncio.run(scenario())


def test_shift_click_skips_separators_and_the_open_row_joins(tmp_path, monkeypatch):
  """A range crossing into OPEN: the separator counts in the skipped
  toast, the open row itself joins (its id is a member family)."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  ids = _seed(journal)
  _open_row()

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      # Settle: the initial centering (call_after_refresh) must fire
      # before any cursor-dependent action (pilot.ppause misses timers).
      await asyncio.sleep(0.1)
      await pilot.pause()
      table.move_cursor(row=table.row_ids.index(ids[0]))
      await pilot.pause()
      table.post_message(_click(table, table.row_ids.index("e0001"), shift=True))
      await pilot.pause()
      assert "e0001" in app._selection
      assert ids[0] in app._selection  # the band's other end joined too
      notifications = [n.message for n in list(app._notifications)]
      assert any("overgeslagen" in str(m) for m in notifications)

  asyncio.run(scenario())


def test_modifier_click_on_a_group_rollup_row_refuses(tmp_path, monkeypatch):
  """A g#### rollup row in the plain ledger: the refusal toast, no
  selection, and NO dialog opened (the swallow keeps the RowSelected
  drill-in path off)."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  ids = _seed(journal)
  groups = load_groups()
  groups.append(Group(id="g0001", label="Testrol", members=[ids[0], ids[1]]))
  save_groups(groups)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      rollup_row = table.row_ids.index("g0001")
      before = len(list(app._notifications))
      table.post_message(_click(table, rollup_row, ctrl=True))
      await pilot.pause()
      assert app._selection == set()
      assert len(list(app._notifications)) > before
      assert len(app.screen_stack) == 1  # nothing opened

  asyncio.run(scenario())


def test_plain_click_moves_the_cursor_and_opens_nothing(tmp_path, monkeypatch):
  """A click WITHOUT modifiers moves the cursor to the clicked row and
  opens NOTHING (the owner's directive; space/enter/double-click open)."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  ids = _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      await asyncio.sleep(0.1)  # settle the initial centering first
      await pilot.pause()
      target_row = table.row_ids.index(ids[3])
      table.post_message(_click(table, target_row))
      await pilot.pause()
      assert table.cursor_row == target_row
      assert app._selection == set()
      assert len(app.screen_stack) == 1  # no dialog opened

  asyncio.run(scenario())


def test_double_click_opens_the_entry_form(tmp_path, monkeypatch):
  """Two clicks on the SAME row inside the window: the entry form opens
  (the single click before it opened nothing). On a GROUP rollup row the
  double-click DRILLS IN (the member view — the Enter contract), not the
  entry form."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  ids = _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      await asyncio.sleep(0.1)
      await pilot.pause()
      target_row = table.row_ids.index(ids[2])
      table.post_message(_click(table, target_row))
      await pilot.pause()
      table.post_message(_click(table, target_row))
      await pilot.pause()
      from financials.tui import EntryScreen

      assert isinstance(app.screen, EntryScreen)

  asyncio.run(scenario())


def test_double_click_on_a_group_rollup_drills_in(tmp_path, monkeypatch):
  """A group rollup in the plain ledger: double-click takes the SAME
  path as Enter — the filter becomes g:<label> and the member view
  composes (no entry form, no crash)."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  ids = _seed(journal)
  groups = load_groups()
  groups.append(Group(id="g0001", label="Testrol", members=[ids[0], ids[1]]))
  save_groups(groups)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      await asyncio.sleep(0.1)
      await pilot.pause()
      rollup_row = table.row_ids.index("g0001")
      table.post_message(_click(table, rollup_row))
      await pilot.pause()
      table.post_message(_click(table, rollup_row))
      await pilot.pause()
      assert app._filter == "g:Testrol"
      header = app.query_one("#kasboek-header", Static)
      assert "Testrol" in str(getattr(header, "content", "") or header.render())
      assert not app.screen_stack or isinstance(
        app.screen,
        type(app.screen),  # no push happened beyond the base screen
      )
      assert len(app.screen_stack) == 1

  asyncio.run(scenario())


def test_two_single_clicks_on_different_rows_stay_closed(tmp_path, monkeypatch):
  """Two clicks on DIFFERENT rows: two cursor moves, nothing opens (the
  double-click detector resets on each row change)."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  ids = _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      await asyncio.sleep(0.1)
      await pilot.pause()
      table.post_message(_click(table, table.row_ids.index(ids[1])))
      await pilot.pause()
      table.post_message(_click(table, table.row_ids.index(ids[3])))
      await pilot.pause()
      assert table.cursor_row == table.row_ids.index(ids[3])
      assert len(app.screen_stack) == 1

  asyncio.run(scenario())


# --- the group-from-selection flow -------------------------------------------


def test_g_with_two_selected_opens_the_form_and_creates_the_group(tmp_path, monkeypatch):
  """`g` with ≥2: GroupCreateScreen opens; save runs the all-or-nothing
  core; the selection CLEARS; the group store carries the members."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  ids = _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      for rid in ids[:2]:
        table.move_cursor(row=table.row_ids.index(rid))
        app.action_toggle_select()
        await pilot.pause()
      app.action_group_create()
      await pilot.pause()
      screen = app.screen
      if not isinstance(screen, GroupCreateScreen):
        pytest.fail(f"expected GroupCreateScreen, got {type(screen).__name__}")
      screen.query_one("#group-name").value = "Kaartrol"
      screen.query_one("#group-note").value = "testrol"
      screen._submit()
      await pilot.pause()
      saved = load_groups()
      assert len(saved) == 1
      assert saved[0].label == "Kaartrol"
      # Members are content hashes — never compare positionally (order
      # varies per run); the SET must match the selection.
      assert set(saved[0].members) == {ids[0], ids[1]}
      assert app._selection == set()  # cleared on save

  asyncio.run(scenario())


def test_g_refuses_without_a_selection(tmp_path, monkeypatch):
  """`g` with nothing selected: the warning toast, NO screen push."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      before = len(app.screen_stack)
      app.action_group_create()
      await pilot.pause()
      assert len(app.screen_stack) == before
      notifications = [n.message for n in list(app._notifications)]
      assert any("geen selectie" in str(m) for m in notifications)

  asyncio.run(scenario())


def test_g_refuses_with_a_single_selection(tmp_path, monkeypatch):
  """One selected row is not a group: the min-2 toast, NO screen push,
  the selection KEPT."""
  journal = _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  ids = _seed(journal)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      table = app.query_one("#ledger-table")
      table.move_cursor(row=table.row_ids.index(ids[0]))
      app.action_toggle_select()
      await pilot.pause()
      before = len(app.screen_stack)
      app.action_group_create()
      await pilot.pause()
      assert len(app.screen_stack) == before
      assert app._selection == {ids[0]}  # kept
      notifications = [n.message for n in list(app._notifications)]
      assert any("minstens 2" in str(m) for m in notifications)

  asyncio.run(scenario())


def test_group_screen_renders_the_member_count(tmp_path, monkeypatch):
  """The form's selection Static shows how many rows the group gets
  (driven through a host app — Screen has no run_test)."""
  _categories(monkeypatch, tmp_path)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      app.push_screen(GroupCreateScreen(["e0001", "e0002"]))
      await pilot.pause()
      screen = app.screen
      assert isinstance(screen, GroupCreateScreen)
      text = str(screen.query_one("#group-selection", Static).content)
      assert "2 geselecteerde rijen" in text

  asyncio.run(scenario())


def test_group_screen_empty_name_refuses_inline(tmp_path, monkeypatch):
  """No name → the inline error, the store untouched, the dialog stays
  open (the next chance to correct)."""
  _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)

  async def scenario() -> None:
    app = LedgerTUI(today=TEST_TODAY)
    async with app.run_test() as pilot:
      app.push_screen(GroupCreateScreen(["e0001", "e0002"]))
      await pilot.pause()
      screen = app.screen
      assert isinstance(screen, GroupCreateScreen)
      screen._submit()
      text = str(screen.query_one("#group-error", Static).content)
      assert "naam nodig" in text
      assert load_groups() == []

  asyncio.run(scenario())


# --- the groups core ----------------------------------------------------------


def test_create_group_with_members_all_or_nothing(tmp_path, monkeypatch):
  """One unknown id → (2, reason) and the store untouched; all-known →
  (0, g####) with the members in order (the e-id resolvable via the
  patched expected store)."""
  _isolated(monkeypatch, tmp_path)
  _categories(monkeypatch, tmp_path)
  ids = _seed(Journal(tmp_path / "journal.jsonl"))
  _open_row()

  rc, reason = create_group_with_members([ids[0], "niet-bestaand"], "Rol")
  assert rc == 2
  assert "niet-bestaand" in reason
  assert load_groups() == []

  rc, group_id = create_group_with_members([ids[0], ids[1], "e0001"], "Rol")
  assert rc == 0
  assert group_id == "g0001"
  saved = load_groups()
  assert saved[0].members == [ids[0], ids[1], "e0001"]
