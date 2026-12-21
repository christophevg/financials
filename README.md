# financials

Personal cashflow management: journal, visualize, and forecast a
manually maintained ledger — a durable event journal (with per-row
content-hash ids) plus a ledger checkpoint, seeded from a
one-time bootstrap of the historical `cashflow.tsv`.

The tool keeps an auditable, mechanical pipeline: the committed rows live
in the event journal, every later change is a journaled mutation
(add/confirm/update/delete, each rehash-verified), and the
forecast is built only from explicit, human-approved inputs (future entries
and recurring rules) — never from statistical guesswork.

## Commands

| Command | Purpose |
|---------|---------|
| `financials fix --file F` / `--all` | Apply reviewed cleanup-fix files (JSON or TOML, `cleanup_fixes*`), oldest first; every application is recorded to an append-only journal. |
| `financials add` | Add a transaction — interactive, fully flagged, or shorthand (see below). Future-dated entries go to the expected register automatically. |
| `financials expect` | Manage one-off future entries (`--date --description --category --amount`, `--list`, `--remove=<id>`). |
| `financials edit [ID]` / `financials delete [ID]` | Edit or delete a transaction (`t####`) or expected entry (`e####`), with confirmation; changes are replay-checked and journaled. |
| `financials confirm [ID]` | Confirm an open entry in one go: a landed expected entry (`e####`) or rule instance (`r:...`) commits as-is, zero prompts (the fast path; `edit <id>` is the adjust path). A group id (`g####`) confirms all landed members in one go. Bare `confirm` shows the OPEN section to pick from. |
| `financials group ...` | Group rows into one virtual rollup row (credit-card statements): `list`, `show <g>`, `create`, `add <g> <id>...`, `remove <g> <id>...`, `edit <g>`, `delete <g>`. The group is addressed by id (`g####`, unique prefix) or by name (case-insensitive; `add Mastercard e0016`); `add`/`remove` accept multiple ids in one go (all-or-nothing). The view shows the rollup (`📁 <name>`) with the member total at the rollup date; members keep their ids and are never modified by grouping. |
| `financials list --days X --project Y` | Ledger view: actuals of the last X days + projection of the next Y days (expected one-offs + recurring-rule expansions, superseded per period by real entries). |
| `financials tui [--days X]` | Interactive scrollable view (Textual): full committed history, openstaand and a rolling-12-month projection (crosses the year's end; the footer keeps its year-end checkpoint) in one list; opens on the last X days (default 3) and scrolls up through history to the first transaction. Space/Enter opens the selected row as an editable entry form (actual → edit, expected/rule-instance → confirm, with preview; Esc or an unchanged submit touches nothing), `a` the add form, `r` the add-a-recurring-rule form (rule editing stays CLI), `c` zero-prompt-confirm, `C` the entry form in confirm mode, backspace delete (with confirmation); all forms validate and persist through the same cores as the CLI. `/` live-filters the list on description, category or id (Enter keeps, Esc clears — balances and positions never move). Keys: ↑/↓ or j/k one row, PgUp/PgDn page, Home/End ends, shift+↑/↓ date ±1 on an actual row, q/Esc quit/close. |
| `financials report [--months N] [--year Y] [--top N]` | Visual report: monthly flows, category breakdown, balance curve. |

### Shorthand quick-add

`financials add "[date] [amount] [Category:]description"` — e.g.

```
financials add "gisteren -25 Kafe"
financials add "-3d +1200 Salaris"
```

Dates accept ISO, `vandaag/today`, `morgen/tomorrow`, `gisteren/yesterday`,
or relative `±Nd` days (the `d` suffix is required — a bare `-25` is always
an amount). Amounts are signed or currency-marked; missing fields are
prompted, nothing is silently assumed.

## Configuration

Personal configuration lives outside the repo:

- `~/.financials.toml` — user level (personal categories, `data_dir`)
- `./financials.toml` — project level, overrides user

The repo carries only generic defaults (categories *Inkomsten*/*Uitgaven*,
data in `~/financials-data`), so it runs anywhere without leaking personal
data. All data stores (`expected.json`, `recurrences.json`, `groups.json`,
`journal.jsonl`, `cleanup_fixes*`) live under the configured `data_dir`.

## Development

The project uses [`uv`](https://docs.astral.sh/uv/) and a Makefile:

```
make sync        # install/sync dependencies into the uv-managed venv
make test        # run the test suite (incl. the data-quality gate)
make run CMD=report ARGS="--months 6"
make view        # ledger: last 3 days + 14-day projection (DAYS/PROJECT vars)
make size        # line counts per module
```

The data-quality tests run against the real `transactions.json` and skip
automatically when no data has been imported yet.

Run the CLI locally with `uv run financials --help`.
