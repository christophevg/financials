"""The TUI's Phase C rule form: `R` from the ledger — a native Textual
form that adds a recurring rule. Rule editing stays CLI (`recurrence
edit`); this screen is ADD-ONLY.

One source of truth for the RULES: validation and persistence are the
CLI cores from recurrence_cli — `_validate`, `_parse_amount`,
`_snap_to_weekday` and the fully-flagged `add_recurrence(...)`
(the never-prompting route when every field is given). Only the
PROMPTING is native widgets, the same pattern as add.py/entry.py.

Field walk (Enter advances, screen-level space closes, Esc/'q' cancels,
enter-with-nothing-focused submits as-is — the EntryScreen contract):
Omschrijving → Categorie → Bedrag → Frequentie → Dag → Maand → Start →
End (the walk's tail submits). STATIC field set: Dag/Maand stay visible
and are simply unused by weekly/biweekly (the CLI keeps them as-is too)
— no mid-walk widget removal.

Defaults are the CLI's interactive-add defaults: Dag = today.day, Maand
= today.month, Start = today (accepting the same date shorthand as
entry.py's Datum field: `.` / +n / -n / d/m / d/m/jjjj / ISO).
Weekday-anchor folding: for weekly/biweekly a typed weekday token
(ma/di/wo/do/vr/za/zo, mon..sun) in the START field means "today, or
the resolved shorthand, snapped forward to that weekday" via the CLI's
_snap_to_weekday; an ISO date passes through literally (the CLI's
"ISO start + separate weekday" case is not covered — type the exact
date; fine at this scale).

Untouched submit is VALIDATION-rejected (empty omschrijving, bedrag 0),
not a no-op gate — a rule has nothing to preview. An invalid rule is
never saved: _validate runs before add_recurrence, errors render inline
in a Static line. On success the screen dismisses with the rule's
description; the app toasts and rebuilds (the PROJECTIE section
re-expands with the new rule's instances). The day-29..31 "Let op"
hint comes back in the toast (add_recurrence prints it on its own
console — invisible here).

The category is the add.py fuzzy autocomplete: screen-level overlay
(never a grid child), height capped 1, approved categories from config.

Clock: recurrence_cli.TODAY() — the recurrence flows resolve their own
clock; tests pin it (test_tui._isolated).
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from rich.markup import escape
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Grid
from textual.screen import ModalScreen
from textual.widgets import Input, Static
from textual_autocomplete import AutoComplete

from financials.config import approved_categories
from financials.recurrence_cli import _parse_amount, _validate
from financials.recurrences import Recurrence

_WEEKDAY_TOKENS = {
  # Dutch + English weekday tokens the Start field accepts (the CLI's
  # anchor snap aliases; 0 = Monday).
  "ma",
  "di",
  "wo",
  "do",
  "vr",
  "za",
  "zo",
  "mon",
  "tue",
  "wed",
  "thu",
  "fri",
  "sat",
  "sun",
}

_ABORT = "q"  # a bare 'q' submitted in a field cancels (CLI parity)

_LABELS = {
  "rule-description": "Omschrijving",
  "rule-category": "Categorie",
  "rule-amount": "Bedrag",
  "rule-frequency": "Frequentie",
  "rule-day": "Dag",
  "rule-month": "Maand",
  "rule-start": "Start",
  "rule-end": "End",
}

_FIELD_ORDER = [
  "rule-description",
  "rule-category",
  "rule-amount",
  "rule-frequency",
  "rule-day",
  "rule-month",
  "rule-start",
  "rule-end",
]


class _Field(Input):
  """A rule-form field: escape cancels the dialog. A plain Input blurs
  on escape — this form wants one-press cancel from anywhere (the
  subclass binding overrides Input's own escape binding)."""

  BINDINGS = [Binding("escape", "cancel_dialog", "Annuleren", show=False)]

  def action_cancel_dialog(self) -> None:
    screen = self.screen
    if isinstance(screen, RuleScreen):
      screen.action_cancel()


def parse_date_input(text: str, today: date) -> date | None:
  """The Start field's date shorthand — `.` = today, `+n`/`-n` = today
  ± n days, `d/m` = day/month of the current year, `d/m/yyyy` = full —
  next to plain ISO. Any other string is invalid (None). A copy of
  entry.py's parser (the rule screen keeps its own module surface;
  importing the entry screen's helper would couple the two dialogs)."""
  raw = text.strip()
  if raw == ".":
    return today
  match = re.fullmatch(r"([+-])(\d+)", raw)
  if match:
    days = int(match.group(2))
    return today + timedelta(days=days if match.group(1) == "+" else -days)
  match = re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{4}))?", raw)
  if match:
    year = int(match.group(3)) if match.group(3) else today.year
    try:
      return date(year, int(match.group(2)), int(match.group(1)))
    except ValueError:
      return None
  try:
    return date.fromisoformat(raw)
  except ValueError:
    return None


class CategoryAutocomplete(AutoComplete):
  """The category dropdown: the add.py pattern re-hooked for
  RuleScreen — focus alone opens the full list (questionary style),
  completing advances the walk to the next field."""

  def should_show_dropdown(self, search_string: str) -> bool:
    return self.option_list.option_count > 0

  def _handle_focus_change(self, has_focus: bool) -> None:
    if has_focus:
      self._handle_target_update()
    else:
      self.action_hide()

  def post_completion(self) -> None:
    super().post_completion()  # the library hides the dropdown
    screen = self.screen
    if isinstance(screen, RuleScreen):
      screen._accept_category()


class RuleScreen(ModalScreen[str | None]):
  """The rule-add form. dismiss(value): the saved rule's description on
  success (the app's toast text), None on cancel/rejection — the app's
  callback rebuilds the projection only on a real save."""

  AUTO_FOCUS = ""  # "" = match nothing → open with nothing focused (entry.py's trap)

  BINDINGS = [
    Binding("escape", "cancel", "Annuleren", show=False),
    Binding("space", "cancel", "Sluiten", show=False),
    Binding("q", "cancel", "Sluiten", show=False),
    # Enter with nothing focused (nothing typed yet): submit as-is.
    Binding("enter", "submit_screen", "Vastleggen", show=False),
  ]

  DEFAULT_CSS = """
  RuleScreen {
    align: center middle;
  }
  #rule-dialog {
    width: 64;
    height: auto;
    border: round $primary;
    background: white;
    padding: 1 2;
  }
  #rule-title {
    text-style: bold;
    margin-bottom: 1;
  }
  #rule-grid {
    layout: grid;
    grid-size: 2;
    grid-columns: 1fr 3fr;
    height: auto;
  }
  #rule-grid Static {
    padding: 1 1 0 0;
    color: $text-muted;
  }
  #rule-grid Input {
    width: 100%;
  }
  #rule-category-ac {
    position: absolute;
  }
  #rule-category-ac AutoCompleteList {
    max-height: 1;
  }
  #rule-error {
    height: auto;
    margin-top: 1;
    color: $error;
  }
  #rule-buttons {
    height: auto;
    margin-top: 1;
  }
  #rule-buttons Static {
    color: $text-muted;
  }
  """

  def __init__(self, today: date) -> None:
    super().__init__()
    self._today = today

  def compose(self) -> ComposeResult:
    category_field: _Field | None = None
    defaults = {
      "rule-frequency": "monthly",
      "rule-day": str(self._today.day),
      "rule-month": str(self._today.month),
      "rule-start": self._today.isoformat(),
      "rule-end": "",
    }
    with Container(id="rule-dialog"):
      yield Static("Nieuwe terugkerende regel", id="rule-title")
      with Grid(id="rule-grid"):
        for field_id in _FIELD_ORDER:
          yield Static(_LABELS[field_id], classes="label")
          field = _Field(id=field_id, value=defaults.get(field_id, ""))
          if field_id == "rule-category":
            category_field = field
          yield field
      yield Static("", id="rule-error")
      with Container(id="rule-buttons"):
        yield Static("enter: volgend/vastleggen · esc: annuleren")
    # Screen-level overlay (never a grid child — that shifts the layout,
    # the add.py lesson).
    assert category_field is not None
    yield CategoryAutocomplete(
      category_field,
      candidates=sorted(approved_categories()),
      id="rule-category-ac",
    )

  def on_mount(self) -> None:
    """Open with nothing focused (the entry.py contract: screen-level
    space closes, first Tab starts the walk)."""
    self.set_focus(None)

  # --- the field walk ----------------------------------------------------------

  @property
  def _fields(self) -> dict[str, _Field]:
    return {fid: self.query_one(f"#{fid}", _Field) for fid in _FIELD_ORDER}

  def _field_values(self) -> dict[str, str]:
    return {fid: inp.value.strip() for fid, inp in self._fields.items()}

  def _error(self, message: str) -> None:
    """Render an inline validation error (empty string clears it)."""
    self.query_one("#rule-error", Static).update(escape(message) if message else "")

  def action_cancel(self) -> None:
    self.dismiss(None)

  def action_submit_screen(self) -> None:
    """Enter with nothing focused: submit as-is."""
    self._submit()

  def _focus_next(self, field_id: str) -> None:
    idx = _FIELD_ORDER.index(field_id)
    self._fields[_FIELD_ORDER[min(idx + 1, len(_FIELD_ORDER) - 1)]].focus()

  def _accept_category(self) -> None:
    """Enter on the category field: exact approved category → walk
    advances; anything else → inline error, stay (add.py's gate)."""
    field = self._fields["rule-category"]
    typed = field.value.strip()
    if typed in approved_categories():
      self._error("")
      self._focus_next("rule-category")
      return
    self._error(f"categorie {typed!r} is niet in de goedgekeurde lijst")

  def _resolve_start(self, typed: str) -> str | None:
    """The Start field's value as the rule's ISO start: a weekday token
    (ma/di/wo/do/vr/za/zo, mon..sun) means "today, snapped forward to
    that weekday"; anything else goes through the date shorthand (`.`,
    ±n, d/m, ISO) and must parse. Returns ISO or None when refused."""
    needle = typed.strip().lower()
    if needle in ("", "q"):
      return None
    from financials.recurrence_cli import _snap_to_weekday

    snapped = _snap_to_weekday("", needle)
    if snapped is not None and needle in _WEEKDAY_TOKENS:
      return snapped
    resolved = parse_date_input(needle, self._today)
    if resolved is None:
      return None
    return resolved.isoformat()

  def on_input_submitted(self, event: Input.Submitted) -> None:
    """Enter on a field: walk forward. The Start field resolves its
    shorthand/weekday-token IN PLACE (the walked-on value is the
    resolved one). 'q' aborts (CLI parity)."""
    field = event.input
    if field.id == "rule-start":
      resolved = self._resolve_start(field.value)
      if resolved is None:
        self._error(f"ongeldige start: {field.value!r} (ma..zo · . · +n · -n · d/m · ISO)")
        field.focus()
        return
      self._error("")
      field.value = resolved
      self._focus_next("rule-start")
      return
    if field.value.strip() == _ABORT:
      self.dismiss(None)
      return
    if field.id == "rule-category":
      self._accept_category()
      return
    if field.id == "rule-end":
      self._submit()  # End: the walk's tail submits (add.py's saldo, entry.py's bedrag)
      return
    self._focus_next(field.id or "")

  # --- validation + persistence ------------------------------------------------

  def _submit(self) -> None:
    """Build the Recurrence from the typed values, validate with the
    CLI's _validate, persist with the CLI's fully-flagged
    add_recurrence (never prompts) — its rejection reason renders
    inline. Errors keep the dialog open; success dismisses with the
    rule's description."""
    values = self._field_values()
    description = values["rule-description"]
    category = values["rule-category"]
    amount = _parse_amount(values["rule-amount"])
    if amount is None:
      self._error("bedrag ongeldig of 0 (niet toegelaten)")
      self._fields["rule-amount"].focus()
      return
    if not description:
      self._error("omschrijving mag niet leeg zijn")
      self._fields["rule-description"].focus()
      return
    if category not in approved_categories():
      self._error(f"categorie {category!r} is niet in de goedgekeurde lijst")
      self._fields["rule-category"].focus()
      return

    frequency = values["rule-frequency"].lower() or "monthly"
    start = values["rule-start"]
    try:
      date.fromisoformat(start)
    except ValueError:
      # A Tab-past cannot smuggle an unresolved shorthand through.
      self._error(f"ongeldige start: {start!r}")
      self._fields["rule-start"].focus()
      return
    day_text = values["rule-day"]
    day = int(day_text) if day_text.isdigit() else None
    month_text = values["rule-month"]
    month = int(month_text) if month_text.isdigit() else None
    end = values["rule-end"].strip()

    from financials.recurrence_cli import add_recurrence

    rule = Recurrence(
      description=description,
      category=category,
      amount=amount,
      frequency=frequency,
      day=day,
      month=month,
      start=start,
      end=end,
    )
    problem = _validate(rule)
    if problem:
      self._error(problem)
      return

    rc = add_recurrence(
      description=description,
      category=category,
      amount=amount,
      frequency=frequency,
      day=day,
      month=month,
      start=start,
      end=end,
    )
    if rc != 0:
      self._error("opslaan mislukt (zie de CLI-gate)")
      return
    self.dismiss(description)
