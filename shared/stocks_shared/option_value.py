"""Market value of a short option position, with fallbacks.

Yahoo's chains are incomplete for thin, long-dated contracts — the EVER
Jun 2027 $35 call trades, but Yahoo lists only the $12.50–$30 strikes for
that expiry. A missing quote used to leave the sheet's market value blank,
which Close-out Value and XIRR then read as a $0 buyback, overstating both.

So the value is looked up in order, stopping at the first that answers:

1. ``yahoo``    — the chain midpoint, as before.
2. ``schwab``   — the same contract's midpoint from Schwab, when the
                  caller supplies ``get_schwab`` (a callable returning a
                  client or None — called only on a Yahoo miss, so a run
                  Yahoo fully covers never touches Schwab).
3. ``estimate`` — Black-Scholes, priced with the implied vol of the nearest
                  listed strike in the same expiry, else realized vol.
                  An estimate, and labelled as one wherever it is shown.

Values are negative: a short position is a liability.

**Adjusted contracts** (``root`` like ``DVN1``, ``deliverable`` like 70
shares after a merger) skip Yahoo — its chain has no such contracts, and a
strike match would silently price the standard 100-share DVN contract
instead. Schwab lists them, matched on ``root``. The estimate prices one
as ``deliverable`` shares at an effective strike of ``100 * K /
deliverable``: it costs K x 100 to exercise and delivers that many shares.
"""

from __future__ import annotations

import logging
import math
import re
from datetime import date

from stocks_shared.black_scholes import bs_price
from stocks_shared.yahoo import (
    fetch_option_chain,
    fetch_option_market_value,
    realized_vol,
)

log = logging.getLogger(__name__)

RISK_FREE = 0.045

# Implied vols outside this band are Yahoo artefacts on illiquid strikes
# (it reports 1e-5 or 300%+ for contracts with no recent print).
_IV_MIN, _IV_MAX = 0.05, 3.0


def _expiry(expiration_str: str) -> date | None:
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", expiration_str or "")
    if not m:
        return None
    return date(int(m.group(3)), int(m.group(1)), int(m.group(2)))


def _mid(row) -> float | None:
    bid, ask, last = (float(row["bid"]), float(row["ask"]),
                      float(row["lastPrice"]))
    if bid > 0 and ask > 0:
        return (bid + ask) / 2
    return last if last > 0 else None


def _schwab_value(client, ticker, opt_type, exp: date, strike, contracts,
                  root=None):
    from stocks_shared.schwab_live import fetch_option_chain_schwab

    chain = fetch_option_chain_schwab(client, ticker, exp.isoformat())
    if chain is None:
        return None
    df = chain.calls if opt_type == "Call" else chain.puts
    row = df[(df["strike"] - float(strike)).abs() < 1e-6]
    if "root" in row:
        row = row[row["root"] == (root or ticker)]
    if row.empty:
        return None
    price = _mid(row.iloc[0])
    return None if price is None else round(-price * contracts * 100, 2)


def _nearest_strike_iv(ticker, opt_type, exp: date, strike) -> float | None:
    """Implied vol of the closest listed strike, same expiry and type."""
    chain = fetch_option_chain(ticker, exp.isoformat())
    if chain is None:
        return None
    df = chain.calls if opt_type == "Call" else chain.puts
    if df is None or df.empty or "impliedVolatility" not in df:
        return None
    df = df[(df["impliedVolatility"] > _IV_MIN)
            & (df["impliedVolatility"] < _IV_MAX)]
    if df.empty:
        return None
    nearest = df.iloc[(df["strike"] - float(strike)).abs().argsort().iloc[0]]
    return float(nearest["impliedVolatility"])


def _estimate_value(ticker, opt_type, exp: date, strike, contracts, spot,
                    today: date, units: float = 100.0):
    if not spot:
        return None
    k_eff = 100.0 * float(strike) / units      # = strike for 100 shares
    sigma = _nearest_strike_iv(ticker, opt_type, exp, k_eff)
    if sigma is None:
        rv = realized_vol(ticker)
        sigma = rv if rv and math.isfinite(rv) and rv > 0 else None
    if sigma is None:
        return None
    T = max(0.0, (exp - today).days / 365)
    price = bs_price(float(spot), k_eff, T, RISK_FREE, sigma, opt_type)
    return round(-price * units * contracts, 2)


def option_market_value(ticker: str, opt_type: str, expiration_str: str,
                        strike, contracts: int, spot: float | None = None,
                        get_schwab=None, today: date | None = None,
                        root: str | None = None, deliverable: float = 100.0
                        ) -> tuple[float | None, str | None]:
    """``(value, source)`` for a short option position; ``(None, None)``
    when no source can price it. See the module docstring for the order.
    """
    exp = _expiry(expiration_str)
    if exp is None:
        return None, None
    adjusted = (root not in (None, ticker)) or float(deliverable) != 100.0

    if not adjusted:
        v = fetch_option_market_value(ticker, opt_type, expiration_str,
                                      strike, contracts)
        if v is not None:
            return v, "yahoo"

    schwab_client = get_schwab() if get_schwab is not None else None
    if schwab_client is not None:
        try:
            v = _schwab_value(schwab_client, ticker, opt_type, exp, strike,
                              contracts, root=root)
        except Exception as exc:          # never let a quote sink the run
            log.warning("Schwab quote failed for %s: %s", ticker, exc)
            v = None
        if v is not None:
            return v, "schwab"

    try:
        v = _estimate_value(ticker, opt_type, exp, strike, contracts, spot,
                            today or date.today(), float(deliverable))
    except Exception as exc:
        log.warning("Black-Scholes estimate failed for %s: %s", ticker, exc)
        v = None
    if v is not None:
        return v, "estimate"
    return None, None
