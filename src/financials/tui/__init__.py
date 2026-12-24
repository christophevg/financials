"""The TUI: a scrollable ledger view — Textual App + DataTable,
consuming build_view (the same composition as `list`; one composition,
two renderers) — the entry form (tui/entry.py), the add dialog
(`a`, tui/add.py) and the rule form (`r`, tui/rules.py).

Keys: up/down (j/k) move the row cursor one row; pageup/pagedown by
page; home/end jump to the first/last row; q or escape quits; `a`
opens the add dialog; space/enter opens the ENTRY FORM (the editable
replacement of the readonly detail dialog), `c` zero-prompt confirms,
`C` opens the same form in confirm mode; `r` opens the rule-add form
(Phase C); `/` starts the live filter (Phase C).
The DataTable clamps at the first/last row by itself (no offset math
here) and auto-scrolls the viewport when the cursor reaches a screen
edge. The table holds the FULL committed history above the actuals
window; the initial view is centered on TODAY: the entry whose date is
closest to the current date is selected and sits mid-viewport — what
came before in the upper half, what's coming next in the lower half
(clamped at the table edges; ties prefer the row dated today or later).
Every re-landing (post-save, confirm, nudge, add) centers the same way.

Row design: every entry row is ONE line tall — the Datum column
holds the date; the merged second column holds "description /
category" (the entry id is the row key — the address the entry form
and other actions dispatch on — but is NOT shown; dialogs carry it);
the amount and the two balances are their own columns. Section
separators stay one line (label in the merged column). The merged
column FILLS: the other columns stay content-sized and it takes every
remaining cell (fit_columns — DataTable has no flex columns), so the
numbers end flush at the right edge.

The entry form (space/enter on a row): the ONE form for
actual/expected/rule-instance rows (group rollups refuse). It opens
with nothing focused — space closes the preview, the first Tab starts
the field walk; a save that changed something dispatches the family
through the CLI cores (cmd_update / _move_to_expected /
_commit_expected / commit_instance) and lands the cursor; Esc or an
unchanged submit touches nothing. `C` opens the same form in
confirm-mode on a pending row.

`a` opens the AddScreen form (native widgets; the validation and save
rules are imported from the CLI modules). On save the table rebuilds
from a fresh build_view and the cursor lands on the newly added row; a
toast confirms the new id.

Phase C: `r` opens the RuleScreen (tui/rules.py — add-only rule form,
the CLI's recurrence cores validate and persist; on save the PROJECTIE
section re-expands with the new rule's instances). `/` opens the
filter bar (`_FilterInput`): live filtering through build_view's
`filter` semantics — a VIEW aid (balances and positions never move,
its own contract). The expensive engine work (journal boot, fold
verify, projection walk) runs ONCE per mutation via _load_view; per
keystroke _refilter re-applies ONLY the needle to the held
composition and refills the table (debounced, 0.12 s — typing bursts
coalesce). The filtered view re-lands the cursor on its row when the
row survives the filter; Enter keeps (the bar stays visible), Esc
clears (full rebuild).

Mouse multi-select (shift/ctrl/meta+click, `s`): entry rows join or
toggle a SELECTION (styling-only — no rebuild, no engine work); a plain
click moves the cursor only and a DOUBLE-click opens the entry form; `g`
turns the selection into a group (GroupCreateScreen →
create_group_from_selection, the all-or-nothing groups core). See
LedgerTable._selectable/_range_ids_from_cursor/_on_click and the app's
SelectionDelta handler.
"""

from __future__ import annotations

import time
from datetime import date, timedelta

from rich.markup import escape
from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Grid
from textual.coordinate import Coordinate
from textual.geometry import Size
from textual.message import Message
from textual.screen import ModalScreen
from textual.timer import Timer
from textual.widgets import DataTable, Input, Static

from financials.config import approved_categories
from financials.ledger_view import ViewRows, _fmt, build_view, parse_group_filter
from financials.model import Transaction
from financials.recurrences import load_recurrences
from financials.tui.actions import (
  ActionError,
  confirm_row,
  create_group_from_selection,
  delete_row,
  nudge_row,
)
from financials.tui.add import AddScreen, CategoryAutocomplete
from financials.tui.entry import EntryScreen
from financials.tui.rules import RuleScreen

_DASH = "—"
_PROJECTION_DAYS = 365  # the TUI's projection: a rolling 12 months from
# today — it crosses the year's end (a Dec-31 cut left the table ending
# at the year's last instance). The walk's max() keeps the footer's own
# year-end checkpoint intact (_projection_walk enforces it).


# The filter's live rebuild: the engine work (journal boot, fold-verify,
# projection walk) runs ONCE — per keystroke only the needle re-applies
# to the fresh composition and the table refills. This debounce just
# coalesces typing bursts so mid-word refill costs stay off the
# interactive path.
_FILTER_DEBOUNCE_SECONDS = 0.12
_DOUBLE_CLICK_SECONDS = 0.4  # the entry-form opener: same row, this window

# Entry provenance for the detail dialog's status line: where the row
# came from in the view's composition.
KIND_COMMITTED = "journaal-geboekt"
KIND_OPEN = "openstaand (geland, niet bevestigd)"
KIND_PROJECTED = "projectie (verwacht door regel)"


def _balance_text(value: float | None, extra_style: str = "") -> Text:
  """A balance cell: None → em-dash; negatives red (the list view's rule)."""
  if value is None:
    return Text(_DASH, style=extra_style or "", justify="right")
  style = extra_style
  if value < 0:
    style = f"{style} red".strip()
  return Text(_fmt(value), style=style, justify="right")


def _amount_text(value: float | None, extra_style: str = "") -> Text:
  """A Verandering cell: the ledger's signed number format."""
  if value is None:
    return Text(_DASH, style=extra_style or "", justify="right")
  return Text(f"{value:+,.2f}", style=extra_style or "", justify="right")


def _row_of(item: Transaction | tuple) -> tuple:
  """Actuals arrive as plain Transactions, open/future as
  (Transaction, checking, savings) walk tuples — normalize to the tuple."""
  if isinstance(item, tuple):
    return item
  return (item, item.balance_checking, item.balance_savings)


def _styled_cell(cell: Text, base: str, selected: bool) -> Text:
  """A cell re-rendered for its selection state: `base` is the row's
  kind style ("", or "dim" in PROJECTIE — EXPLICIT, never recovered
  from the cell whose own style already carries the previous state's
  "reverse"); the style REPLACES, never accumulates. The cell is not
  mutated — a new Text with the same content and spans."""
  styled = cell.copy()
  styled.style = f"{base} reverse".strip() if selected else base
  return styled


class LedgerTable(DataTable):
  """DataTable with the ledger's key map: a row cursor, j/k aliases and
  Home/End jumping the cursor to the first/last row — plus the fill
  layout (fit_columns): the entry column takes every remaining cell so
  the numeric columns end flush at the right edge."""

  BINDINGS = [
    Binding("j", "cursor_down", "Down", show=False),
    Binding("k", "cursor_up", "Up", show=False),
    Binding("home", "cursor_top", "First", show=False),
    Binding("end", "cursor_bottom", "Last", show=False),
  ]

  def __init__(self, **kwargs) -> None:
    super().__init__(cursor_type="row", zebra_stripes=True, **kwargs)
    self.row_ids: list[str | None] = []
    self._last_click_row: int | None = None  # the double-click detector
    self._last_click_at: float = 0.0

  def _selectable(self, entry_id: str | None) -> bool:
    """The rows that CAN join a selection: entry rows only — section
    separators (None) and group rollups (g####, display rows) refuse."""
    if not entry_id:
      return False
    return not self._app_is_group_row(entry_id)

  def _app_is_group_row(self, entry_id: str) -> bool:
    """The group-row test WITHOUT an App-instance import cycle: same
    shape as LedgerTUI._is_group_row (g#### ids)."""
    return entry_id.startswith("g") and entry_id[1:].isdigit()

  def _range_ids_from_cursor(self, clicked: int) -> tuple[list[str], int]:
    """shift+click's range: the CURSOR row → the clicked row inclusive
    (order-normalized; the click lands after the range is computed).
    Returns (entry ids, skipped count) — separators (None) and group
    rollups inside the band are skipped (the app toasts the count)."""
    current = self.cursor_row
    band = range(min(current, clicked), max(current, clicked) + 1)
    ids: list[str] = []
    skipped = 0
    for row in band:
      if row < 0 or row >= len(self.row_ids):
        continue
      rid = self.row_ids[row]
      if self._selectable(rid) and rid is not None:
        ids.append(rid)
      else:
        skipped += 1
    return ids, skipped

  def action_cursor_top(self) -> None:
    if self.row_count:
      self.move_cursor(row=0)

  def action_cursor_bottom(self) -> None:
    if self.row_count:
      self.move_cursor(row=self.row_count - 1)

  def selected_id(self) -> str | None:
    """The selected row's entry id (None on section separators) — the
    dialogs address rows through this."""
    if not self.row_count:
      return None
    row = self.cursor_row
    if 0 <= row < len(self.row_ids):
      return self.row_ids[row]
    return None

  def fit_columns(self) -> None:
    """Layout: every column except the merged Transactie column keeps
    its content width (Datum included — it must count against the
    budget, else the total overflows the viewport and the last column
    is pushed out of sight); the merged column takes every remaining
    cell so the numeric columns end flush at the right edge. DataTable
    has no flex columns — mechanism: pin the fixed columns' widths,
    size the merged column against the table's scrollable width (never
    below its content width), and refit virtual_size."""
    if not self.columns:
      return
    columns = self.ordered_columns
    entry_col = columns[1]
    used = 0
    for col in columns:
      if col is entry_col:
        continue
      col.auto_width = False
      col.width = col.content_width
      used += col.get_render_width(self)
    entry_col.auto_width = False
    # avail already includes the entry column's 2×cell_padding share
    # (every get_render_width carries it) — subtract it so the total
    # render width equals the viewport exactly and no horizontal
    # scrollbar appears.
    entry_col.width = max(
      self.scrollable_content_region.width - used - 2 * self.cell_padding,
      entry_col.content_width,
    )
    self.virtual_size = Size(entry_col.get_render_width(self) + used, self.virtual_size.height)
    self.scroll_x = 0.0

  def _set_row_style(self, entry_id: str, base: str, selected: bool) -> None:
    """Restyle EVERY cell of one row for its selection state (`base` =
    the row's kind style, passed by the app — see _styled_cell). No-op
    when the row isn't in the table (a filtered-out id keeps living in
    the selection set)."""
    try:
      row = self.row_ids.index(entry_id)
    except ValueError:
      return
    row_key = self.coordinate_to_cell_key(Coordinate(row, 0)).row_key
    for column in self.ordered_columns:
      cell_key = column.key
      cell = self.get_cell(row_key, cell_key)
      if isinstance(cell, Text):
        self.update_cell(row_key, cell_key, _styled_cell(cell, base, selected))

  def _on_resize(self, event: events.Resize) -> None:
    super()._on_resize(event)
    self.fit_columns()

  def _on_show(self, event: events.Show) -> None:
    super()._on_show(event)
    self.fit_columns()

  async def _on_click(self, event: events.Click) -> None:
    """The click router (runs BEFORE DataTable's default click behavior
    — the private-handler-first dispatch):

    - shift+click: the RANGE cursor-row → clicked-row joins (grow-only;
      the cursor moves to the clicked row — the next shift+click
      stretches further); ctrl/meta+click: one entry row toggles in/out
      (the first click on an empty selection also takes the cursor row
      implicitly);
    - plain click: MOVE THE CURSOR ONLY (the owner's directive — no
      action opens); DOUBLE-click (same row within the window) opens the
      entry form.

    Modifier clicks swallow the event: DataTable's default would move
    the cursor to the clicked row BEFORE the selection is computed
    (shift reads the UNmoved cursor) and would open the entry form on
    the second click (RowSelected). Rows that cannot join (separators,
    rollups) refuse with a toast — the range skips its non-entries and
    counts them. `event.style.meta` carries {"row": index} for the
    clicked row (injected per rendered cell — the renderer's meta, not
    the cursor)."""
    modifier_click = event.shift or event.ctrl or event.meta
    if not modifier_click:
      # Plain click: cursor to the clicked row (the swallow keeps
      # DataTable's own open/RowSelected path off); a second click on
      # the SAME row inside the window opens the entry form.
      meta = event.style.meta
      row = meta.get("row", -1)
      if not isinstance(row, int) or not (0 <= row < len(self.row_ids)):
        return
      now = time.monotonic()
      double = (
        self._last_click_row == row
        and (now - self._last_click_at) <= _DOUBLE_CLICK_SECONDS
      )
      self._last_click_row = row
      self._last_click_at = now
      self.move_cursor(row=row)
      event.stop()
      event.prevent_default()
      if not double:
        return
      self._last_click_row = None  # consumed — a third click starts fresh
      app = self.app
      rid = self.row_ids[row]
      if not isinstance(app, LedgerTUI) or rid is None:
        return
      entry = app._entries.get(rid)
      if entry is None:
        return
      # The ONE open dispatch: _entry_screen (mode="edit") opens the
      # entry form for entry rows and DRILLS INTO a group rollup (the
      # Enter contract — the label's member view).
      screen = app._entry_screen((rid, entry), mode="edit")
      if screen is not None:
        app.push_screen(screen, callback=app._on_entry_done)
      return
    meta = event.style.meta
    row = meta.get("row", -1)
    if not isinstance(row, int) or not (0 <= row < len(self.row_ids)):
      return
    rid = self.row_ids[row]
    app = self.app
    if not isinstance(app, LedgerTUI):
      return
    if not self._selectable(rid) and not event.shift:
      # A SINGLE-row modifier click on a non-entry refuses with a toast;
      # a shift RANGE proceeds and skips its non-entries (the app toasts
      # the count).
      app.notify(
        "deze rij kan niet selected worden (sectie- of groeprij)",
        title="Selectie",
        timeout=3,
        severity="warning",
      )
      event.stop()
      event.prevent_default()
      return
    await self._dispatch_selection(row, event.shift)
    event.stop()
    event.prevent_default()

  async def _dispatch_selection(self, row: int, shift: bool) -> None:
    """Build the SelectionDelta for a modifier click. Both branches
    swallow the event; the app handler owns the set + the restyling.
    Toggle nuance (the owner's UX rule): the FIRST ctrl/meta click on an
    EMPTY selection implicitly takes the CURSOR row too (cursor on A,
    ctrl-click B = {A, B}); later clicks toggle the clicked row only —
    so a click on the cursor row itself never bounces in/out."""
    if shift:
      ids, skipped = self._range_ids_from_cursor(row)
      self.move_cursor(row=row, scroll=False)
      self.post_message(SelectionDelta(self, ids, [], skipped))
      return
    rid = self.row_ids[row]
    assert rid is not None  # the router's _selectable guard passed
    app = self.app
    add = rid not in app._selection if isinstance(app, LedgerTUI) else True
    prepend: list[str] = []
    if (
      add
      and isinstance(app, LedgerTUI)
      and not app._selection
      and row != self.cursor_row
    ):
      cursor_rid = (
        self.row_ids[self.cursor_row] if 0 <= self.cursor_row < len(self.row_ids) else None
      )
      if self._selectable(cursor_rid) and cursor_rid is not None and cursor_rid != rid:
        prepend = [cursor_rid]
    # The cursor follows the click (the owner's ask; the implicit rule
    # above already read the PRE-move cursor row — order is the
    # contract).
    self.move_cursor(row=row)
    self.post_message(
      SelectionDelta(self, prepend + [rid] if add else [], [] if add else [rid], 0)
    )


class DeleteModal(ModalScreen[tuple[str | None, str | None]]):
  """The delete confirmation: the row's full line + the CLI's explicit
  'ja' gate (bare Enter is never yes; the input stays empty by default).
  Dismisses ("delete", entry_id) on ja, (None, None) otherwise."""

  BINDINGS = [
    Binding("escape", "dismiss_screen", "Annuleren", show=False),
  ]

  DEFAULT_CSS = """
  DeleteModal {
    align: center middle;
  }
  #delete-dialog {
    width: 64;
    height: auto;
    border: round $error;
    background: white;
    padding: 1 2;
  }
  #delete-title {
    text-style: bold;
    color: $error;
    margin-bottom: 1;
  }
  #delete-row {
    margin-bottom: 1;
  }
  """

  def __init__(self, entry_id: str, row_line: str) -> None:
    super().__init__()
    self._entry_id = entry_id
    self._row_line = row_line

  def compose(self) -> ComposeResult:
    with Container(id="delete-dialog"):
      yield Static("Verwijderen", id="delete-title")
      yield Static(escape(self._row_line), id="delete-row")
      yield Input(placeholder="typ 'ja' om te bevestigen (Enter)", id="delete-confirm")
      yield Static("esc: annuleren", id="delete-hint")

  def on_mount(self) -> None:
    self.query_one("#delete-confirm", Input).focus()

  def on_input_submitted(self, event: Input.Submitted) -> None:
    answer = event.value.strip().lower()
    if answer in {"ja", "j", "yes", "y"}:
      self.dismiss(("delete", self._entry_id))
    else:
      self.dismiss((None, None))

  def action_dismiss_screen(self) -> None:
    self.dismiss((None, None))


class _FilterInput(Input):
  """The `/` filter bar: Esc clears the filter and returns to the table
  (a plain Input blurs on escape — the app's `q`/escape=quit binding
  would fire instead); Enter keeps the filter."""

  BINDINGS = [
    Binding("escape", "clear_filter", "Wis filter", show=False),
    Binding("enter", "accept_filter", "Filteren", show=False),
  ]

  def action_clear_filter(self) -> None:
    app = self.app
    if isinstance(app, LedgerTUI):
      app._clear_filter()

  def action_accept_filter(self) -> None:
    app = self.app
    if isinstance(app, LedgerTUI):
      app._accept_filter()


class SelectionDelta(Message):
  """A click's selection request flowing table → app (bubble from the
  Widget subclass — `post_message` on a widget bubbles upward by
  default): ctrl/meta/s toggled an entry row (the empty-selection first
  click preprends the implicit cursor-row add), shift added the
  cursor→clicked range (skips: non-entry rows, toast by the app).
  Carries the two lists so ONE app handler handles all selection
  flows."""

  def __init__(
    self, table: LedgerTable, add_ids: list[str], remove_ids: list[str], skipped: int
  ) -> None:
    super().__init__()
    self.table = table
    self.add_ids = add_ids
    self.remove_ids = remove_ids
    self.skipped = skipped


class LedgerTUI(App[None]):
  """The scrollable ledger (step 1): pinned header, scrollable rows
  filling the terminal height, pinned footer. The table holds the full
  committed history, then OPEN, then the projection through a rolling
  12 months (the footer keeps its own year-end checkpoint); the initial
  view is centered on the entry
  closest to today. Enter on an entry row opens the entry form;
  `a` opens the add dialog (which saves and re-lands the cursor on the
  new row)."""

  CSS = """
  #kasboek-header {
    height: auto;
    padding: 0 1;
  }
  #ledger-table {
    height: 1fr;
  }
  #filter-bar {
    height: auto;
    display: none;
  }
  #filter-bar.visible {
    display: block;
  }
  #kasboek-footer {
    height: auto;
    dock: bottom;
    padding: 0 1;
  }
  """

  BINDINGS = [
    Binding("a", "add", "Toevoegen"),
    Binding("r", "new_rule", "Nieuwe regel"),
    Binding("slash", "start_filter", "Filteren"),
    Binding("space", "open_entry", "Openen", show=False),
    Binding("enter", "open_entry", "Openen", show=False),
    Binding("c", "confirm", "Bevestigen"),
    Binding("C", "confirm_edit", "Bevestigen+", show=False),
    Binding("backspace", "delete_entry", "Verwijderen", show=False),
    Binding("s", "toggle_select", "(De)selecteren", show=False),
    Binding("g", "group_create", "Groep maken", show=False),
    Binding("shift+up", "nudge_date(-1)", "Datum −1", show=False),
    Binding("shift+down", "nudge_date(1)", "Datum +1", show=False),
    Binding("shift+pageup", "nudge_date(-7)", "Datum −7", show=False),
    Binding("shift+pagedown", "nudge_date(7)", "Datum +7", show=False),
    Binding("q", "quit", "Afsluiten"),
    Binding("escape", "quit", "Afsluiten", show=False),
  ]

  theme = "textual-light"

  # The App's AUTO_FOCUS default "*" matches the first focusable widget
  # in compose order — the (display:none) filter bar — and an invisible
  # focused Input swallows every keypress. The LEDGER TABLE is the
  # startup focus target.
  AUTO_FOCUS = "#ledger-table"

  def __init__(self, days_back: int = 3, today: date | None = None) -> None:
    super().__init__()
    self._days_back = days_back
    self._today = today
    self._window_start: str = ""
    self._view: ViewRows | None = None
    self._entries: dict[str, tuple] = {}
    self._filter: str = ""  # "" when unfiltered (build_view's `filter`)
    self._filter_timer: Timer | None = None  # the live-rebuild debounce
    self._selection: set[str] = set()  # selected entry ids (the multi-select)

  def compose(self) -> ComposeResult:
    yield Static("", id="kasboek-header")
    yield _FilterInput(placeholder="/ filter (omschrijving, categorie, id)", id="filter-bar")
    table = LedgerTable(id="ledger-table")
    table.add_column("Datum", key="date")
    table.add_column("Transactie", key="entry")
    table.add_column("Verandering", key="change")
    table.add_column("Checking", key="checking")
    table.add_column("Spaar", key="savings")
    yield table
    yield Static("", id="kasboek-footer")

  def on_mount(self) -> None:
    self._load_view()

  def _load_view(self, focus_id: str | None = None) -> None:
    """(Re)build the composition and render it — on_mount, and after
    every save that changed the ledger (with the cursor re-landed on
    the affected row). The expensive engine work (journal boot with its
    per-row hash verify, the projection walk) runs here; the `/`
    filter deliberately does NOT come through this path per keystroke —
    see _refilter (except when the needle is a g:/group token — then
    the whole composition is rebuilt, because the group views are
    different compositions, not a needle over the current one)."""
    today = self._today or date.today()
    self._window_start = (today - timedelta(days=self._days_back)).isoformat()
    self._view = build_view(
      days=self._days_back,
      project=0,
      days_back=self._days_back,
      projection_horizon=today + timedelta(days=_PROJECTION_DAYS),
      today=today,
      filter=self._filter,
    )
    assert self._view is not None
    self._fill_table(self._view, focus_id=focus_id)

  def _refilter(self, focus_id: str | None = None) -> None:
    """The `/` filter's fast path: re-apply ONLY the needle to the
    freshly composed view and refill the table. build_view applies the
    needle last (matches()/needling runs on composed rows, after the
    engine walk) — so holding this view's engine data and re-running
    just its filter stage reproduces exactly what a full build_view
    would compose NOW, at a fraction of the cost (no journal boot, no
    fold-verify, no projection). Data freshness: the composition still
    reflects the last mutation — the app re-runs the full _load_view
    after every save anyway; a stale-millisecond filter view between
    keystrokes is invisible. Balances/positions never move here —
    build_view's own view-aid contract, carried over. focus_id passes
    a cursor re-landing (the keystroke path: the row under the cursor
    when the filter changed).

    Group views (`g:`): EVERY g: keystroke takes the full recompose
    path (build_view re-resolves the group store — a tiny JSON) — the
    fast path is only for plain needles."""
    needle = self._filter.strip().lower()
    if self._view is None or parse_group_filter(needle) is not None:
      self._load_view(focus_id=focus_id)
      return
    base = self._view

    def matches(t: Transaction) -> bool:
      if not needle:
        return True
      return (
        needle in t.description.lower()
        or needle in (t.category or "").lower()
        or needle in (t.id or "").lower()
      )

    open_rows = [(t, c, s) for t, c, s in base.open if matches(t)]
    future = [(t, c, s) for t, c, s in base.future if matches(t)]
    history = [row for row in base.history if matches(row)]
    actuals = [row for row in base.actuals if matches(row)]
    members = [row for row in base.group_members if matches(row)]
    filtered = ViewRows(
      history=history,
      actuals=actuals,
      rollups=[],  # rollups are pre-seated inside history/actuals by build_view
      open=open_rows,
      future=future,
      footer=base.footer,
      needle=base.needle,  # the g: needle travels verbatim (token carries routing)
      today=base.today,
      days=base.days,
      project=base.project,
      rollup_note=base.rollup_note,
      group_members=members,
    )
    self._fill_table(filtered, focus_id=focus_id)

  def _refilter_soon(self, focus_id: str | None = None) -> None:
    """The debounce: coalesce a typing burst into one _refilter (the
    timer's callback carries the cursor re-landing through)."""
    if self._filter_timer is not None:
      self._filter_timer.stop()
    self._filter_timer = self.set_timer(_FILTER_DEBOUNCE_SECONDS, lambda: self._refilter(focus_id))

  def _fill_table(self, view: ViewRows, focus_id: str | None = None) -> None:
    """Render the composed view into the table and the pinned strips.
    One continuous list: full committed history (ascending, the TUI's
    extra knob — `list` never renders it), then the actuals window,
    OPEN, PROJECTIE. focus_id lands the cursor on that row after the
    refresh (the post-save behavior); without it the initial anchor
    positioning applies."""
    table = self.query_one("#ledger-table", LedgerTable)
    table.clear()  # a post-save rebuild must not duplicate rows
    table.row_ids = []  # clear() doesn't touch the parallel id list
    self._entries = {}

    # History-band rollups come pre-merged into view.history by
    # build_view (in-window rollups are seated in view.actuals).
    history_rows: list[tuple] = [(t, t.balance_checking, t.balance_savings) for t in view.history]
    history_rows.sort(key=lambda row: (row[0].date, row[0].id))
    for row in history_rows:
      self._add_entry(table, row, style="", kind=KIND_COMMITTED)

    for t in view.actuals:
      self._add_entry(
        table,
        (t, t.balance_checking, t.balance_savings),
        style="",
        kind=KIND_COMMITTED,
      )
    # Rollup rows are already seated inside view.actuals (in-window) or
    # view.history (pre-window, placed by build_view) — the TUI places
    # nothing itself anymore.
    if view.group_members:
      # Group-member view: committed members render first (the ledger's
      # rows, real balances), then OPEN and PROJECTIE carry the
      # uncommitted ones — the bands ARE the family dispatch.
      self._add_section(table, "GEBOEKT", "sep-members")
      for t in view.group_members:
        self._add_entry(
          table,
          (t, t.balance_checking, t.balance_savings),
          style="",
          kind=KIND_COMMITTED,
        )
    if view.open:
      self._add_section(table, "OPEN", "sep-open")
      for row in view.open:
        self._add_entry(table, row, style="", kind=KIND_OPEN)
    if view.future:
      self._add_section(table, "PROJECTIE", "sep-projection")
      for row in view.future:
        self._add_entry(table, row, style="dim", kind=KIND_PROJECTED)

    count = len(table.row_ids)
    if view.rollup_note:
      # Group-member view: the header strip IS the rollup (label, count,
      # total) — the members are the rows above; a miss carries its
      # reason in view.footer (rendered below).
      header = f"[bold]{escape(view.rollup_note)}[/bold]"
    elif count:
      header = f"[bold]Kasboek[/bold] [dim]— journaal-geboekt · {count} rijen[/dim]"
    else:
      header = "[bold]Kasboek[/bold] [dim]— geen rijen in deze vensters.[/dim]"
    self.query_one("#kasboek-header", Static).update(header)

    hint = (
      "↑/↓ of j/k: regel · PgUp/PgDn: pagina · Home/End: begin/eind · "
      "space/enter: openen · dubbelklik: openen · eenklik: cursor · "
      "shift+↑/↓: datum ±1 · a: nieuw · r: nieuwe regel · "
      "c: bevestig · C: bevestig+ · /: filter · bakspatie: verwijder · "
      "s: (de)selecteer · ⌃/⌥-klik · shift-klik: bereik · g: groep · q: afsluiten"
    )
    lines = [f"[dim]{escape(line)}[/dim]" for line in view.footer]
    lines.append(f"[dim]{hint}[/dim]")
    existing = [line for line in lines if "geselecteerd —" not in line]
    if self._selection:
      existing.append(
        f"[dim]{len(self._selection)} geselecteerd — g: groep maken · "
        "s/Ctrl-klik deselecteert[/dim]"
      )
    self.query_one("#kasboek-footer", Static).update("\n".join(existing))

    # Column fit needs the final layout: refit once after refresh, then
    # position (a terminal resize refits via _on_resize).
    table.call_after_refresh(table.fit_columns)
    if focus_id and focus_id in table.row_ids:
      # Post-save landing: the cursor onto the (re)landed row, centered
      # (the same positioning as the initial view — the rebuild wiped
      # the scroll anyway).
      table.call_after_refresh(self._position_at, table, table.row_ids.index(focus_id))
    elif view.rollup_note:
      # The group BROWSER (rollup_note is set ONLY behind `g:`: the
      # member view, the selection list, the miss). The table is group
      # rows or members — land on the FIRST group row (the selection
      # list's drill-in targets), else the top (the member view's rows
      # start right under the rollup strip). A group rollup row in the
      # PLAIN ledger must NOT trigger this: it is one dated row among
      # the others, and the today-anchor below decides.
      first = next(
        (i for i, rid in enumerate(table.row_ids) if rid and self._is_group_row(rid)),
        0,
      )
      table.call_after_refresh(self._position_at, table, first)
    else:
      # Initial position: the entry closest to today, centered —
      # what came before in the upper half, what's coming next in the
      # lower half (clamped at the table edges).
      anchor = self._today_anchor_row(table)
      table.call_after_refresh(self._position_at, table, anchor)
    # Focus returns to the table — UNLESS the filter bar is open or a
    # modal screen owns the focus (a rebuild firing under an open
    # dialog must not steal back its input's focus mid-typing).
    if (
      not isinstance(self.screen, ModalScreen)
      and not self.query_one("#filter-bar", _FilterInput).has_focus
    ):
      table.focus()

  def _today_anchor_row(self, table: LedgerTable) -> int:
    """The initial-position anchor: the row whose date is closest to
    today (separators skip — display rows without a position of their
    own); ties prefer the row dated today or later (today → tomorrow
    over yesterday → today). Group rollups ARE dated rows in the plain
    ledger (the collapsed members' rollup date) and participate; the
    rollup id is `g…` (the g-browser does not use this path — it lands
    through rollup_note). 0 when no dated row exists at all."""
    if not table.row_count:
      return 0
    today = self._today or date.today()
    best = 0
    best_key: tuple[int, int] | None = None
    for index, rid in enumerate(table.row_ids):
      if not rid or rid.startswith("sep"):
        continue  # separators: no date of their own
      entry = self._entries.get(rid)
      if entry is None:
        continue
      row_date = entry[0].date
      # The view's dates are ISO strings (build_view compares them to a
      # string cutoff); a raw date object tolerates the other families.
      anchor_date = date.fromisoformat(row_date) if isinstance(row_date, str) else row_date
      delta = abs((anchor_date - today).days)
      # The tie-break: equal distance → the row dated today or later
      # wins (0 < 1, future-side sorts first).
      key = (delta, 0 if anchor_date >= today else 1)
      if best_key is None or key < best_key:
        best_key = key
        best = index
    return best

  def _position_at(self, table: LedgerTable, anchor: int) -> None:
    """Scroll so `anchor` sits vertically CENTERED in the viewport —
    what came before in the upper half, what follows in the lower half
    (clamped at the table edges) — and move the row cursor onto the
    anchor."""
    if not table.row_count:
      return
    anchor = max(0, min(anchor, table.row_count - 1))
    # Every row is ONE line: the scroll offset is simply the anchor
    # index minus the half-viewport kept above it.
    viewport = max(0, table.scrollable_content_region.height)
    top = max(0, anchor - (viewport - 1) // 2)
    table.scroll_to(x=0, y=top, animate=False)
    table.move_cursor(row=anchor, scroll=False)

  def action_add(self) -> None:
    """`a`: open the add dialog — never stacked on an open dialog
    (DetailScreen/AddScreen are ModalScreens; the ledger lives on the
    default screen)."""
    if isinstance(self.screen, ModalScreen):
      return
    self.push_screen(
      AddScreen(today=self._today or date.today()),
      callback=self._on_add_done,
    )

  def _on_add_done(self, new_id: str | None) -> None:
    """The add dialog closed: a toast confirms the save and the table
    rebuilds with the cursor on the new row. None (cancelled) leaves
    everything exactly as it was."""
    if not new_id:
      return
    self.notify(f"Opgeslagen als {new_id}", title="Toegevoegd", timeout=4)
    self._load_view(focus_id=new_id)

  def action_new_rule(self) -> None:
    """`r`: the rule form (add-only; rule editing stays CLI). Never
    stacked on an open dialog."""
    if isinstance(self.screen, ModalScreen):
      return
    self.push_screen(
      RuleScreen(today=self._today or date.today()),
      callback=self._on_rule_done,
    )

  def _on_rule_done(self, description: str | None) -> None:
    """The rule form closed: a save (a description) → toast (and the
    day-29..31 hint rides along — add_recurrence prints it on its own
    invisible console) + the table rebuilds so the PROJECTIE section
    re-expands with the new rule's instances. None (cancelled or
    rejected) leaves everything as it was."""
    if not description:
      return
    rules = load_recurrences()
    saved = next((r for r in rules if r.description == description), None)
    hint = ""
    if (
      saved is not None
      and saved.day is not None
      and saved.day > 28
      and saved.frequency
      in (
        "monthly",
        "yearly",
      )
    ):
      hint = f" · let op: dag {saved.day} bestaat niet in elke maand"
    self.notify(f"Regel opgeslagen: {description}{hint}", title="Nieuwe regel", timeout=6)
    self._load_view()

  # --- the `/` filter (Phase C) ------------------------------------------------

  def action_start_filter(self) -> None:
    """`/`: open the filter input (pre-filled with the active filter);
    each keystroke re-applies the needle to the held composition
    (build_view's `filter` semantics — a VIEW aid, balances and
    positions never move) via the debounced _refilter fast path — the
    engine walk itself does NOT re-run per keystroke. Esc clears, Enter
    keeps."""
    if isinstance(self.screen, ModalScreen):
      return
    bar = self.query_one("#filter-bar", _FilterInput)
    bar.value = self._filter
    bar.add_class("visible")
    bar.focus()

  def on_input_changed(self, event: Input.Changed) -> None:
    """Live filtering: every keystroke re-applies the needle to the
    held composition (debounced — see _refilter/_refilter_soon), with
    the cursor re-landed on the previously selected row when it
    survives. The guard keeps dialog inputs (add/entry/delete have
    their own Changed handlers) out of the app's rebuild path.

    g: routing: EVERY g: keystroke takes the debounced full recompose
    (build_view re-resolves the labels — a tiny JSON); only plain
    needles take the fast path."""
    if not (event.input.id == "filter-bar" and event.input.value.strip() != self._filter):
      return
    self._filter = event.input.value.strip()
    selected = self.query_one("#ledger-table", LedgerTable).selected_id()
    if (
      parse_group_filter(self._filter) is not None
      or parse_group_filter(self._view.needle if self._view else "") is not None
    ):
      self._refilter_soon_load(selected)
      return
    self._refilter_soon(selected)

  def _refilter_soon_load(self, focus_id: str | None = None) -> None:
    """The debounce for a composition-changing keystroke: fire the full
    _load_view (the group views are different compositions, not a
    needle over the held one)."""
    if self._filter_timer is not None:
      self._filter_timer.stop()
    self._filter_timer = self.set_timer(_FILTER_DEBOUNCE_SECONDS, lambda: self._load_view(focus_id))

  def _accept_filter(self) -> None:
    """Enter in the filter bar: keep the filter (the bar stays visible,
    an always-on indicator), back to the table; the cursor re-lands on
    its row when the row survived. The pending debounce is subsumed:
    Enter applies immediately (it must feel instant)."""
    bar = self.query_one("#filter-bar", _FilterInput)
    self._filter = bar.value.strip()
    self.set_focus(None)
    if self._filter_timer is not None:
      self._filter_timer.stop()
      self._filter_timer = None
    selected = self.query_one("#ledger-table", LedgerTable).selected_id()
    if (
      parse_group_filter(self._filter) is not None
      or parse_group_filter(self._view.needle if self._view else "") is not None
    ):
      self._load_view(focus_id=selected)
      return
    self._refilter(selected)

  def _clear_filter(self) -> None:
    """Esc in the filter bar: clear the filter (unfiltered view) and
    back to the table. The full _load_view also discards any pending
    debounce (the composition itself is rebuilt)."""
    bar = self.query_one("#filter-bar", _FilterInput)
    bar.remove_class("visible")
    if self._filter_timer is not None:
      self._filter_timer.stop()
      self._filter_timer = None
    self.set_focus(None)
    self._filter = ""
    bar.value = ""  # guard in on_input_changed skips the second rebuild
    self._load_view()

  def _selected_entry(self) -> tuple[str, tuple] | None:
    """The row under the cursor as (id, entry-tuple), None on separators
    or an empty table."""
    entry_id = self.query_one("#ledger-table", LedgerTable).selected_id()
    if not entry_id:
      return None
    entry = self._entries.get(entry_id)
    if entry is None:
      return None
    return entry_id, entry

  def _row_line(self, entry: tuple) -> str:
    """The row as one plain line (the delete modal's confirmation text —
    the CLI's _print_row shape)."""
    t = entry[0]
    amount = f"{t.amount_eur:+,.2f}" if t.amount_eur is not None else "—"
    return f"{t.id}  {t.date}  {t.description}  [{t.category}]  {amount}"

  # --- the row actions (Phase A) + the entry form (Phase B) --------------------

  # --- the mouse multi-select (`s` / modifier clicks) + group creation ---------

  def on_selection_delta(self, event: SelectionDelta) -> None:
    """The click path's landing (the posts bubble up — the message's
    sender is the table): the set updates; the skipped count toasts. No
    rebuild: per-row _set_row_style."""
    self._apply_selection(event.table, event.add_ids, event.remove_ids, event.skipped)

  def _apply_selection(
    self, table: LedgerTable, add_ids: list[str], remove_ids: list[str], skipped: int = 0
  ) -> None:
    """The ONE selection application (set + per-row restyle + footer).
    Both paths converge here — the `s` key calls it directly (same-tick,
    no message pump in between — consecutive toggles can never race);
    the modifier clicks ride the SelectionDelta message (the event's
    table ref)."""
    for entry_id in add_ids:
      self._selection.add(entry_id)
    for entry_id in remove_ids:
      self._selection.discard(entry_id)
    for entry_id in add_ids + remove_ids:
      base = self._selected_base(entry_id)
      table._set_row_style(entry_id, base, entry_id in self._selection)
    if skipped:
      self.notify(
        f"{skipped} overgeslagen (sectie- of groeprij)",
        title="Selectie",
        timeout=3,
        severity="warning",
      )
    self._refresh_selection_footer()

  def _refresh_selection_footer(self) -> None:
    """Re-render ONLY the footer's selection strip (no rebuild): strip
    any previous 'n geselecteerd' line (the [dim] markup is part of the
    line), then append the fresh one when the selection is non-empty."""
    footer = self.query_one("#kasboek-footer", Static)
    existing = str(footer.content or "").split("\n")
    base = [line for line in existing if "geselecteerd —" not in line]
    if self._selection:
      base.append(
        f"[dim]{len(self._selection)} geselecteerd — g: groep maken · "
        "s/Ctrl-klik deselecteert[/dim]"
      )
    footer.update("\n".join(base))

  def _selected_base(self, entry_id: str) -> str:
    """The row's KIND style ('' committed/open, 'dim' projected) — the
    explicit base of every selection restyle."""
    entry = self._entries.get(entry_id)
    if entry is not None and entry[3] == KIND_PROJECTED:
      return "dim"
    return ""

  def action_toggle_select(self) -> None:
    """`s` on a row: in/out of the selection — the same application as
    the click path (direct, same-tick) under the same styling rule."""
    selected = self._selected_entry()
    if selected is None:
      return
    table = self.query_one("#ledger-table", LedgerTable)
    entry_id = selected[0]
    if self._is_group_row(entry_id):
      self.notify(
        "groep-rij is alleen-lezen (leden via hun eigen rijen)",
        title="Selectie",
        timeout=3,
        severity="warning",
      )
      return
    add = entry_id not in self._selection
    self._apply_selection(table, [entry_id] if add else [], [] if add else [entry_id])

  def action_group_create(self) -> None:
    """`g` with a selection: the group form (Naam/Categorie/Notitie);
    on save the selected ids become the members (create all-or-
    nothing). Fewer than 2 rows → toast instead."""
    if not self._selection:
      self.notify("er is geen selectie", title="Groep maken", timeout=3, severity="warning")
      return
    if len(self._selection) < 2:
      self.notify(
        "minstens 2 rijen nodig voor een groep",
        title="Groep maken",
        timeout=3,
        severity="warning",
      )
      return
    if isinstance(self.screen, ModalScreen):
      return
    self.push_screen(
      GroupCreateScreen(sorted(self._selection)),
      callback=self._on_group_done,
    )

  def _on_group_done(self, new_group_id: str | None) -> None:
    """The group form closed: a save (a g#### id) → toast, THE SELECTION
    CLEARS, the view rebuilds so the rollup lands (in-window members).
    None (cancelled / inline-refused and Esc'd) leaves everything as it
    was — selection kept."""
    if not new_group_id:
      return
    self.notify(f"Aangemaakt: {new_group_id}", title="Groep", timeout=4)
    self._selection.clear()
    self._load_view()

  def _is_group_row(self, entry_id: str) -> bool:
    """The row ids that ARE groups (g####)."""
    return entry_id.startswith("g") and entry_id[1:].isdigit()

  def _drill_into_group(self, entry_id: str) -> None:
    """Enter/space on a group rollup row: the label-contains filter for
    THIS group's label goes into the filter (the bar shows it — Esc
    unwinds), and the member view composes through the keystroke path
    (the debounce; the plain-filter cursor re-landing does not apply —
    the group view positions itself)."""
    from financials.groups import find_group, load_groups

    group = find_group(load_groups(), entry_id)
    if group is None:
      return
    bar = self.query_one("#filter-bar", _FilterInput)
    self._filter = "g:" + group.label
    bar.add_class("visible")
    bar.value = self._filter
    self.set_focus(None)
    self._load_view()

  def _entry_screen(self, entry: tuple, *, mode: str) -> EntryScreen | None:
    """The EntryScreen for the row's family — None on refusal (a group
    rollup is a display row): the refusal surfaces as a toast before any
    push. The family dispatch (edit vs confirm) is the screen's own
    business."""
    entry_id, entry_tuple = entry
    t, checking, savings, kind = entry_tuple
    if self._is_group_row(entry_id):
      if mode == "confirm":
        # `C` keeps the Phase B refusal toast (a rollup is not editable,
        # and confirm-with-edits is an EDIT flow).
        self.notify(
          "groep-rij is alleen-lezen (leden via hun eigen rijen)",
          title="Niet te openen",
          timeout=4,
          severity="warning",
        )
        return None
      # space/enter (edit-preview mode) DRILL IN.
      self._drill_into_group(entry_id)
      return None
    return EntryScreen(mode, t, checking, savings, kind, today=self._today or date.today())

  def action_open_entry(self) -> None:
    """space/enter on a row: the entry form — preview with nothing
    focused (space closes), first Tab starts the edit walk, a real
    change dispatches the family save."""
    selected = self._selected_entry()
    if selected is None:
      return
    screen = self._entry_screen(selected, mode="edit")
    if screen is None:
      return
    self.push_screen(screen, callback=self._on_entry_done)

  def action_confirm(self) -> None:
    """`c` on an open/pending row: zero-prompt confirm through the CLI
    cores; a toast confirms and the table rebuilds (cursor re-lands)."""
    selected = self._selected_entry()
    if selected is None:
      return
    entry_id, _ = selected
    try:
      landed = confirm_row(entry_id, self._today or date.today())
    except ActionError as error:
      self.notify(str(error), title="Niet bevestigd", timeout=6, severity="warning")
      return
    self.notify("Bevestigd", title=f"{entry_id}", timeout=4)
    self._load_view(focus_id=landed or entry_id)

  def action_confirm_edit(self) -> None:
    """`C` on a pending row: the same entry form in confirm-mode (the
    confirm-with-edits walk; the CLI's confirm cores deliver the
    supersede-vs-exception verdict on save)."""
    selected = self._selected_entry()
    if selected is None:
      return
    screen = self._entry_screen(selected, mode="confirm")
    if screen is None:
      return
    self.push_screen(screen, callback=self._on_entry_done)

  def _on_entry_done(self, new_id: str | None) -> None:
    """The entry form closed: a save (an id) → toast + rebuild with the
    cursor re-landed; None (cancel / no-op preview) leaves everything
    exactly as it was — no toast, no rebuild."""
    if not new_id:
      return
    self.notify("Opgeslagen", title=f"{new_id}", timeout=4)
    self._load_view(focus_id=new_id)

  def action_delete_entry(self) -> None:
    """backspace on a row: the delete modal (the explicit 'ja' gate,
    CLI parity); on confirmation the action core runs and the table
    rebuilds."""
    selected = self._selected_entry()
    if selected is None:
      return
    entry_id, entry = selected
    self.push_screen(
      DeleteModal(entry_id, self._row_line(entry)),
      callback=self._on_delete_done,
    )

  def _on_delete_done(self, result) -> None:
    """The modal answered ('delete', id) on ja; nothing happens on a
    decline (None, None) — no rebuild, cursor untouched."""
    if not result or result[0] != "delete":
      return
    entry_id = result[1]
    try:
      deleted = delete_row(entry_id)
    except ActionError as error:
      self.notify(str(error), title="Niet verwijderd", timeout=6, severity="warning")
      return
    self.notify("Verwijderd", title=f"{deleted}", timeout=4)
    self._load_view()

  def action_nudge_date(self, delta_days: int) -> None:
    """shift+↑/↓ (±1) / shift+PgUp/PgDn (±7) on an actual row: the date
    moves one UpdateMutation at a time; the toast shows the new date and
    the cursor re-lands on the same row."""
    selected = self._selected_entry()
    if selected is None:
      return
    entry_id, _ = selected
    try:
      moved = nudge_row(entry_id, delta_days, self._today or date.today())
    except ActionError as error:
      self.notify(str(error), title="Datum niet verschoven", timeout=6, severity="warning")
      return
    self.notify(f"Datum → {moved.date}", title=f"{moved.id}", timeout=3)
    self._load_view(focus_id=moved.id)

  def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
    """Enter-presses that reach DataTable's own selection path (e.g.
    from the row cursor without the app binding running) fall through
    here — same open action as the explicit binding."""
    row_key = event.row_key.value
    entry = self._entries.get(row_key) if row_key else None
    if entry is None:
      return
    screen = self._entry_screen((row_key, entry), mode="edit")
    if screen is None:
      return
    self.push_screen(screen, callback=self._on_entry_done)

  def _add_entry(
    self,
    table: LedgerTable,
    row: tuple,
    style: str,
    kind: str,
  ) -> None:
    """One entry → one ONE-line row: the Datum column plus a merged
    second column ("description / category"); the amount and the two
    balances are their own single-line columns. The row key is the
    entry id (the address the entry form dispatches on; the id is not
    SHOWN — dialogs carry it); _entries maps it to (entry, checking,
    savings, kind) for the detail dialog."""
    t, checking, savings = _row_of(row)
    base = style or ""
    base = f"{base} reverse".strip() if t.id and t.id in self._selection else base
    merged = Text(t.description, style=base)
    if t.category:
      merged.append(f" / {t.category}")
    table.add_row(
      Text(t.date, style=base),
      merged,
      _amount_text(t.amount_eur, base),
      _balance_text(checking, base),
      _balance_text(savings, base),
      key=t.id or None,
    )
    table.row_ids.append(t.id or None)
    if t.id:
      self._entries[t.id] = (t, checking, savings, kind)

  def _add_section(self, table: LedgerTable, label: str, key: str) -> None:
    """A section-label row (label in the Transactie column); not an
    entry — row_ids keeps None for it."""
    table.add_row("", Text(label, style="bold"), key=key)
    table.row_ids.append(None)


class GroupCreateScreen(ModalScreen[str | None]):
  """The group-from-selection form (`g` with rows selected): Naam /
  Categorie (the shared fuzzy autocomplete) / Notitie — on save the
  selected ids go through create_group_from_selection (the CLI's group
  cores own the rules; create_group_with_members validates
  all-or-nothing, a refusal renders inline). Dismisses the new g####
  id, None on cancel."""

  BINDINGS = [
    Binding("escape", "cancel", "Annuleren", show=False),
  ]

  _FIELD_ORDER_GROUP = ["group-name", "group-category", "group-note"]

  DEFAULT_CSS = """
  GroupCreateScreen {
    align: center middle;
  }
  #group-dialog {
    width: 64;
    height: auto;
    border: round $primary;
    background: white;
    padding: 1 2;
  }
  #group-title {
    text-style: bold;
    margin-bottom: 1;
  }
  #group-grid {
    layout: grid;
    grid-size: 2;
    grid-columns: 1fr 3fr;
    height: auto;
  }
  #group-grid Static {
    padding: 1 1 0 0;
    color: $text-muted;
  }
  #group-grid Input {
    width: 100%;
  }
  #group-category-ac {
    position: absolute;
  }
  #group-category-ac AutoCompleteList {
    max-height: 1;
  }
  #group-error {
    height: auto;
    margin-top: 1;
    color: $error;
  }
  #group-selection {
    height: auto;
    margin-top: 1;
    color: $text-muted;
  }
  #group-hint {
    height: auto;
    margin-top: 1;
    color: $text-muted;
  }
  """

  class _Field(Input):
    """Escape cancels the dialog (a plain Input blurs on escape)."""

    BINDINGS = [Binding("escape", "cancel_dialog", "Annuleren", show=False)]

    def action_cancel_dialog(self) -> None:
      screen = self.screen
      if isinstance(screen, GroupCreateScreen):
        screen.action_cancel()

  def __init__(self, member_ids: list[str]) -> None:
    super().__init__()
    self._member_ids = list(member_ids)

  def compose(self) -> ComposeResult:
    category_input: GroupCreateScreen._Field | None = None
    with Grid(id="group-dialog"):
      yield Static("Nieuwe groep", id="group-title")
      with Grid(id="group-grid"):
        yield Static("Naam", classes="label")
        yield GroupCreateScreen._Field(id="group-name")
        yield Static("Categorie (optioneel)", classes="label")
        category_input = GroupCreateScreen._Field(id="group-category")
        yield category_input
        yield Static("Notitie (optioneel)", classes="label")
        yield GroupCreateScreen._Field(id="group-note")
      yield Static("", id="group-error")
      yield Static("", id="group-selection")
      yield Static("enter: volgend/vastleggen · esc: annuleren", id="group-hint")
    # The category autocomplete floats OVER the form (screen-level
    # overlay — a grid child would shift every later field pair, the
    # add-form's documented bug).
    assert category_input is not None
    yield _GroupCategoryAutocomplete(
      category_input,
      candidates=sorted(approved_categories()),
      id="group-category-ac",
    )

  def on_mount(self) -> None:
    shown = ", ".join(self._member_ids[:8])
    if len(self._member_ids) > 8:
      shown += " …"
    self.query_one("#group-selection", Static).update(
      f"{len(self._member_ids)} geselecteerde rijen: {shown}"
    )
    self.query_one("#group-name", GroupCreateScreen._Field).focus()

  # --- field walking -----------------------------------------------------------

  def _fields(self) -> dict[str, GroupCreateScreen._Field]:
    return {
      fid: self.query_one(f"#{fid}", GroupCreateScreen._Field) for fid in self._FIELD_ORDER_GROUP
    }

  def _focus_next(self, field_id: str) -> None:
    order = self._FIELD_ORDER_GROUP
    idx = order.index(field_id)
    self._fields()[order[min(idx + 1, len(order) - 1)]].focus()

  def on_input_submitted(self, event: Input.Submitted) -> None:
    """Enter: walk forward; the last field submits. (With the category
    dropdown visible the library intercepts Enter first.)"""
    if isinstance(event.input, GroupCreateScreen._Field):
      fid = event.input.id or ""
      if fid == "group-note":
        self._submit()
      else:
        self._focus_next(fid)
    event.stop()

  def _error(self, message: str) -> None:
    self.query_one("#group-error", Static).update(escape(message))

  def _submit(self) -> None:
    """Naam is required, Categorie must be approved when typed (the
    autocomplete's own accept only gates the ENTER walk — Tab-pasts
    land here); create_group_from_selection owns the member rules and
    raises ActionError with the owner-facing reason."""
    values = self._fields()
    name = values["group-name"].value.strip()
    category = values["group-category"].value.strip()
    note = values["group-note"].value.strip()
    if not name:
      self._error("De groep heeft een naam nodig.")
      values["group-name"].focus()
      return
    if category and category not in approved_categories():
      self._error(f"categorie {category!r} is niet in de goedgekeurde lijst")
      values["group-category"].focus()
      return
    try:
      created = create_group_from_selection(self._member_ids, name, category=category, note=note)
    except ActionError as error:
      self._error(str(error))
      return
    self.dismiss(created)

  def action_cancel(self) -> None:
    self.dismiss(None)


class _GroupCategoryAutocomplete(CategoryAutocomplete):
  """The group form's category dropdown: the add-form's autocomplete
  class, with the completion advancing THIS screen's field walk (the
  add.py base advances AddScreen's — a different form)."""

  def post_completion(self) -> None:
    super().post_completion()  # the library hides the dropdown
    screen = self.screen
    if isinstance(screen, GroupCreateScreen):
      screen._focus_next("group-category")


def run_tui(days_back: int = 3) -> None:
  """Entry point for `financials tui`."""
  LedgerTUI(days_back=days_back).run()
