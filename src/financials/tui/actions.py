"""The TUI's prompt-free row-action cores (Phase A): quick confirm,
delete and date-nudge — the RULES are the CLI cores (confirm's
_commit_expected, recurrence_cli.commit_instance, commands.cmd_update /
cmd_delete, groups.delete_group's save step), imported here; only the
PROMPTING lives in the TUI modals: the delete modal's 'ja' gate, the
confirm key has none (zero-prompt like the CLI).

Every function raises ActionError(rejection reason) instead of printing
to a console the TUI does not have; the caller renders the reason as a
toast / modal line. Confirm returns the id the cursor lands on.
"""

from __future__ import annotations

import typing

from datetime import date, timedelta

if typing.TYPE_CHECKING:
  from financials.groups import Group

from financials.model import (
  STATUS_ACTUAL,
  Transaction,
  find_entry,
  load_expected,
  save_expected,
)


class ActionError(Exception):
  """A refused action: `message` is the owner-facing rejection reason."""


# --- resolve (the shared family dispatch) ------------------------------------


def _project_rule(rule, occurrence_date: date, entry_id: str) -> Transaction:
  """A rule instance as a projected Transaction row (status expected —
  the same status groups.resolve_member uses for virtual instances)."""
  return Transaction(
    id=entry_id,
    date=occurrence_date.isoformat(),
    description=rule.description,
    category_raw=rule.category,
    category=rule.category,
    amount_eur=rule.amount,
    status="expected",
  )


def _project_actual(entry) -> Transaction:
  """A journal entry (model Transaction fields) as a view Transaction —
  the projection edit.py/delete.py build too."""
  return Transaction(
    id=entry.id or "",
    date=entry.date.isoformat(),
    description=entry.description,
    category_raw=entry.category,
    category=entry.category,
    subcategory_raw="",
    subcategory="",
    amount_eur=entry.postings.get("checking"),
    status=STATUS_ACTUAL,
    linked_id="",
    balance_checking=entry.balances.get("checking"),
    balance_savings=entry.balances.get("savings"),
  )


def resolve_row(entry_id: str) -> tuple[str, Transaction]:
  """Which family does this row belong to? confirm.py's resolution order,
  generalized: rule instance (r:) → expected (e####) → group (g####) →
  committed. Returns (family, projection-Transaction); family one of
  "actual" | "expected" | "rule" | "group"."""
  if entry_id.startswith("r:"):
    from financials.recurrence_cli import _find_instance

    hit = _find_instance(entry_id)
    if hit is not None:
      rule, occurrence_date = hit
      return "rule", _project_rule(rule, occurrence_date, entry_id)
    raise ActionError(f"Onbekende id: {entry_id}")

  if entry_id.startswith("e") and entry_id[1:].isdigit():
    expected = find_entry(entry_id, [], load_expected())
    if expected is not None:
      return "expected", expected

  if entry_id.startswith("g") and entry_id[1:].isdigit():
    from financials.groups import find_group, load_groups

    if (group := find_group(load_groups(), entry_id)) is not None:
      return "group", _rollup_of_group(group)

  from financials.commands import command_journal
  from financials.journal import load_ledger

  ledger = load_ledger(command_journal())
  entry, _ = ledger.find(entry_id)
  if entry is not None:
    return "actual", _project_actual(entry)
  raise ActionError(f"Onbekende id: {entry_id}")


def _rollup_of_group(group: Group) -> Transaction:
  """The group's virtual rollup row (group_rollup over its resolveable
  members) — the row confirm multi-confirm acts on; delete/nudge refuse."""
  from financials.groups import group_rollup, resolve_member

  members = [
    resolved for member_id in group.members if (resolved := resolve_member(member_id)) is not None
  ]
  return group_rollup(group, members)


def create_group_from_selection(
  member_ids: list[str],
  label: str,
  *,
  date_text: str = "",
  category: str = "",
  note: str = "",
) -> str:
  """Create a group from the TUI's selection — ActionError on refusal
  (empty label or unknown member ids; the screen renders the reason
  inline like its other validation), the new g#### id on success. The
  rules are groups.create_group_with_members."""
  from financials.groups import create_group_with_members

  rc, result = create_group_with_members(
    member_ids, label, date_text=date_text, category=category, note=note
  )
  if rc != 0:
    raise ActionError(result)
  return result


# --- confirm -----------------------------------------------------------------


def confirm_row(entry_id: str, today: date) -> str:
  """Zero-prompt confirm (the `c` key). LANDED expected rows commit
  through _commit_expected (the e-row retires, the actual lands, the id
  re-points); LANDED rule instances commit with the rule's own values
  (commit_instance's supersede logic keeps OPEN clean); a group
  multi-confirms its LANDED members; an already-committed row is an
  idempotent no-op. FUTURE rows are refused — the owner confirms them
  through the confirm-with-edits form (Phase B) or nudges the date
  first."""
  if entry_id.startswith("r:"):
    return _confirm_rule_instance(entry_id, today)
  family, t = resolve_row(entry_id)
  if family == "actual":
    return entry_id  # already committed — idempotent no-op
  if family == "expected":
    if t.date > today.isoformat():
      raise ActionError(
        f"{entry_id} is nog toekomst ({t.date}) — datum kan met shift+pijl "
        "niet; open de rij om te bevestigen met aanpassingen."
      )
    if t.amount_eur is None:
      raise ActionError("Deze rij heeft geen bedrag om te bevestigen.")
    from financials.confirm import _commit_expected

    entry = _commit_expected(t)
    if entry is None:
      raise ActionError("Niet bevestigd: de boeking kon niet worden toegepast.")
    return entry.id or entry_id
  if family == "group":
    return _confirm_group_members(entry_id, today)
  raise ActionError(f"Onbekende id: {entry_id}")


def _confirm_rule_instance(entry_id: str, today: date) -> str:
  """Land a rule instance through the CLI's commit_instance (the shared
  no-prompt core; its supersede-vs-exception logic keeps OPEN clean). A
  FUTURE instance is refused on this zero-prompt path."""
  from financials.recurrence_cli import _find_instance, commit_instance

  hit = _find_instance(entry_id)
  if hit is None:
    raise ActionError(f"Onbekende id: {entry_id}")
  rule_hit, occurrence_date = hit
  if occurrence_date > today:
    raise ActionError(
      "Instantie is nog toekomst — bevestig via de bevestig-met-"
      "aanpassingen modus of wacht tot de datum geland is."
    )
  rc, committed_id = commit_instance(
    rule_hit,
    occurrence_date,
    occurrence_date,
    rule_hit.description,
    rule_hit.category,
    rule_hit.amount,
  )
  if rc != 0:
    raise ActionError("Niet bevestigd: de boeking kon niet worden toegepast.")
  # The cursor re-lands on the COMMITTED row (the virtual instance id
  # stops existing once superseded — its content-hash twin is the actual).
  return committed_id or entry_id


def _confirm_group_members(group_id: str, today: date) -> str:
  """Confirm every LANDED member of the group in sequence, re-pointing
  each e#### in the membership list exactly as confirm._confirm_group
  does (fresh group load per save — resolve_member reboots the ledger)."""
  from financials.groups import find_group, load_groups, resolve_member, save_groups
  from financials.recurrence_cli import _find_instance, commit_instance

  group = find_group(load_groups(), group_id)
  if group is None:
    raise ActionError(f"Onbekende groep: {group_id}")
  confirmed = 0
  for member_id in group.members:
    t = resolve_member(member_id)
    if t is None or t.date > today.isoformat() or t.status == STATUS_ACTUAL or t.amount_eur is None:
      continue  # future / dangling / already-actual / amount-less skip
    if member_id.startswith("r:"):
      hit = _find_instance(member_id)
      if hit is not None:
        rule_hit, occurrence_date = hit
        _rc, committed_id = commit_instance(
          rule_hit,
          occurrence_date,
          occurrence_date,
          rule_hit.description,
          rule_hit.category,
          rule_hit.amount,
        )
        if committed_id:
          # The r-members re-point to the committed ids exactly as
          # confirm._confirm_group does (fresh load per save).
          groups = load_groups()
          target_now = find_group(groups, group_id)
          if target_now is not None and member_id in target_now.members:
            target_now.members = [committed_id if m == member_id else m for m in target_now.members]
            save_groups(groups)
          confirmed += 1
      continue
    from financials.confirm import _commit_expected

    entry = _commit_expected(t)
    if entry is None:
      continue
    confirmed += 1
    groups = load_groups()
    target = find_group(groups, group_id)
    if target is not None and member_id in target.members:
      target.members = [entry.id or member_id if m == member_id else m for m in target.members]
      save_groups(groups)
  if not confirmed:
    raise ActionError(f"{group_id}: niets om te bevestigen (alles toekomst of al actual).")
  return group_id


# --- delete ------------------------------------------------------------------


def delete_row(entry_id: str) -> str:
  """The delete core (the 'ja' gate lives in the TUI modal): actuals via
  cmd_delete (journaled; the pre-image travels), expected via the store
  drop, a rule instance via the suppression step (its date joins the
  rule's exceptions — the rule keeps running), a group via the group
  delete (members survive; un-group)."""
  from financials.recurrence_cli import _find_instance, load_recurrences, save_recurrences

  family, t = resolve_row(entry_id)
  if family == "actual":
    from financials.commands import cmd_delete

    _mutation, deleted = cmd_delete(t.id)
    if not deleted:
      raise ActionError(f"Onbekende id: {t.id}")
    return t.id
  if family == "expected":
    expected = load_expected()
    save_expected([x for x in expected if x.id != t.id])
    return t.id
  if family == "rule":
    hit = _find_instance(entry_id)
    if hit is None:
      raise ActionError(f"Onbekende id: {entry_id}")
    _rule_hit, occurrence_date = hit
    rules = load_recurrences()
    for rule in rules:
      if rule.description == _rule_hit.description and rule.category == _rule_hit.category:
        rule.exceptions = sorted(set(rule.exceptions) | {occurrence_date.isoformat()})
    save_recurrences(rules)
    return entry_id
  if family == "group":
    from financials.groups import load_groups, save_groups

    groups = load_groups()
    save_groups([g for g in groups if g.id != entry_id])
    return entry_id
  raise ActionError(f"Onbekende id: {entry_id}")


# --- nudge (shift+arrow) ------------------------------------------------------


def nudge_row(entry_id: str, delta_days: int, today: date) -> Transaction:
  """Shift+↑/↓: quick date repositioning. Only journaled actuals nudge —
  one cmd_update (the engine re-inserts on a date move and the fold
  re-chains the balances). Expected rows change through the entry form
  (Phase B) or the CLI (metadata, not the journaled ledger); rule rows
  are virtual (the rule owns the date — one-instance changes are the
  exception flow); group rollups are display rows."""
  family, t = resolve_row(entry_id)
  if family != "actual":
    raise ActionError(
      "Alleen journaal-geboekte rijen schuiven met shift+pijl — verwachte "
      "en regel-rijen via enter (entry-modus) bevestigen of aanpassen."
    )
  if t.amount_eur is None:
    raise ActionError("Deze rij heeft geen bedrag in de checking-keten.")
  new_date = date.fromisoformat(t.date) + timedelta(days=delta_days)
  if new_date > today:
    raise ActionError("Een actual ligt nooit in de toekomst — niet verschoven.")
  from financials.commands import cmd_update

  _mutation, entry = cmd_update(
    target=t.id,
    iso_date=new_date.isoformat(),
    description=t.description,
    category=t.category,
    amount=float(t.amount_eur),
  )
  if entry is None:
    raise ActionError("Niet bijgewerkt: doelrij verdwenen.")
  from financials.commands import command_journal
  from financials.journal import load_ledger

  refreshed, _ = load_ledger(command_journal()).find(t.id)
  return _project_actual(refreshed) if refreshed else t
