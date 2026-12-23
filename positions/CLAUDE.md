# CLAUDE.md — positions

Claude Code instructions for the Google Sheets position tracker.

## Purpose

Turn a brokerage transaction CSV into a fully formatted Google Sheet —
stock positions, covered calls, sold puts, dividends, a P&L breakdown,
and a cross-position summary — with live prices from Yahoo Finance.

## Running the tool

Always run from the **repo root** using `uv run`:

```bash
uv run positions/run_tracker.py                       # all configured accounts
uv run positions/run_tracker.py --brokerage schwab    # one brokerage only
uv run positions/run_tracker.py --csv input/OTHER.csv # override the CSV path
uv run positions/run_tracker.py --list-accounts       # show account names
uv run positions/run_tracker.py --accounts fidelity_522 schwab556
uv run positions/run_tracker.py --rebuild             # rebuild closed tabs too
```

Reads `positions/config.toml` (per-account Google Sheet IDs + CSV
paths). Supported brokerages: **Schwab, Robinhood, Fidelity, Merrill
Edge** — set `brokerage` in config to match the export. CSV parsers
come from the `stocks-shared` package (`shared/stocks_shared/parsers/`),
dispatched by `parsers.get_parser(brokerage)`.

`--accounts` selects by the optional `name` key in config.toml, which
defaults to the CSV's basename. Everything named runs in one process so
the Yahoo cache stays shared.

## The console

```bash
uv run streamlit run positions/run_console.py     # http://localhost:8502
```

`run_console.py` → `src/console_app.py`. Three panels: **Run Sheets**
(tick accounts, run, watch the output stream; a **Rebuild all tabs**
checkbox passes `--rebuild` to either kind of run), **Merge Transactions**
(fold a new brokerage export into the CSV an account points at, with a
preview; each candidate row also carries its own archive and delete
buttons), and **History** (`src/history.py`).

History has two sources, deliberately. The console appends its own
actions — merges, archives, deletions, runs — to
`positions/console_history.jsonl` as JSON Lines; `history.record()`
swallows its own errors, because a failed log entry must never undo the
action it was describing. Runs started from the CLI never reach that
file, so `history.tracker_runs()` parses `positions/tracker.log` as
well. Both are gitignored.

The console never imports the tracker — a run shells out to
`run_tracker.py` so `sheets.configure()`'s module-global state lives and
dies in its own process. It reads `config.toml` and never writes it.

Routing (`_route` in `console_app.py`) tries matching rows, then an
account number in the filename, then shared tickers. The account number
is the trailing 3+ digits of the account's CSV basename or `name`
(`fidelity_954`). A tie, or a filename that contradicts the matching
rows, selects no account: merge verification cannot detect a wrong
target. The row's **Merges into** dropdown overrides the routing.

Merging lives in `shared/stocks_shared/csv_merge.py`, not here, because
it needs the same per-brokerage column knowledge the parsers have. Its
`_SPECS` table names each brokerage's date column, identity columns, and
volatile columns; when you change a parser's column handling, check that
table. Correctness is enforced by re-parsing the merged output and
requiring the transaction set to equal the union of both inputs — which
is why the writer does not have to reproduce Merrill's space padding or
Robinhood's embedded newlines byte-for-byte.

Merrill has two export layouts. The newer one (header starts
`"Settlement date"`, has an "Exported on" / "Selected account(s)"
preamble and no Trade Date) is rewritten into the classic layout by
`parsers.merrill.read_settlement_layout`, which both the parser and the
merge engine call. Trade Date is inferred there, so Merrill rows are
matched on Settlement Date. Existing pending rows inside the export's
date range are dropped as superseded (`MergeResult.superseded`).

## Credentials & auth

Google Sheets OAuth client at `~/.config/google-sheets-oauth.json`
(setup steps in `../google-sheets-setup/`). The first run opens a
browser to authorize; subsequent runs are silent.

## Behavior notes

- Each run deletes and recreates the ticker tabs and summary tabs —
  except a **closed** ticker whose transactions haven't changed since its
  tab was built. That tab is kept as-is (no Yahoo lookups, no rebuild);
  only its Summary-Closed row is rewritten. `src/closed_cache.py` records
  what was built in `positions/closed_cache.json` (gitignored, keyed by
  spreadsheet ID). A kept tab is rebuilt when its transactions change
  (including a reopen), when the tab is missing, or when the tab-drawing
  code changes — the cache fingerprints `layout.py`, `setup_tab.py`,
  `sheets.py` and `stocks_shared/analysis.py`, so editing any of them
  rebuilds every closed tab once. `--rebuild` forces a full rebuild.
  A closed tab's stock price is therefore frozen; its K5 note says so in
  bold red, with the date it was built. Tabs are re-sorted at the
  end of the run, since rebuilt tabs are appended after kept ones: open,
  then inconsistent, then closed, alphabetical within each group.
- A position is **Inconsistent** when its share or contract count goes
  negative, or when an option is still open more than 7 days after it
  expired (its Expired/Assigned row is missing). Inside those 7 days it
  is only a warning, since brokers book expirations a day or so late.
- Tabs are colored by status in that same step: green open, gray closed,
  red inconsistent. Summary tabs match the positions they list.
- Multiple accounts run **serially**, not in parallel — the Google
  Sheets API quota and Yahoo's rate limit are per-project / per-IP, so
  serial avoids 429s. Prices and option chains are cached in memory
  across accounts, so each ticker is fetched once per run.
- Stock-for-stock mergers (Robinhood `MRGS` + `OCA` rows) are modelled by
  `stocks_shared.corporate_actions`: the old ticker sells and the new one
  buys the converted shares at **market value on the merger date**
  (priced by the tracker after parsing), and each short option moves to
  the new ticker's tab at its open premium as an adjusted contract —
  e.g. DVN1, 70 DVN/contract, recorded in the row's Notes. Sheet
  formulas use that deliverable for intrinsic value and coverage; cash
  still settles at strike × 100.
- Schwab `Stock Merger` rows get the same market-value treatment. Schwab
  lists the old shares under a CUSIP, so the parser matches them to a
  ticker by company name; `Cash In Lieu` of the fractional share counts as
  proceeds on the old ticker. A 1:1 swap within the same company (PLNHF ->
  PLNH) is a **rename** instead: the whole history moves to the new
  ticker's tab, keeping its cost and dates. Ambiguous rows (two mergers in
  one day, a cash component, no single name match) stay in Other
  Transactions. Options open across a Schwab merger are not converted.
  Fidelity and Merrill merger rows are not yet handled.
- Two linked Schwab accounts can share one CSV and sheet: merge both
  exports into the same file (556 and its securities-lending account
  XXX158 both go into `schwab556.csv`). Share journals between them have
  no effect on holdings, so the position stays whole. The merge matches
  rows by content, so a trade identical in both accounts (same day,
  symbol, quantity, price and amount) would be counted once.
- Option market values use the Yahoo `(bid + ask) / 2` midpoint. When
  Yahoo has no quote (its chains skip strikes on thin, long-dated
  contracts), `stocks_shared.option_value` tries the Schwab midpoint, then
  a Black-Scholes estimate priced at the nearest listed strike's IV; the
  sheet labels an estimate `(est.)`. Schwab uses the scanner's `[schwab]`
  config and token (`src/schwab_quotes.py`) and is skipped — never a
  login prompt — when the token has expired. The console's Run Sheets
  panel shows the token's remaining life (a warning under a day or once
  expired) with how to renew; it never renews it itself.

## Brokerage CSV input

Place exports in the repo-root `input/` directory (gitignored). Config
CSV paths resolve relative to the repo root. For a hand-written manual
format (when you lack a supported export), see
[../docs/stockpile-format.md](../docs/stockpile-format.md).
