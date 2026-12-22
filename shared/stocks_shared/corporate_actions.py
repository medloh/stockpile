"""Stock-for-stock mergers and the option adjustments they cause.

When one company buys another for stock, the broker records two events:

* **Shares converted** — the old ticker's shares leave, the new ticker's
  arrive at the exchange ratio (Robinhood ``MRGS``: 1200 CTRA out, 840
  DVN in, ratio 0.70).
* **Options adjusted** — each open contract on the old ticker becomes an
  *adjusted* contract on the new one, conventionally a digit-suffixed root
  (Robinhood ``OCA``: CTRA 12/18/2026 $32 call -> DVN1). Strike and the
  $100-per-point cash multiplier are unchanged; what changes is the
  deliverable — 70 DVN per contract instead of 100 shares — so exercising
  one costs $3,200 and delivers 70 shares.

Parsers turn these into ordinary transaction rows and mark them with the
notes below. Two things they cannot do without a network call are left to
:func:`resolve_merger_values`: pricing the converted shares.

**Valuation.** The shares cross at their *market value on the merger
date*: the old ticker records a sale at that value and the new ticker a
purchase at it, so each tab answers "how did this holding do" on its own
— the old one closes with its full result, the new one starts from what
the shares were worth. A short option moves at its *open premium*
instead (closed on the old ticker, reopened on the new one for the same
amount): there is no historical option price to value it at, and the
premium is still unearned, so it belongs with the obligation.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Callable

#: Shares per contract unless a row's note says otherwise.
STANDARD_DELIVERABLE = 100

_MERGER_NOTE = "Merger: {out_qty:g} {old} -> {in_qty:g} {new}"
_MERGER_RE = re.compile(
    r"^Merger: ([\d.]+) ([A-Z.]+) -> ([\d.]+) ([A-Z.]+)")
_DELIVERABLE_NOTE = "{units:g} {underlying}/contract"
_DELIVERABLE_RE = re.compile(r"(\d+(?:\.\d+)?) [A-Z.]+/contract")


def merger_note(old: str, out_qty: float, new: str, in_qty: float) -> str:
    return _MERGER_NOTE.format(old=old, out_qty=out_qty, new=new,
                               in_qty=in_qty)


def deliverable_note(units: float, underlying: str) -> str:
    return _DELIVERABLE_NOTE.format(units=units, underlying=underlying)


def deliverable(note: str) -> float:
    """Shares delivered per contract, from a transaction's note."""
    m = _DELIVERABLE_RE.search(note or "")
    return float(m.group(1)) if m else float(STANDARD_DELIVERABLE)


def adjusted_deliverable(ratio: float) -> float:
    """Whole shares per adjusted contract; the fraction is paid in cash.

    RDFN -> RKT converted at 0.7926, and the RKT1 contracts delivered 79
    shares each plus cash in lieu of the remaining 0.26.
    """
    return float(int(round(ratio * STANDARD_DELIVERABLE, 6)))


def _parse_mmddyyyy(s: str) -> date | None:
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", s or "")
    return date(int(m.group(3)), int(m.group(1)), int(m.group(2))) if m else None


def resolve_merger_values(
        ticker_transactions: dict[str, list[list]],
        price_on: Callable[[str, date], float | None]) -> list[str]:
    """Price the share conversions a parser left unpriced, in place.

    ``price_on(ticker, day)`` returns that ticker's closing price on (or
    the first trading day after) ``day``. Each merger is priced once, from
    the *new* ticker, and both sides get the same value. Returns a message
    per merger that could not be priced — those rows keep a blank amount,
    which the sheet reads as a zero-cost transfer.
    """
    problems = []
    priced: dict[tuple, float | None] = {}
    for rows in ticker_transactions.values():
        for row in rows:
            m = _MERGER_RE.match(str(row[10]))
            if not m or row[9] != "":
                continue
            out_qty, old, in_qty, new = (float(m.group(1)), m.group(2),
                                         float(m.group(3)), m.group(4))
            key = (row[0], old, new)
            if key not in priced:
                day = _parse_mmddyyyy(row[0])
                px = price_on(new, day) if day else None
                priced[key] = None if px is None else round(px * in_qty, 2)
                if priced[key] is None:
                    problems.append(
                        f"no {new} price for {row[0]} — {old}->{new} merger "
                        f"left at $0 cost")
            value = priced[key]
            if value is None:
                continue
            if row[1] == "Sell":                 # old ticker: shares out
                row[7] = round(value / out_qty, 4)
                row[9] = value
            else:                                # new ticker: shares in
                row[7] = round(value / in_qty, 4)
                row[9] = -value
    return problems


def yahoo_close_on(ticker: str, day: date) -> float | None:
    """First Yahoo daily close on or after ``day`` (a merger can close on a
    non-trading day)."""
    from stocks_shared.yahoo import fetch_history

    try:
        hist = fetch_history(ticker, start=day.isoformat(),
                             end=(day + timedelta(days=6)).isoformat())
    except Exception:
        return None
    if hist is None or hist.empty:
        return None
    return float(hist["Close"].iloc[0])
