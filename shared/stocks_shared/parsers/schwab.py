"""Schwab CSV parser."""

import math
import re
import csv
from collections import defaultdict
from datetime import date

from stocks_shared.corporate_actions import merger_note

_TICKER_RE = re.compile(r"^[A-Z]{1,6}(\.[A-Z]{1,2})?$")


def parse_dollar(s):
    if not s:
        return None
    s = re.sub(r"[$,\s]", "", s)
    try:
        return float(s)
    except ValueError:
        return None


def parse_date(raw):
    m = re.search(r"as of (\d{2}/\d{2}/\d{4})", raw)
    return m.group(1) if m else raw.strip()


def _parse_rows_to_transactions(rows):
    """Convert raw Schwab CSV DictReader rows to transaction list format."""
    transactions = []
    for row in rows:
        action = row.get("Action", "").strip()
        raw_date = row.get("Date", "").strip()
        if not action or not raw_date:
            continue
        if not re.search(r"\d{2}/\d{2}/\d{4}", raw_date):
            continue
        if action in ("Current Price", "Calls Current Market Value", "Puts Current Market Value"):
            continue

        date_str = parse_date(raw_date)
        symbol = row.get("Symbol", "").strip()
        qty_s = row.get("Quantity", "").strip()
        price_s = row.get("Price", "").strip()
        fees_s = row.get("Fees & Comm", "").strip()
        amount_s = row.get("Amount", "").strip()

        if "Dividend" in action:
            amount = parse_dollar(amount_s)
            transactions.append([
                date_str, action, "Dividend", symbol, "", "", "", "", "",
                "" if amount is None else amount, ""
            ])
            continue

        # Internal Transfer: shares arriving from a TDA→Schwab account migration.
        # Record as "Transfer In" so compute_status can flag the position as
        # Inconsistent until the original buy transactions are located.
        if action == "Internal Transfer":
            qty = abs(float(qty_s.replace(",", ""))) if qty_s and re.search(r"\d", qty_s) else ""
            if qty == "" or not math.isfinite(qty) or qty <= 0:
                continue
            transactions.append([
                date_str, "Transfer In", "Stock", symbol,
                "", "", qty, "", "", "", ""
            ])
            continue

        # "Journaled Shares" with an option symbol and "EXPIRATION" in the description
        # is the TDA way of recording an option expiration (pre-Schwab migration rows).
        description = row.get("Description", "").strip()
        if action == "Journaled Shares" and "EXPIRATION" in description.upper():
            action = "Expired"

        opt = re.match(r"\S+\s+(\d{2}/\d{2}/\d{4})\s+([\d.]+)\s+([CP])\b", symbol)
        if opt:
            expiration = opt.group(1)
            strike = float(opt.group(2))
            opt_type = "Call" if opt.group(3) == "C" else "Put"
        else:
            expiration = ""
            strike = ""
            opt_type = "Stock"

        qty_raw = abs(float(qty_s.replace(",", ""))) if qty_s and re.search(r"\d", qty_s) else ""
        qty = qty_raw if qty_raw == "" or math.isfinite(qty_raw) else ""
        # A journal's direction is only in its sign. Keep it: with two linked
        # accounts in one CSV (say a securities-lending sub-account), shares
        # out of one and into the other must not read as the same row twice.
        if (action in ("Journal", "Journaled Shares") and opt_type == "Stock"
                and qty != "" and qty_s.startswith("-")):
            qty = -qty
        price = parse_dollar(price_s)
        fees = parse_dollar(fees_s)
        amount = parse_dollar(amount_s)

        transactions.append([
            date_str, action, opt_type, symbol,
            strike if strike != "" else "",
            expiration,
            qty,
            "" if price is None else price,
            "" if fees is None else fees,
            "" if amount is None else amount,
            "",
        ])

    # Schwab CSVs are newest-first and carry only a date (no intraday time),
    # so same-day trades can only be ordered by their position in the file.
    # Reverse to oldest-first before the *stable* date sort below, so that a
    # same-day round trip (e.g. buy then sell) is replayed in the order it
    # happened rather than the order Schwab printed it. Without this, the buy
    # that opened the position lands after the sell that closed it and the share
    # count momentarily goes negative.
    transactions.reverse()
    transactions.sort(key=lambda r: (r[0][6:], r[0][:2], r[0][3:5]))
    return transactions


# ── Mergers ───────────────────────────────────────────────────────────────
#
# Schwab records a stock-for-stock merger as two "Stock Merger" rows on one
# date: the new ticker's shares in (positive) and the old security's out
# (negative). By then the old ticker is retired, so its row carries a CUSIP
# instead, and only the description ties it back to the position. The same
# action also covers a company swapping its own shares one-for-one under a
# new ticker (Planet 13 moving from Canada to Nevada, PLNHF -> PLNH), which
# is a rename, not a sale. See stocks_shared.corporate_actions for how real
# mergers are valued.

#: Words that end the distinctive part of a company name. Schwab abbreviates
#: them inconsistently ("PLANET 13 HOLDINGS INC N" / "PLANET 13 HLDGS INC").
_NAME_SUFFIXES = {
    "HOLDINGS", "HOLDING", "HLDGS", "HLDG", "INC", "CORP", "CORPORATION",
    "CO", "COMPANY", "LTD", "LIMITED", "PLC", "LLC", "LP", "SA", "NV", "AG",
    "CLASS",
}

#: Cash in lieu of a fractional share follows its merger within days.
_CASH_IN_LIEU_DAYS = 30


def _issuer(description):
    """'PLANET 13 HLDGS INC NXXXMANDATORY MERGER...' -> 'PLANET 13'."""
    words = []
    for w in re.findall(r"[A-Z0-9&]+", (description or "").upper()):
        if w in _NAME_SUFFIXES:
            break
        words.append(w)
    return " ".join(words)


def _row_day(row):
    m = re.search(r"(\d{2})/(\d{2})/(\d{4})", parse_date(row.get("Date") or ""))
    return date(int(m[3]), int(m[1]), int(m[2])) if m else None


def _signed_qty(row):
    try:
        return float((row.get("Quantity") or "").replace(",", ""))
    except ValueError:
        return 0.0


def _find_mergers(raw_rows):
    """[{day, date, old, new, out_qty, in_qty, rename, rows}], oldest first.

    A date pairs when its out rows all name one security and its in rows
    another, in equal numbers. Anything less certain is left alone, to show
    up under Other Transactions: two mergers on one day, a cash component,
    or an old security that doesn't match exactly one ticker in the file.

    Repeated rows pair one-to-one and nothing here depends on how many
    shares are held, so the output scales with the input. The merge
    engine's verification relies on that (see csv_merge._verify).
    """
    by_day = defaultdict(list)
    seen = defaultdict(list)          # ticker -> [(day, issuer)]
    for row in raw_rows:
        day = _row_day(row)
        if day is None:
            continue
        symbol = (row.get("Symbol") or "").strip()
        if _TICKER_RE.match(symbol):
            seen[symbol].append((day, _issuer(row.get("Description"))))
        if (row.get("Action") or "").strip() == "Stock Merger":
            by_day[day].append(row)

    mergers = []
    retired = set()                   # tickers an earlier merger ended
    for day in sorted(by_day):
        rows = by_day[day]
        outs = [r for r in rows if _signed_qty(r) < 0]
        ins = [r for r in rows if _signed_qty(r) > 0]
        if (not outs or len(outs) != len(ins)
                or len(outs) + len(ins) != len(rows)
                or any((r.get("Amount") or "").strip() for r in rows)
                or any(len({(r["Symbol"].strip(), _signed_qty(r))
                            for r in side}) != 1 for side in (outs, ins))):
            continue
        new = ins[0]["Symbol"].strip()
        if not _TICKER_RE.match(new):
            continue
        old = outs[0]["Symbol"].strip()
        issuer = _issuer(outs[0].get("Description"))
        if not _TICKER_RE.match(old):
            matches = {
                t for t, uses in seen.items()
                if t != new and t not in retired and issuer
                and any(d <= day and name == issuer for d, name in uses)
            }
            if len(matches) != 1:
                continue
            old = matches.pop()
        if old == new:
            continue
        retired.add(old)
        retired.discard(new)
        for out, inn in zip(outs, ins):
            out_qty, in_qty = -_signed_qty(out), _signed_qty(inn)
            mergers.append({
                "day": day, "date": day.strftime("%m/%d/%Y"),
                "old": old, "new": new, "out_qty": out_qty, "in_qty": in_qty,
                "rename": (out_qty == in_qty and bool(issuer)
                           and issuer == _issuer(inn.get("Description"))),
                "rows": (out, inn),
            })
    return mergers


def _find_cash_in_lieu(raw_rows, mergers):
    """[(row, merger)] for cash paid instead of a merger's fractional share."""
    found = []
    for row in raw_rows:
        if (row.get("Action") or "").strip() != "Cash In Lieu":
            continue
        day = _row_day(row)
        symbol = (row.get("Symbol") or "").strip()
        near = [m for m in mergers
                if not m["rename"] and m["new"] == symbol and day
                and 0 <= (day - m["day"]).days <= _CASH_IN_LIEU_DAYS]
        if near and parse_dollar(row.get("Amount")) is not None:
            found.append((row, near[-1]))
    return found


def _apply_mergers(ticker_transactions, mergers, cash_in_lieu):
    """Add the merger rows, in place. ``mergers`` must be oldest first."""
    for m in mergers:
        old, new = m["old"], m["new"]
        if m["rename"]:
            # One continuous holding: its history, and so its cost and
            # holding period, follows it to the new ticker.
            ticker_transactions.setdefault(new, [])[:0] = (
                ticker_transactions.pop(old, []))
            ticker_transactions[new].append([
                m["date"], "Symbol Change", "Stock", new, "", "",
                m["in_qty"], "", "", "", f"{old} became {new}"])
            continue
        note = merger_note(old, m["out_qty"], new, m["in_qty"])
        # Amounts stay blank for corporate_actions.resolve_merger_values,
        # which prices them at market: a parser makes no network calls.
        ticker_transactions.setdefault(old, []).append([
            m["date"], "Sell", "Stock", old, "", "", m["out_qty"],
            "", "", "", note])
        # First, so a same-day sale of the new shares replays after it.
        ticker_transactions.setdefault(new, []).insert(0, [
            m["date"], "Buy", "Stock", new, "", "", m["in_qty"],
            "", "", "", note])

    # The new ticker's purchase covers whole shares only, so the fraction's
    # cash is the rest of what the old shares fetched. No quantity: the
    # merger row already closed them all.
    for row, m in cash_in_lieu:
        ticker_transactions.setdefault(m["old"], []).append([
            parse_date(row["Date"]), "Sell", "Stock", m["old"], "", "", "",
            "", "", parse_dollar(row["Amount"]),
            f"Cash in lieu of fractional {m['new']} share"])

    for rows in ticker_transactions.values():
        rows.sort(key=lambda r: (r[0][6:], r[0][:2], r[0][3:5]))


def parse_all_transactions(filepath):
    """Parse a Schwab all-transactions CSV.

    Returns (ticker_transactions, other_rows):
    - ticker_transactions: dict {ticker: [transaction rows]}
    - other_rows: list of raw CSV dicts that don't belong to any position
    """
    from stocks_shared.parsers import CASH_EQUIVALENTS

    OPTION_ACTIONS = {"Sell to Open", "Buy to Open", "Buy to Close", "Sell to Close",
                      "Expired", "Assigned"}
    STOCK_ACTIONS = {"Buy", "Sell"}
    TRANSFER_IN_ACTION = "Internal Transfer"

    def is_position(symbol):
        """A tradeable position, as opposed to the cash sweep."""
        return bool(_TICKER_RE.match(symbol)) and symbol not in CASH_EQUIVALENTS

    raw_rows = []
    with open(filepath, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            raw_rows.append(row)

    mergers = _find_mergers(raw_rows)
    cash_in_lieu = _find_cash_in_lieu(raw_rows, mergers)
    # These become the synthesized rows _apply_mergers adds.
    consumed = {id(r) for m in mergers for r in m["rows"]}
    consumed |= {id(r) for r, _ in cash_in_lieu}

    # A merger's tickers are positions even if they never trade here: the
    # new one's journals and dividends must attach to it.
    position_tickers = {t for m in mergers for t in (m["old"], m["new"])}
    for row in raw_rows:
        action = row.get("Action", "").strip()
        symbol = row.get("Symbol", "").strip()
        raw_date = row.get("Date", "").strip()
        qty_s = row.get("Quantity", "").strip()
        if not action or not raw_date or not re.search(r"\d{2}/\d{2}/\d{4}", raw_date):
            continue
        if action in OPTION_ACTIONS:
            m = re.match(r"([A-Z]+)\d*\s+\d{2}/\d{2}/\d{4}", symbol)
            if m:
                position_tickers.add(m.group(1))
        elif action in STOCK_ACTIONS and is_position(symbol):
            position_tickers.add(symbol)
        elif action == TRANSFER_IN_ACTION and is_position(symbol) and re.search(r"\d", qty_s):
            position_tickers.add(symbol)

    ticker_raw = defaultdict(list)
    other_rows = []
    for row in raw_rows:
        if id(row) in consumed:
            continue
        action = row.get("Action", "").strip()
        symbol = row.get("Symbol", "").strip()
        raw_date = row.get("Date", "").strip()
        if not action or not raw_date or not re.search(r"\d{2}/\d{2}/\d{4}", raw_date):
            continue

        assigned = None
        if action in OPTION_ACTIONS:
            m = re.match(r"([A-Z]+)\d*\s+\d{2}/\d{2}/\d{4}", symbol)
            if m:
                assigned = m.group(1)
        elif action in STOCK_ACTIONS and is_position(symbol):
            assigned = symbol
        elif action == TRANSFER_IN_ACTION and is_position(symbol):
            assigned = symbol
        elif symbol and symbol in position_tickers:
            assigned = symbol

        if assigned:
            ticker_raw[assigned].append(row)
        else:
            other_rows.append(row)

    ticker_transactions = {
        t: _parse_rows_to_transactions(rows)
        for t, rows in ticker_raw.items()
    }
    _apply_mergers(ticker_transactions, mergers, cash_in_lieu)
    return ticker_transactions, other_rows
