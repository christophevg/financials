"""The TUI's Phase B entry form: ONE modal for every family — the
editable replacement of the readonly DetailScreen. space/enter on a row
opens it prefilled (preview); the same form in confirm-mode is the `C`
key on pending rows.

One source of truth for the RULES: the save mutations are the CLI's
commands.cmd_update, edit._move_to_expected (the actual→future move),
confirm._commit_expected (the expected→actual commit) and
recurrence_cli.commit_instance (the rule-instance confirm with its
supersede-vs-exception verdict) — only the PROMPTING is native widgets.

The dialog opens with NO field focused: a screen-level space closes it
again (open → look → close, the finger is already on space) and the
first Tab focuses the Datum field through Textual's native focus chain
(no custom tab binding — it would hijack the walk later). Once a field
has focus, space types a space; Enter advances the walk (Datum →
Omschrijving → Categorie → Bedrag; on Bedrag it submits); Esc cancels
from anywhere; Enter with nothing focused submits as-is.

Date entry accepts shorthand (`.` = today, `+n`/`-n` = relative days,
`d/m` = current year, `d/m/yyyy` = full) next to plain ISO — resolved
the moment the Datum field is submitted, and re-resolved at submit time
(a Tab-past cannot smuggle an unresolved shorthand through).

Saldo fields don't exist here: balances are engine-computed — the fold
re-runs after every save and the toast carries the new checking
balance. A no-op preview (Esc or Enter with every field unchanged)
touches nothing: the journal is only ever appended on a real change.

Group rollup rows never open (the app refuses them before pushing).

Tests: pilot-pressable; validation errors render inline (a Static line).
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date, timedelta

from rich.markup import escape
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Grid
from textual.screen import ModalScreen
from textual.widgets import Input, Static

from financials.config import approved_categories
from financials.entry import _validate_amount
from financials.model import STATUS_EXPECTED, Transaction
from financials.recurrences import Recurrence

_FIELD_ORDER = ["entry-date", "entry-description", "entry-category", "entry-amount"]

_LABELS = {
  "entry-date": "Datum",
  "entry-description": "Omschrijving",
  "entry-category": "Categorie",
  "entry-amount": "Bedrag",
}

_ABORT = "q"  # a bare 'q' submitted in a field cancels (CLI parity, add.py)

_MODE_EDIT = "edit"
_MODE_CONFIRM = "confirm"


class FutureInstanceChoice(ModalScreen[str | None]):
  """The future rule instance's choice (CLI parity with edit <r-id>'s
  future menu): "1" = de regel wijzigen (the form's desc/cat/amount),
  "2" = alleen deze instantie (expected exception), esc = annuleren —
  the entry dialog stays open with all values intact. No autofocus: the
  choice is a keypress, matching the CLI's bare-Enter = cancel default."""

  BINDINGS = [
    Binding("1", "apply_rule", "De regel", show=False),
    Binding("2", "except_instance", "Alleen deze instantie", show=False),
    Binding("escape", "cancel", "Annuleren", show=False),
  ]

  AUTO_FOCUS = ""  # "" = match nothing → open with nothing focused (the entry.py trap)

  DEFAULT_CSS = """
  FutureInstanceChoice {
    align: center middle;
  }
  #future-choice-dialog {
    width: 72;
    height: auto;
    border: round $warning;
    background: white;
    padding: 1 2;
  }
  #future-choice-title {
    text-style: bold;
    color: $warning;
    margin-bottom: 1;
  }
  #future-choice-body {
    margin-bottom: 1;
  }
  #future-choice-values {
    margin-bottom: 1;
  }
  """

  def __init__(
    self,
    rule_description: str,
    occurrence_date: date,
    iso_date: str,
    description: str,
    category: str,
    amount: float,
    *,
    changed_only_date: bool,
  ) -> None:
    super().__init__()
    self._rule_description = rule_description
    self._occurrence_date = occurrence_date
    self._iso_date = iso_date
    self._description = description
    self._category = category
    self._amount = amount
    self._changed_only_date = changed_only_date

  def compose(self) -> ComposeResult:
    with Container(id="future-choice-dialog"):
      yield Static("Toekomstige instantie van een regel", id="future-choice-title")
      yield Static(
        escape(self._rule_description)
        + " — instantie "
        + escape(self._occurrence_date.isoformat()),
        id="future-choice-body",
      )
      yield Static(
        "bewerkte waarden: "
        + "  ".join(
          [
            escape(self._iso_date),
            escape(self._description),
            escape(self._category),
            f"{self._amount:+,.2f}",
          ]
        ),
        id="future-choice-values",
      )
      yield Static(
        "1: de regel wijzigen   2: alleen deze instantie   esc: annuleren",
        id="future-choice-hint",
      )

  def action_apply_rule(self) -> None:
    if self._changed_only_date:
      # A date-only edit carries nothing the rule can take: no-op back to
      # the form (the dialog stays open, error text explains) — the
      # caller's callback receives a sentinel it refuses (the CLI parity:
      # choice "1" on an unchanged rule body is a no-op, not a switch).
      self.dismiss("1:date-only")
      return
    self.dismiss("1")

  def action_except_instance(self) -> None:
    self.dismiss("2")

  def action_cancel(self) -> None:
    self.dismiss(None)


class _Field(Input):
  """An entry-form field: escape cancels the dialog. A plain Input blurs
  on escape — this form wants one-press cancel from anywhere (the
  subclass binding overrides Input's own escape binding)."""

  BINDINGS = [Binding("escape", "cancel_dialog", "Annuleren", show=False)]

  def action_cancel_dialog(self) -> None:
    screen = self.screen
    if isinstance(screen, EntryScreen):
      screen.action_cancel()


def parse_date_input(text: str, today: date) -> date | None:
  """The Datum field's shorthand: `.` = today, `+n`/`-n` = today ± n
  days, `d/m` = day/month of the current year, `d/m/yyyy` = full — next
  to plain ISO (the default). Any other string is invalid (None)."""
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


class EntryScreen(ModalScreen[str | None]):
  """The entry form. dismiss(value): the id the cursor re-lands on (the
  new committed id on a family move), None on cancel/no-op — the app's
  callback rebuilds the table; None leaves everything as it was."""

  # Empty string = match nothing → open with nothing focused. (None
  # would fall back to the App's "*" default and steal focus, which
  # would kill the space-closes-preview flow.) The first Tab hit starts
  # the walk through Textual's native focus chain.
  AUTO_FOCUS = ""

  BINDINGS = [
    Binding("escape", "cancel", "Annuleren", show=False),
    Binding("space", "cancel", "Sluiten", show=False),
    Binding("q", "cancel", "Sluiten", show=False),
    # Enter with nothing focused (nothing typed yet): submit as-is.
    Binding("enter", "submit_screen", "Vastleggen", show=False),
  ]

  DEFAULT_CSS = """
  EntryScreen {
    align: center middle;
  }
  #entry-dialog {
    width: 64;
    height: auto;
    border: round $primary;
    background: white;
    padding: 1 2;
  }
  #entry-title {
    text-style: bold;
    margin-bottom: 1;
  }
  #entry-provenance {
    color: $text-muted;
    margin-bottom: 1;
  }
  #entry-grid {
    layout: grid;
    grid-size: 2;
    grid-columns: 1fr 3fr;
    height: auto;
  }
  #entry-grid Static {
    padding: 1 1 0 0;
    color: $text-muted;
  }
  #entry-grid Input {
    width: 100%;
  }
  #entry-error {
    height: auto;
    margin-top: 1;
    color: $error;
  }
  #entry-buttons {
    height: auto;
    margin-top: 1;
  }
  #entry-buttons Static {
    color: $text-muted;
  }
  """

  def __init__(
    self,
    mode: str,
    t: Transaction,
    checking: float | None,
    savings: float | None,
    kind: str,
    *,
    today: date,
  ) -> None:
    super().__init__()
    self._mode = mode
    self._t = t
    self._kind = kind
    self._today = today
    self._checking = checking
    self._savings = savings
    # The family (the dispatch keys below): a rule instance is virtual
    # (r:-id), an expected row lives in the store (e####/STATUS), the
    # rest are journaled actuals. Group rollups never reach this screen.
    self._is_rule = bool(t.id) and t.id.startswith("r:")
    self._is_expected = not self._is_rule and t.status == STATUS_EXPECTED

  def compose(self) -> ComposeResult:
    balance_parts = [
      part
      for part in (
        f"checking {self._checking:,.2f}" if self._checking is not None else None,
        f"spaar {self._savings:,.2f}" if self._savings is not None else None,
      )
      if part
    ]
    provenance = f"{self._t.id or '—'} · {self._t.date} · {self._kind}"
    if balance_parts:
      provenance += f"  ·  {' · '.join(balance_parts)}"
    if self._mode == _MODE_CONFIRM:
      title = "Bevestigen met aanpassingen"
    elif self._is_rule:
      title = "Instantie van regel"
    else:
      title = "Transactie bewerken"
    with Container(id="entry-dialog"):
      yield Static(title, id="entry-title")
      yield Static(escape(provenance), id="entry-provenance")
      with Grid(id="entry-grid"):
        for field_id in _FIELD_ORDER:
          yield Static(_LABELS[field_id], classes="label")
          yield _Field(id=field_id, value=self._prefill(field_id))
      yield Static("", id="entry-error")
      with Container(id="entry-buttons"):
        yield Static("enter: volgend/vastleggen · esc: annuleren")

  def on_mount(self) -> None:
    """Open with NOTHING focused: space closes the dialog again and the
    first tab starts the walk (the owner's preview-first flow)."""
    self.set_focus(None)

  def _prefill(self, field_id: str) -> str:
    if field_id == "entry-date":
      return self._t.date
    if field_id == "entry-description":
      return self._t.description
    if field_id == "entry-category":
      return self._t.category or ""
    return f"{self._t.amount_eur:.2f}" if self._t.amount_eur is not None else ""

  # --- the field walk ---------------------------------------------------------

  @property
  def _fields(self) -> dict[str, _Field]:
    return {fid: self.query_one(f"#{fid}", _Field) for fid in _FIELD_ORDER}

  def _field_values(self) -> dict[str, str]:
    return {fid: inp.value.strip() for fid, inp in self._fields.items()}

  def _error(self, message: str) -> None:
    """Render an inline validation error (empty string clears it)."""
    self.query_one("#entry-error", Static).update(escape(message) if message else "")

  def action_cancel(self) -> None:
    self.dismiss(None)

  def action_submit_screen(self) -> None:
    """Enter with nothing focused: submit as-is (the keyboard confirm —
    a prefilled save without the walk)."""
    self._submit()

  def _focus_next(self, field_id: str) -> None:
    idx = _FIELD_ORDER.index(field_id)
    self._fields[_FIELD_ORDER[min(idx + 1, len(_FIELD_ORDER) - 1)]].focus()

  def on_input_submitted(self, event: Input.Submitted) -> None:
    """Enter on a field: walk forward. The Datum field resolves its
    shorthand IN PLACE (the walked-on value is the resolved one — what
    you see is what saves). 'q' aborts (CLI parity with add)."""
    field = event.input
    if field.id == "entry-date":
      resolved = parse_date_input(field.value, self._today)
      if resolved is None:
        self._error(f"ongeldige datum: {field.value!r} (. · +n · -n · d/m · d/m/jjjj · jjjj-mm-dd)")
        field.focus()
        return
      self._error("")
      field.value = resolved.isoformat()
      self._focus_next("entry-date")
      return
    if field.value.strip() == _ABORT:
      self.dismiss(None)
      return
    if field.id == "entry-description":
      self._error("")
      self._focus_next("entry-description")
      return
    if field.id == "entry-category":
      typed = field.value.strip()
      if typed not in approved_categories():
        self._error(f"categorie {typed!r} is niet in de goedgekeurde lijst")
        return
      self._error("")
      self._focus_next("entry-category")
      return
    self._submit()  # Bedrag: the walk's tail submits

  # --- the save dispatch ------------------------------------------------------

  def _validated_common(self) -> tuple[str, str, str, float] | None:
    """The per-save gates shared by every family: date (shorthand is
    resolved HERE too — a Tab-past cannot smuggle it through), then
    description, category, amount. First refusal wins, the field is
    focused and the error rendered inline. Returns None when refused."""
    values = self._field_values()
    resolved = parse_date_input(values["entry-date"], self._today)
    if resolved is None:
      self._error(f"ongeldige datum: {values['entry-date']!r}")
      self._fields["entry-date"].focus()
      return None
    if not values["entry-description"]:
      self._error("omschrijving mag niet leeg zijn")
      self._fields["entry-description"].focus()
      return None
    if values["entry-category"] not in approved_categories():
      self._error(f"categorie {values['entry-category']!r} is niet in de goedgekeurde lijst")
      self._fields["entry-category"].focus()
      return None
    amount = _validate_amount(values["entry-amount"])
    if amount is None:
      self._error("bedrag ongeldig of 0 (niet toegelaten)")
      self._fields["entry-amount"].focus()
      return None
    return (resolved.isoformat(), values["entry-description"], values["entry-category"], amount)

  def _submit(self) -> None:
    """The family dispatch (the same rules as the CLI edit/confirm
    paths). The dialog is only ever pushed for actual/expected/rule —
    group rows are refused app-side — so the branch set is complete."""
    common = self._validated_common()
    if common is None:
      return
    iso_date, description, category, amount = common

    if self._mode == _MODE_CONFIRM:
      self._confirm_save(iso_date, description, category, amount)
    else:
      self._edit_save(iso_date, description, category, amount)

  # -- edit mode (space/enter on a row) -----------------------------------------

  def _edit_save(self, iso_date: str, description: str, category: str, amount: float) -> None:
    if not self._changed(iso_date, description, category, amount):
      self.dismiss(None)  # pure preview: nothing appended, nothing rebuilt
      return

    if self._is_rule:
      # A rule instance is virtual: the rule owns every field, so its
      # edit-save IS a confirm (commit_instance — supersede when the
      # commit covers the period, otherwise the exception records the
      # drift). Unchanged Enter never reaches here (gate above).
      self._confirm_save(iso_date, description, category, amount)
      return

    if self._is_expected:
      self._save_expected(iso_date, description, category, amount)
      return
    self._save_actual(iso_date, description, category, amount)

  def _changed(self, iso_date: str, description: str, category: str, amount: float) -> bool:
    """True when any field differs from the prefill (the no-op preview
    gate: an all-Enter walk on an unchanged row may not touch journal or
    store)."""
    t = self._t
    amount_text = f"{amount:.2f}"
    prefill_text = f"{t.amount_eur:.2f}" if t.amount_eur is not None else ""
    return (
      iso_date != t.date
      or description != t.description
      or category != (t.category or "")
      or amount_text != prefill_text
    )

  def _save_expected(self, iso_date: str, description: str, category: str, amount: float) -> None:
    """The e#### store row: still-future edits update the store (the
    CLI's _edit_expected branch — replace + save_expected); a
    today-or-past date commits it into the ledger (the CLI's
    confirm-to-actual: _commit_expected retires the e-row in the same
    mutation). An all-Enter walk on a LANDED row is therefore exactly
    the CLI's confirm-by-Enter."""
    t = self._t
    if iso_date <= self._today.isoformat():
      from financials.confirm import _commit_expected

      entry = _commit_expected(
        replace(
          t,
          date=iso_date,
          description=description,
          category=category,
          amount_eur=amount,
        )
      )
      if entry is None:
        self._error("Niet bevestigd: de boeking kon niet worden toegepast.")
        return
      self.dismiss(entry.id or t.id)
      return

    from financials.model import load_expected, save_expected

    expected = load_expected()
    updated = [
      replace(
        x,
        date=iso_date,
        description=description,
        category=category,
        amount_eur=amount,
      )
      if x.id == t.id
      else x
      for x in expected
    ]
    save_expected(updated)
    self.dismiss(t.id)

  def _save_actual(self, iso_date: str, description: str, category: str, amount: float) -> None:
    """The journaled actual: a to-future date moves the row to expected
    (the CLI's _move_to_expected — delete first, then add_expected; its
    console hint is invisible here, the error surfaces through rc),
    otherwise one cmd_update. Toasts belong to the app callback."""
    t = self._t
    if iso_date > self._today.isoformat():
      from financials.edit import _move_to_expected

      rc = _move_to_expected(
        t,
        iso_date,
        {"description": description, "category": category, "amount_eur": amount},
      )
      if rc != 0:
        self._error("verplaatsen naar expected mislukte — herstel met 'financials expect'")
        return
      moved = self._expected_id(iso_date, description)
      self.dismiss(moved)
      return

    from financials.commands import cmd_update

    _mutation, entry = cmd_update(
      target=t.id,
      iso_date=iso_date,
      description=description,
      category=category,
      amount=amount,
    )
    if entry is None:
      self._error("Niet bijgewerkt: doelrij verdwenen.")
      return
    self.dismiss(entry.id or t.id)

  def _expected_id(self, iso_date: str, description: str) -> str:
    """The just-moved expected row's id (store lookup by
    date+description — the add.py _expected_id pattern; the row's own
    id when the lookup misses)."""
    from financials.model import load_expected

    for row in load_expected():
      if row.date == iso_date and row.description == description:
        return row.id or ""
    return self._t.id or ""

  # -- confirm mode (C on a pending row; rule instances in edit mode) -----------

  def _confirm_save(self, iso_date: str, description: str, category: str, amount: float) -> None:
    """The confirm-with-edits save: rule instances through the shared
    commit_instance (its supersede-vs-exception verdict applies: a
    covering commit — same category, |Δamount| ≤ AMOUNT_TOLERANCE,
    |Δdate| ≤ DAY_WINDOW — supersedes the instance, a drifted one is
    recorded as an exception so it leaves OPEN); landed expected rows
    through _commit_expected. A confirmed date ahead of today is
    refused for landed rows (an actual never lies ahead — the CLI's own
    gate, mirrored here) but a FUTURE rule instance gets the CLI parity
    modal: "de regel" or "alleen deze instantie" (the instance is
    virtual — confirming it as an actual ahead of today is exactly the
    nonsense the gate guards against, while editing the rule or excepting
    the occurrence is well-defined for every future date)."""
    t = self._t
    if iso_date > self._today.isoformat():
      if self._is_rule:
        from financials.recurrence_cli import _find_instance

        hit = _find_instance(t.id)
        if hit is None:
          self._error(f"Onbekende instantie: {t.id}")
          return
        rule_hit, occurrence_date = hit
        self.app.push_screen(
          FutureInstanceChoice(
            rule_hit.description,
            occurrence_date,
            iso_date,
            description,
            category,
            amount,
            changed_only_date=self._only_date_changed(
              iso_date, description, category, amount
            ),
          ),
          callback=lambda choice: self._future_instance_save(
            choice, t, rule_hit, occurrence_date, iso_date, description, category, amount
          ),
        )
        return
      self._error("bevestigen met een toekomstige datum kan niet — wijzig de rij via enter/space")
      self._fields["entry-date"].focus()
      return

    if self._is_rule:
      from financials.recurrence_cli import _find_instance, commit_instance

      hit = _find_instance(t.id)
      if hit is None:
        self._error(f"Onbekende instantie: {t.id}")
        return
      rule_hit, occurrence_date = hit
      rc, committed_id = commit_instance(
        rule_hit,
        occurrence_date,
        date.fromisoformat(iso_date),
        description,
        category,
        amount,
      )
      if rc != 0:
        self._error("Niet bevestigd: de boeking kon niet worden toegepast.")
        return
      self.dismiss(committed_id or t.id)
      return

    from financials.confirm import _commit_expected

    entry = _commit_expected(
      replace(
        t,
        date=iso_date,
        description=description,
        category=category,
        amount_eur=amount,
      )
    )
    if entry is None:
      self._error("Niet bevestigd: de boeking kon niet worden toegepast.")
      return
    self.dismiss(entry.id or t.id)

  def _only_date_changed(
    self, iso_date: str, description: str, category: str, amount: float
  ) -> bool:
    """The form's desc/cat/amount all match the prefill and only the date
    moved (the "de regel" choice's no-op gate — a rule edit carries no
    date, so a date-only change has nothing to apply)."""
    t = self._t
    amount_text = f"{amount:.2f}"
    prefill_text = f"{t.amount_eur:.2f}" if t.amount_eur is not None else ""
    return (
      description == t.description
      and category == (t.category or "")
      and amount_text == prefill_text
      and iso_date != t.date
    )

  def _future_instance_save(
    self,
    choice: str | None,
    t: Transaction,
    rule_hit: Recurrence,
    occurrence_date: date,
    iso_date: str,
    description: str,
    category: str,
    amount: float,
  ) -> None:
    """The modal's verdict: "1" edits the RULE (the form's
    desc/cat/amount; a date-only edit is a no-op note), "2" excepts THIS
    occurrence (expected row + the instance date exempted), Esc/None
    leaves everything open. Either applied path re-points the retired
    r:-id across all groups, dismisses this screen with the new id
    (cursor re-lands on it) or with None."""
    if choice == "1:date-only":
      # The modal refused a date-only "de regel": no-op with the
      # explanation inline, the dialog stays open (the walk's values are
      # intact and a different choice / further edits remain possible).
      self._error(
        "alleen de datum is gewijzigd — een regel kent geen datum; "
        "pas omschrijving/categorie/bedrag aan of kies alleen-deze-instantie"
      )
      return
    if choice == "1":
      if self._only_date_changed(iso_date, description, category, amount):
        self._error(
          "alleen de datum is gewijzigd — een regel kent geen datum; "
          "pas omschrijving/categorie/bedrag aan of kies alleen-deze-instantie"
        )
        return
      from financials.groups import repoint_member
      from financials.recurrence_cli import apply_rule_fields

      rc, new_id, remaps = apply_rule_fields(
        rule_hit, occurrence_date, description, category, amount
      )
      if rc != 0:
        self._error("Niet gewijzigd: de regel kon niet meer worden gevonden.")
        return
      # The instance ids are content hashes: the rule edit re-minted EVERY
      # occurrence's id, and every group holding ANY of them must follow —
      # re-pointing only the edited occurrence leaves its sibling
      # occurrences stale (they escape the group rollup: the owner's
      # doubling report). t.id is among the remaps.
      for old_id, new_occurrence_id in remaps:
        repoint_member(old_id, new_occurrence_id)
      self.dismiss(new_id or t.id)
      return
    if choice == "2":
      from financials.groups import repoint_member
      from financials.recurrence_cli import except_occurrence

      new_id = except_occurrence(
        rule_hit, occurrence_date, iso_date, description, category, amount
      )
      if new_id is None:
        self._error("Niet gewijzigd: de expected-rij kon niet worden opgeslagen.")
        return
      repoint_member(t.id, new_id)
      self.dismiss(new_id)
      return
    # None (esc/annuleer): the dialog stays as it was — the walk is
    # still open on the same fields (no forced dismiss).
    return
