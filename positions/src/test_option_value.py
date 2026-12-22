"""Tests for stocks_shared.option_value — Yahoo → Schwab → estimate."""

from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

import stocks_shared.option_value as ov

TODAY = date(2026, 11, 4)


def _chain(rows):
    cols = ["strike", "bid", "ask", "lastPrice", "impliedVolatility"]
    df = pd.DataFrame(rows, columns=cols)
    return SimpleNamespace(calls=df, puts=df.iloc[0:0])


# Yahoo's real EVER Jun-2027 chain shape: no $35 strike.
YAHOO_NO_35 = _chain([
    (25.0, 8.5, 9.4, 8.77, 0.62),
    (30.0, 4.4, 7.6, 5.19, 0.58),
])


@pytest.fixture
def no_yahoo_quote(monkeypatch):
    monkeypatch.setattr(ov, "fetch_option_market_value", lambda *a: None)
    monkeypatch.setattr(ov, "fetch_option_chain", lambda t, e: YAHOO_NO_35)
    monkeypatch.setattr(ov, "realized_vol", lambda t: 0.40)


def value(**kw):
    args = dict(ticker="EVER", opt_type="Call", expiration_str="06/17/2027",
                strike=35.0, contracts=10, spot=30.6, today=TODAY)
    args.update(kw)
    return ov.option_market_value(**args)


def test_yahoo_quote_wins(monkeypatch):
    monkeypatch.setattr(ov, "fetch_option_market_value", lambda *a: -4100.0)
    called = []
    v = value(get_schwab=lambda: called.append(1))
    assert v == (-4100.0, "yahoo")
    assert called == [], "Schwab must not be touched when Yahoo answers"


def test_schwab_fills_yahoo_gap(no_yahoo_quote, monkeypatch):
    monkeypatch.setattr(ov, "_schwab_value", lambda *a, **k: -4350.0)
    assert value(get_schwab=lambda: object()) == (-4350.0, "schwab")


def test_no_schwab_client_falls_to_estimate(no_yahoo_quote):
    v, source = value(get_schwab=lambda: None)
    assert source == "estimate"
    assert v < 0, "short position is a liability"


def test_schwab_error_falls_to_estimate(no_yahoo_quote, monkeypatch):
    def boom(*a):
        raise RuntimeError("401")
    monkeypatch.setattr(ov, "_schwab_value", boom)
    assert value(get_schwab=lambda: object())[1] == "estimate"


def test_estimate_uses_nearest_strike_iv(no_yahoo_quote, monkeypatch):
    seen = {}
    real = ov.bs_price

    def spy(S, K, T, r, sigma, t):
        seen["sigma"] = sigma
        return real(S, K, T, r, sigma, t)
    monkeypatch.setattr(ov, "bs_price", spy)
    value()
    assert seen["sigma"] == 0.58, "IV of the $30 strike, nearest to $35"


def test_estimate_falls_back_to_realized_vol(no_yahoo_quote, monkeypatch):
    junk = _chain([(30.0, 0, 0, 0, 0.00001)])     # Yahoo's bogus IV
    monkeypatch.setattr(ov, "fetch_option_chain", lambda t, e: junk)
    seen = {}
    monkeypatch.setattr(ov, "bs_price",
                        lambda S, K, T, r, sigma, t: seen.setdefault("s", sigma) or 1.0)
    value()
    assert seen["s"] == 0.40


def test_estimate_scale(no_yahoo_quote):
    """10 contracts × 100 shares; a 7-month OTM call at 58% vol is a few $."""
    v, _ = value()
    assert -8000 < v < -2000


def test_nothing_available(no_yahoo_quote):
    assert value(spot=None) == (None, None)


def test_bad_expiration():
    assert value(expiration_str="") == (None, None)
