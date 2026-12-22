"""Robinhood CSV parser."""

import re
import csv
from collections import defaultdict

from stocks_shared.corporate_actions import (
    adjusted_deliverable,
    deliverable_note,
    merger_note,
)

# Trans codes treated as position-forming (options)
_OPTION_CODES = {"STO", "BTC", "OEXP", "OASGN"}
# Trans codes treated as position-forming (stocks)
_STOCK_CODES = {"Buy", "Sell"}

# Matches option descriptions in two forms:
#   "MOH 1/15/2027 Call $200.00"
#   "Option Expiration for PYPL 3/20/2026 Call $95.00"
_OPT_DESC_RE = re.compile(
    r"(?:Option Expiration for\s+)?"
    r"([A-Z]+\d*)"                    # ticker (may have adjustment digit, e.g. RKT1)
    r"\s+(\d{1,2}/\d{1,2}/\d{4})"    # date M/D/YYYY
    r"\s+(Call|Put)"
    r"\s+\$?([\d.]+)"                 # strike
)


def parse_dollar(s):
    """Parse Robinhood dollar strings: '$1,234.56' and '($1,234.56)' → float."""
    if not s:
        return None
    s = s.strip()
    negative = s.startswith("(") and s.endswith(")")
    cleaned = re.sub(r"[$()\s,]", "", s)
    try:
        val = float(cleaned)
        return -val if negative else val
    except ValueError:
        return None


def _norm_date(d):
    """M/D/YYYY or MM/D/YYYY → MM/DD/YYYY."""
    parts = d.split("/")
    return f"{int(parts[0]):02d}/{int(parts[1]):02d}/{parts[2]}"


def parse_date(raw):
    """Extract and normalize a date from a Robinhood Activity Date field."""
    m = re.search(r"(\d{1,2}/\d{1,2}/\d{4})", raw)
    return _norm_date(m.group(1)) if m else raw.strip()


def _parse_opt_description(desc):
    """Parse option info from a description field.

    Returns (ticker, expiration_MM_DD_YYYY, opt_type, strike_float) or None.
    """
    desc = " ".join(desc.splitlines())  # flatten multiline descriptions
    m = _OPT_DESC_RE.search(desc)
    if not m:
        return None
    return (
        m.group(1),
        _norm_date(m.group(2)),
        m.group(3),           # "Call" or "Put"
        float(m.group(4)),
    )


def _parse_qty(raw):
    """Parse quantity, stripping S suffix (short-position marker in ACATI rows)."""
    if not raw or not re.search(r"\d", raw):
        return ""
    return abs(float(re.sub(r"[^\d.]", "", raw)))


def _build_opt_symbol(ticker, expiration, strike, opt_type):
    """Build a Schwab-style option symbol: 'MOH 01/15/2027 200.00 C'."""
    c_or_p = "C" if opt_type == "Call" else "P"
    return f"{ticker} {expiration} {strike:.2f} {c_or_p}"


def _parse_rows_to_transactions(rows):
    """Convert raw Robinhood CSV DictReader rows to internal transaction list format.

    Each transaction is a list of 11 elements matching the Schwab parser output:
    [date, action, opt_type, symbol, strike, expiration, qty, price, fees, amount, ""]
    """
    transactions = []
    for row in rows:
        code = (row.get("Trans Code") or "").strip()
        raw_date = (row.get("Activity Date") or "").strip()
        instrument = (row.get("Instrument") or "").strip()
        description = (row.get("Description") or "").strip()
        qty_s = (row.get("Quantity") or "").strip()
        price_s = (row.get("Price") or "").strip()
        amount_s = (row.get("Amount") or "").strip()

        if not code or not raw_date or not re.search(r"\d{1,2}/\d{1,2}/\d{4}", raw_date):
            continue

        date_str = parse_date(raw_date)
        price = parse_dollar(price_s)
        amount = parse_dollar(amount_s)

        # ── Dividends ────────────────────────────────────────────────────────
        if code == "CDIV":
            transactions.append([
                date_str, "Dividend", "Dividend", instrument,
                "", "", "", "", "",
                "" if amount is None else amount,
                "",
            ])
            continue

        # ── Stock buys / sells ───────────────────────────────────────────────
        if code in _STOCK_CODES:
            qty = _parse_qty(qty_s)
            transactions.append([
                date_str, code, "Stock", instrument,
                "", "", qty,
                "" if price is None else price,
                "",
                "" if amount is None else amount,
                "",
            ])
            continue

        # ── Option transactions ───────────────────────────────────────────────
        if code in _OPTION_CODES:
            parsed = _parse_opt_description(description)
            if not parsed:
                continue
            ticker, expiration, opt_type, strike = parsed
            symbol = _build_opt_symbol(ticker, expiration, strike, opt_type)
            qty = _parse_qty(qty_s)

            action_map = {
                "STO": "Sell to Open",
                "BTC": "Buy to Close",
                "OEXP": "Expired",
                "OASGN": "Assigned",
            }
            transactions.append([
                date_str, action_map[code], opt_type, symbol,
                strike, expiration, qty,
                "" if price is None else price,
                "",
                "" if amount is None else amount,
                "",
            ])
            continue

        # ── ACATI: transfer-in from another broker ────────────────────────────
        # Stock ACATI: establish position with no cost basis (price/amount = 0).
        # Option ACATI with "S" suffix: short position transferred in → Sell to Open.
        if code == "ACATI" and instrument and re.search(r"\d", qty_s):
            is_short = qty_s.strip().upper().endswith("S")
            qty = _parse_qty(qty_s)
            parsed = _parse_opt_description(description)
            if parsed:
                ticker, expiration, opt_type, strike = parsed
                symbol = _build_opt_symbol(ticker, expiration, strike, opt_type)
                action = "Sell to Open" if is_short else "Buy to Open"
                transactions.append([
                    date_str, action, opt_type, symbol,
                    strike, expiration, qty,
                    "", "", "", "",
                ])
            else:
                # Stock transfer-in — no cost basis available
                transactions.append([
                    date_str, "Buy", "Stock", instrument,
                    "", "", qty, "", "", "", "",
                ])

    transactions.sort(key=lambda r: (r[0][6:], r[0][:2], r[0][3:5]))
    return transactions


# ── Mergers ───────────────────────────────────────────────────────────────
#
# Robinhood records a stock-for-stock merger as two MRGS rows on one date —
# the old ticker's shares out ("1200S") and the new ticker's in ("840") —
# and, a day or so later, an OCA pair per open option: the old contract out
# ("12") and the adjusted, digit-suffixed one in ("DVN1 ...", "12S"). See
# stocks_shared.corporate_actions for how these are valued.

_ADJ_ROOT_RE = re.compile(r"^([A-Z]+)\d+$")


def _sort_key(row):
    return (row[0][6:], row[0][:2], row[0][3:5])


def _find_mergers(raw_rows):
    """[{date, old, new, out_qty, in_qty}] for each MRGS out/in pair.

    A date pairs when its out rows all name one ticker and its in rows
    another, in equal numbers; conversions out of two tickers on one day
    are ambiguous and left alone. Repeated rows pair one-to-one rather
    than counting as ambiguous, so the output scales with the input — the
    merge engine's verification parses rows alongside a second copy of
    them, and a parser whose result changes with duplication fails it.
    """
    by_date = defaultdict(lambda: {"out": [], "in": []})
    for row in raw_rows:
        if (row.get("Trans Code") or "").strip() != "MRGS":
            continue
        qty_s = (row.get("Quantity") or "").strip()
        if not re.search(r"\d", qty_s):
            continue
        side = "out" if qty_s.upper().endswith("S") else "in"
        by_date[(row.get("Activity Date") or "").strip()][side].append(row)
    def _one(rows):
        return len({((r.get("Instrument") or "").strip(),
                     (r.get("Quantity") or "").strip()) for r in rows}) == 1

    mergers = []
    for raw_date, g in by_date.items():
        if (not g["out"] or len(g["out"]) != len(g["in"])
                or not _one(g["out"]) or not _one(g["in"])):
            continue
        for out, inn in zip(g["out"], g["in"]):
            mergers.append({
                "date": parse_date(raw_date),
                "old": (out.get("Instrument") or "").strip(),
                "new": (inn.get("Instrument") or "").strip(),
                "out_qty": _parse_qty(out.get("Quantity")),
                "in_qty": _parse_qty(inn.get("Quantity")),
            })
    return [m for m in mergers if m["old"] and m["new"] and m["out_qty"]]


def _find_adjustments(raw_rows, mergers):
    """OCA pairs tied to a merger: [{date, merger, old, new, qty}], where
    old/new are parsed descriptions (ticker, expiration, type, strike)."""
    # Repeated merger rows pair into repeated (identical) mergers; any one
    # of them stands for the event when matching its option adjustments.
    by_old = {m["old"]: m for m in mergers}
    by_new = {m["new"]: m for m in mergers}
    olds, news = defaultdict(list), defaultdict(list)
    for row in raw_rows:
        if (row.get("Trans Code") or "").strip() != "OCA":
            continue
        parsed = _parse_opt_description(row.get("Description") or "")
        if not parsed:
            continue
        inst = (row.get("Instrument") or "").strip()
        day = parse_date((row.get("Activity Date") or "").strip())
        m = _ADJ_ROOT_RE.match(inst)
        if m and m.group(1) in by_new:
            news[day].append((by_new[m.group(1)], parsed, row))
        elif inst in by_old:
            olds[day].append((by_old[inst], parsed, row))
    # Pair old and new rows with the same merger, day and contract terms,
    # one-to-one (see _find_mergers on why repeats must pair, not refuse).
    groups = defaultdict(lambda: ([], []))
    for day, rows in olds.items():
        for m, p, r in rows:
            groups[(day, m["old"], p[1:])][0].append((m, p, r))
    for day, rows in news.items():
        for m, p, r in rows:
            groups[(day, m["old"], p[1:])][1].append((m, p, r))
    adjustments = []
    for (day, _old, _terms), (old_rows, new_rows) in groups.items():
        if not old_rows or len(old_rows) != len(new_rows):
            continue
        for (m, old_p, _), (_, new_p, new_row) in zip(old_rows, new_rows):
            adjustments.append({
                "date": day, "merger": m, "old": old_p, "new": new_p,
                "qty": _parse_qty(new_row.get("Quantity")),
            })
    return adjustments


def _open_premium(transactions, symbol, through):
    """(contracts, premium) still open on `symbol` as of date `through`."""
    n, prem = 0.0, 0.0
    for r in transactions:
        if r[3] != symbol or r[2] not in ("Call", "Put") or r[6] == "":
            continue
        if _sort_key(r) > _sort_key([through]):
            break
        amt = float(r[9]) if r[9] != "" else 0.0
        if r[1] in ("Sell to Open", "Buy to Open"):
            n += float(r[6])
        else:
            n -= float(r[6])
        prem += amt
        if n <= 0:
            n, prem = 0.0, 0.0
    return n, prem


def _apply_corporate_actions(ticker_transactions, mergers, adjustments):
    """Add the merger and adjustment rows, in place."""
    for m in mergers:
        note = merger_note(m["old"], m["out_qty"], m["new"], m["in_qty"])
        # Amounts stay blank for corporate_actions.resolve_merger_values,
        # which prices them at market: a parser makes no network calls.
        ticker_transactions.setdefault(m["old"], []).append([
            m["date"], "Sell", "Stock", m["old"], "", "", m["out_qty"],
            "", "", "", note])
        ticker_transactions.setdefault(m["new"], []).append([
            m["date"], "Buy", "Stock", m["new"], "", "", m["in_qty"],
            "", "", "", note])

    for a in adjustments:
        m = a["merger"]
        units = adjusted_deliverable(m["in_qty"] / m["out_qty"])
        o_tk, o_exp, o_type, o_strike = a["old"]
        n_tk, n_exp, n_type, n_strike = a["new"]
        old_sym = _build_opt_symbol(o_tk, o_exp, o_strike, o_type)
        new_sym = _build_opt_symbol(n_tk, n_exp, n_strike, n_type)
        old_txns = ticker_transactions.setdefault(m["old"], [])
        n_open, prem = _open_premium(sorted(old_txns, key=_sort_key),
                                     old_sym, a["date"])
        moved = round(prem * a["qty"] / n_open, 2) if n_open > 0 else 0.0
        adj = deliverable_note(units, m["new"])
        old_txns.append([
            a["date"], "Buy to Close", o_type, old_sym, o_strike, o_exp,
            a["qty"], "", "", -moved, f"Adjusted to {n_tk} ({adj})"])
        new_txns = ticker_transactions.setdefault(m["new"], [])
        # Later trades on the adjusted contract (a close, an assignment)
        # deliver the same shares; mark them before adding the open.
        for r in new_txns:
            if r[3].split()[0] == n_tk and r[10] == "":
                r[10] = adj
        new_txns.append([
            a["date"], "Sell to Open", n_type, new_sym, n_strike, n_exp,
            a["qty"], "", "", moved, f"Adjusted from {old_sym} ({adj})"])

    for rows in ticker_transactions.values():
        rows.sort(key=_sort_key)


def parse_all_transactions(filepath):
    """Parse a Robinhood all-transactions CSV.

    Returns (ticker_transactions, other_rows):
    - ticker_transactions: dict {ticker: [transaction rows]}
    - other_rows: list of raw CSV dicts that don't belong to any position
    """
    raw_rows = []
    with open(filepath, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            raw_rows.append(row)

    mergers = _find_mergers(raw_rows)
    adjustments = _find_adjustments(raw_rows, mergers)
    # An adjusted contract's rows (DVN1 ...) belong on the new ticker's tab.
    merged_into = {mg["new"] for mg in mergers}
    adjusted_root = {}
    for row in raw_rows:
        inst = (row.get("Instrument") or "").strip()
        m = _ADJ_ROOT_RE.match(inst)
        if m and m.group(1) in merged_into:
            adjusted_root[inst] = m.group(1)

    # First pass: identify tickers that have real positions (buys/sells/options).
    # A merger's tickers count: the new one's dividends must attach to it.
    position_tickers = {t for mg in mergers for t in (mg["old"], mg["new"])}
    for row in raw_rows:
        code = (row.get("Trans Code") or "").strip()
        instrument = (row.get("Instrument") or "").strip()
        raw_date = (row.get("Activity Date") or "").strip()
        if not instrument or not re.search(r"\d{1,2}/\d{1,2}/\d{4}", raw_date):
            continue
        if code in _OPTION_CODES or code in _STOCK_CODES:
            position_tickers.add(instrument)
        elif code == "ACATI" and re.search(r"\d", row.get("Quantity") or ""):
            position_tickers.add(instrument)

    # Second pass: assign rows to tickers or other_rows.
    ticker_raw = defaultdict(list)
    other_rows = []
    for row in raw_rows:
        code = (row.get("Trans Code") or "").strip()
        instrument = (row.get("Instrument") or "").strip()
        raw_date = (row.get("Activity Date") or "").strip()
        if not re.search(r"\d{1,2}/\d{1,2}/\d{4}", raw_date):
            continue

        if (code in _OPTION_CODES or code in _STOCK_CODES) and instrument:
            ticker_raw[adjusted_root.get(instrument, instrument)].append(row)
        elif code == "CDIV" and instrument in position_tickers:
            ticker_raw[instrument].append(row)
        elif code == "ACATI" and instrument in position_tickers:
            ticker_raw[instrument].append(row)
        elif code or instrument:
            other_rows.append(row)

    ticker_transactions = {
        t: _parse_rows_to_transactions(rows)
        for t, rows in ticker_raw.items()
    }
    _apply_corporate_actions(ticker_transactions, mergers, adjustments)

    # The MRGS / OCA rows now live on the position tabs as the rows above.
    consumed = ({(mg["date"], "MRGS") for mg in mergers}
                | {(a["date"], "OCA") for a in adjustments})
    other_rows = [
        r for r in other_rows
        if (parse_date((r.get("Activity Date") or "").strip()),
            (r.get("Trans Code") or "").strip()) not in consumed
    ]
    return ticker_transactions, other_rows
