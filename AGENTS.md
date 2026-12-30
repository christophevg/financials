# AGENTS.md — financials

Project-specific facts for agents working in this repo. Cross-project
rules live in `AGENTS.global.md`; session notes in `SESSION.md`.

## What this is

`financials` — a personal cashflow management CLI (Dutch-language UI
strings): a durable event journal (seeded by a one-time bootstrap of the
historical `cashflow.tsv`) with a ledger checkpoint, reviewed fix files
for batch cleanup, visualization, and forecast. Src-layout Python package,
`uv`-managed, entry point `financials.cli:main` (see `pyproject.toml`).

## Personal Information Discipline

This repo is public (under the owner's real GitHub login): the owner's
financial reality must never leak into it. The rules apply to ALL
tracked files — source, tests, docs, scripts, and commit messages.

- **Fictional data only.** Nothing extracted from the live stores
  (`~/.financials/data`) may appear in tracked files: no real
  descriptions or merchant/counterparty names, no real amounts or
  balances, no real dates tied to real descriptions, and no live config
  values (category names can be personal too). Tests and docs use
  synthetic fixtures only (e.g. Salaris, Huur, Boodschappen, round
  numbers).
- **High-risk spots (where real traces actually entered):** test
  fixtures copied from live rows; incident/design narratives in docs;
  pinned tip balances in scripts, gates or docstrings; live-data tests
  that assert concrete values.
- **Live-data gates assert structure, never values:** presence of
  balances, fold ≡ checkpoint agreement, row-count floors — a
  hardcoded real value goes stale with every use of the app AND is a
  privacy leak.
- **Before ANY commit:** review the staged diff (`git diff --cached`)
  and confirm explicitly to the owner that it carries no personal
  information. Stage explicit paths (never `git add --all`), and keep
  the confirmation one line: state what was checked, not that "it's
  probably fine".
- **A violation is its own commit:** if personal information is found
  (in the diff or in history), STOP and report to the owner —
  sanitization and any history rewrite are owner-approved actions,
  never silent fixes.

## Data & configuration (never commit these)

- All stores live under the config-driven `data_dir` (owner's: `~/.financials/data`):
  `journal.jsonl` (append-only audit trail; the committed ledger),
  `ledger.json` (checkpoint), `expected.json` (one-off future entries),
  `recurrences.json` (recurring rules), `groups.json` (row rollups),
  `cleanup_fixes*` (reviewed fix files, renamed `*.applied` when applied).
- Config: `~/.financials.toml` (user) + `./financials.toml` (project) via
  the clevis cascade; keys: `categories`, `data_dir`. Repo carries generic
  defaults only. `config_loader.load_config` disables the CLI layer.
- `SESSION.md` is gitignored transient session state.
- `groups.json` — named rollups of rows (credit-card statements): Group
  dataclass in `groups.py`, ids `g####`; members resolve across the three
  id families via `groups.resolve_member`; NOT journaled (organization
  metadata like rules/expected). The view hides members and shows one
  `📁 <label> (n)` rollup at the rollup date (group's own date, else
  members' max) — uncommitted members re-time the total there; fully
  committed groups roll up display-only in the actuals window.
  `confirm <g-id>` multi-confirms landed members and re-points e-ids.

## Commands

- `make sync` / `make test` (env `TEST=` selects a file, e.g.
  `tests/test_entry.py`) / `make check` (ruff + mypy + pytest) /
  `make format` (ruff format + autofix) /
  `make run CMD=<subcommand> ARGS="<flags>"`.
- `view`, `add`, `delete`, `edit`, `report` are thin wrappers over `run`.
- CLI: `tui [--days X]` = scrollable view (Textual; package
  `src/financials/tui/` — `__init__.py` view + dialogs, `add.py` the
  add form, `entry.py` the entry form, `rules.py` the rule form).
  Consumes `ledger_view.build_view` (the composition as data — one
  composition, `list` and TUI both render from it; knobs: `days_back`,
  `projection_horizon` (the TUI's rolling 365 days — it crosses the
  year's end; the walk keeps the footer's year-end checkpoint),
  `today` for tests, `filter` for the `/` bar).
  The table holds the FULL committed history (build_view's `history`
  list, ascending); initial position: the entry closest to today,
  vertically centered (`_today_anchor_row` + `_position_at` — the same
  centering after every save/confirm/nudge/add re-landing; ties prefer
  the row dated today-or-later; clamped at the table edges). Keys
  ↑/↓ j/k,
  PgUp/PgDn, Home/End, q/Esc. Space/Enter on a row opens the
  `EntryScreen` (tui/entry.py — the ONE form for actual/expected/
  rule-instance rows; group rollups refuse; DetailScreen is deleted):
  opens with NOTHING focused (`AUTO_FOCUS = ""` — None inherits the
  App's `*` and steals focus; same for the rule form; the app pins
  `AUTO_FOCUS = "#ledger-table"` because the default `*` matched the
  display:none filter bar and an invisible focused Input swallowed
  every keypress); a save dispatches the family through the CLI cores
  (cmd_update / _move_to_expected / _commit_expected / commit_instance);
  a FUTURE rule instance's save opens the `FutureInstanceChoice` modal
  (CLI parity with `edit <r-id>`'s future menu: `1` = the rule takes the
  form's desc/cat/amount via `recurrence_cli.apply_rule_fields`, `2` =
  this occurrence leaves the rule via `except_occurrence` (expected row
  + instance-date exemption), esc = back to the form; a date-only rule
  choice is a no-op note. The rule path re-points by REMAPS:
  `apply_rule_fields` returns (rc, new-id, (old,new) pair per projected
  occurrence) — the id is a content hash over the rule body, so ONE edit
  re-mints EVERY instance id; re-pointing siblings too keeps group
  members inside the rollup (re-pointing only the edited occurrence let
  stale siblings escape and double — owner-reported). `except_occurrence`
  re-points only the edited occurrence (correct: others keep their ids)),
  Esc or unchanged submit touches nothing. `C` = same form in
  confirm-mode (a confirmed date ahead of today stays refused for
  landed rows — an actual never lies ahead). `a` opens the `AddScreen`
  form (`tui/add.py`): native
  widgets whose RULES are imported from the CLI modules
  (entry._validate / commands.projected_checking / cmd_add /
  expected.add_expected) — same dispatch as the CLI (future date →
  expected register); the saldo gate compares against a fresh
  projection. `r` opens the `RuleScreen` (tui/rules.py — ADD-ONLY rule
  form; rule editing stays CLI): `_validate` / `_parse_amount` /
  `_snap_to_weekday` / fully-flagged `add_recurrence` are the rule
  cores; End-submits the walk (the _focus_next tail); weekday tokens
  (ma..zo, mon..sun) in Start snap the anchor forward. All three forms
  share the fuzzy category autocomplete (`textual-autocomplete`,
  screen-level overlay — never a grid child: that shifts the layout):
  focus opens the full approved list, typing narrows, completion
  advances; Enter on a hidden dropdown accepts an exact approved
  category only. Every save rebuilds the table via build_view
  (table.clear + row_ids reset — the parallel list is ours) and lands
  the cursor. `c` zero-prompt-confirms, `C` opens the entry form in
  confirm mode; Phase A quick actions: shift+↑/↓ date-nudge (actuals
  only), backspace the delete modal. `/` filter: a `_FilterInput` bar
  (Enter keeps — stays visible; Esc clears; subclass needed: plain
  Input blurs on escape and the app's q/escape=quit would fire). Perf:
  the engine work (journal boot + per-row hash verify, projection
  walk) runs ONCE in `_load_view` (mount + after every save); per
  keystroke `_refilter` re-applies ONLY the needle to the held
  composition and refills the table, debounced 0.12 s
  (`_FILTER_DEBOUNCE_SECONDS`) — a full build_view per keystroke was
  slug-gish on real histories. The filtered view re-lands the cursor
  on its row when it survives the filter.
- CLI: `confirm [ID]` = zero-prompt confirm of open entries (landed
  `e####` / `r:-hash`; committed `t####` = no-op; `g####` = group
  multi-confirm; bare = OPEN-section picker). Fast path; `edit <id>`
  stays the adjust path. Core: `src/financials/confirm.py`; rule commits
  go through `recurrence_cli.commit_instance` (shared with edit's
  interactive confirm); OPEN rows come from `ledger_view.open_rows`.
- `yoker.toml` allowlist for the make tool: `run` → `[CMD, ARGS]`,
  `test` → `[TEST]`, `lint` → `[LINT_FLAGS]`. Only these env vars are
  allowed.
- The Makefile is owner-managed (write-protected): propose changes, never edit.

## Invariants (do not break)

- `transactions.json` is the only actuals store; expected one-offs live in
  `expected.json`; recurring rules in `recurrences.json` are **never
  materialized** — they expand dynamically at view time and real entries
  supersede rule instances per period.
- Every mutation (add/confirm/update/delete) goes through the fixes
  engine and is journaled to `journal.jsonl` (append-only).
- New global fix ops MUST be added to `GLOBAL_OPS` in `fixes.py` and MUST
  be idempotent (return "nothing to do" when already applied).
- Categories come from config (`approved_categories()`).
- **Tests are SELF-CONTAINED — they NEVER read a real/used store**
  (owner rule, 2026-09-28, after the live gates red-flagged on a
  healthy journal: any trailing update/delete makes the fold's tip a
  journal row, not an entry). Invariant gates run on synthetic
  journals built through the real write path (see
  test_data_quality.py, test_fold_checkpoint_agreement_full_spectrum)
  — asserting the WRITERS preserve the invariants, not that history
  stayed clean.
- Every store a flow READS must be isolated in tests (conftest covers
  journal + expected; groups/recurrences patches are per-test file) —
  stores resolve at CALL time through the `*_file()` choke points in
  `model.py`/`fixes.py`, never via module-level imports.

## Known gaps / next

- `financials recurrence` CLI landed (list/add/pause/resume/remove/edit/
  detect) long ago; detector quality tuning against the owner's real
  history is still open.
- `financials group` CLI landed (list/show/create/add/remove/edit/delete
  + `confirm <g-id>` + edit/delete g-id resolvers). Open: partially-
  committed groups show committed members individually (no mixed split
  rendering yet); `groups.resolve_member`'s last-resort re-derivation of
  edited-rule instance ids re-expands every active rule per unknown id
  (fine at this scale, worth a cache if rules grow).
- Footer hint idea (owner, phase 7): "regels adres je via (prefix van
  de) omschrijving".
- Possible follow-ups the owner noted in passing: red for negative
  Verandering cells + footer "Onder nul" lines (list only today).
- migration/ dir still holds repair backups (events*.jsonl, *.bak) —
  owner said "delete in a few days" (as of 09-21).
