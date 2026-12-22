"""Mergers and merger-adjusted options (stocks_shared.corporate_actions).

Fixtures are the real CTRA -> DVN rows from robinhood_ira.csv, trimmed.
"""

from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from stocks_shared.analysis import compute_status, detect_open_positions
from stocks_shared.corporate_actions import (
    adjusted_deliverable,
    deliverable,
    resolve_merger_values,
)
from stocks_shared.parsers.robinhood import parse_all_transactions

RH_HDR = ('"Activity Date","Process Date","Settle Date","Instrument",'
          '"Description","Trans Code","Quantity","Price","Amount"\n')

CTRA_DVN = RH_HDR + (
    '"9/30/2026","9/30/2026","9/30/2026","DVN","Cash Div: R/D 2026-09-15 P/D 2026-09-30 - 840 shares at 0.32","CDIV","","","$268.80"\n'
    '"5/8/2026","5/8/2026","5/8/2026","DVN1","DVN1 12/18/2026 Call $32.00","OCA","12S","",""\n'
    '"5/8/2026","5/8/2026","5/8/2026","CTRA","CTRA 12/18/2026 Call $32.00","OCA","12","",""\n'
    '"5/7/2026","5/7/2026","5/7/2026","CTRA","Coterra Energy\nCUSIP: 127097103","MRGS","1200S","",""\n'
    '"5/7/2026","5/7/2026","5/7/2026","DVN","Devon Energy\nCUSIP: 25179M103","MRGS","840","",""\n'
    '"1/23/2026","1/23/2026","1/26/2026","CTRA","CTRA 12/18/2026 Call $32.00","STO","12","$1.60","$1,919.48"\n'
    '"1/2/2025","1/2/2025","1/3/2025","CTRA","Coterra Energy\nCUSIP: 127097103","Buy","1200","$25.00","($30,000.00)"\n'
)


@pytest.fixture
def parsed(tmp_path):
    p = tmp_path / "rh.csv"
    p.write_text(CTRA_DVN, encoding="utf-8", newline="")
    return parse_all_transactions(str(p))


class TestRobinhoodMerger:
    def test_old_ticker_closes(self, parsed):
        txns, _ = parsed
        ctra = txns["CTRA"]
        assert compute_status(ctra, detect_open_positions(ctra))[0] == "Closed"

    def test_new_ticker_holds_converted_shares(self, parsed):
        txns, _ = parsed
        buys = [r for r in txns["DVN"] if r[1] == "Buy"]
        assert [r[6] for r in buys] == [840.0]

    def test_new_ticker_gets_its_dividends(self, parsed):
        """DVN never trades in this file — only the merger makes it a
        position, and its dividends must still attach."""
        txns, _ = parsed
        assert any(r[1] == "Dividend" for r in txns["DVN"])

    def test_adjusted_call_moves_with_its_premium(self, parsed):
        txns, _ = parsed
        (pos,) = detect_open_positions(txns["DVN"])
        assert pos["contracts"] == 12
        assert pos["premium"] == pytest.approx(1919.48)
        assert pos["root"] == "DVN1"
        assert pos["deliverable"] == 70
        # ...and nets to zero on the old ticker, not left as a gift there.
        ctra_call = [r for r in txns["CTRA"] if r[2] == "Call"]
        assert sum(r[9] for r in ctra_call) == pytest.approx(0)

    def test_no_separate_adjusted_tab(self, parsed):
        txns, _ = parsed
        assert "DVN1" not in txns

    def test_merger_rows_leave_other_transactions(self, parsed):
        _, other = parsed
        assert not [r for r in other if r["Trans Code"] in ("MRGS", "OCA")]

    def test_ambiguous_merger_day_left_alone(self, tmp_path):
        """Two conversions out on one day can't be paired with confidence."""
        text = CTRA_DVN.replace(
            '"5/7/2026","5/7/2026","5/7/2026","DVN","Devon',
            '"5/7/2026","5/7/2026","5/7/2026","XOM","Exxon","MRGS","5S","",""\n'
            '"5/7/2026","5/7/2026","5/7/2026","DVN","Devon')
        p = tmp_path / "rh.csv"
        p.write_text(text, encoding="utf-8", newline="")
        txns, _ = parse_all_transactions(str(p))
        assert not [r for r in txns["CTRA"] if r[10].startswith("Merger")]


class TestResolveMergerValues:
    def test_both_sides_priced_from_new_ticker(self, parsed):
        txns, _ = parsed
        problems = resolve_merger_values(txns, lambda t, d: 44.70)
        assert problems == []
        sell = next(r for r in txns["CTRA"] if r[10].startswith("Merger"))
        buy = next(r for r in txns["DVN"] if r[10].startswith("Merger"))
        assert buy[9] == pytest.approx(-840 * 44.70)
        assert sell[9] == pytest.approx(840 * 44.70)
        assert sell[7] == pytest.approx(0.7 * 44.70)   # per CTRA share

    def test_missing_price_is_reported(self, parsed):
        txns, _ = parsed
        problems = resolve_merger_values(txns, lambda t, d: None)
        assert problems and "DVN" in problems[0]

    def test_price_asked_for_merger_date(self, parsed):
        txns, _ = parsed
        asked = []
        resolve_merger_values(txns, lambda t, d: asked.append((t, d)) or 1.0)
        assert asked == [("DVN", date(2026, 5, 7))], "priced once"


@pytest.mark.parametrize("ratio,units", [(0.70, 70), (1585.2 / 2000, 79), (1.0, 100)])
def test_adjusted_deliverable(ratio, units):
    assert adjusted_deliverable(ratio) == units


@pytest.mark.parametrize("note,units", [
    ("Adjusted from CTRA 12/18/2026 32.00 C (70 DVN/contract)", 70),
    ("79 RKT/contract", 79),
    ("", 100),
    ("Merger: 1200 CTRA -> 840 DVN", 100),
])
def test_deliverable_from_note(note, units):
    assert deliverable(note) == units


class TestLayout:
    def test_standard_formula_unchanged(self):
        from layout import _intrinsic
        assert _intrinsic("Call", 32.0, 100.0, "E17") == "=MAX(0,B5-32.0)*E17*100"

    def test_adjusted_call_intrinsic(self):
        """12 DVN1 calls, 70 shares each, $32 strike: costs $3,200 to
        exercise for 70 shares, so in the money above $45.71/share."""
        from layout import _intrinsic
        assert _intrinsic("Call", 32.0, 70.0, "E17") == "=MAX(0,70*B5-100*32.0)*E17"

    def test_header_names_deliverable(self):
        from layout import _open_call_rows
        call = {"strike": 32.0, "expiration": "12/18/2026", "contracts": 12,
                "deliverable": 70.0}
        assert "70 sh/contract" in _open_call_rows(call)[0][0]


class TestAdjustedPricing:
    def test_skips_yahoo(self, monkeypatch):
        """A strike match in Yahoo's DVN chain is the *standard* contract."""
        import stocks_shared.option_value as ov
        monkeypatch.setattr(ov, "fetch_option_market_value",
                            lambda *a: pytest.fail("Yahoo must be skipped"))
        monkeypatch.setattr(ov, "_schwab_value", lambda *a, **k: -1956.0)
        v = ov.option_market_value("DVN", "Call", "12/18/2026", 32.0, 12,
                                   spot=44.12, get_schwab=lambda: object(),
                                   root="DVN1", deliverable=70)
        assert v == (-1956.0, "schwab")

    def test_schwab_matches_root_not_just_strike(self, monkeypatch):
        import stocks_shared.option_value as ov
        import stocks_shared.schwab_live as sl
        calls = pd.DataFrame([
            {"strike": 32.0, "bid": 12.0, "ask": 12.4, "lastPrice": 12.2,
             "root": "DVN", "deliverable": 100.0},
            {"strike": 32.0, "bid": 0.90, "ask": 2.36, "lastPrice": 1.5,
             "root": "DVN1", "deliverable": 70.0},
        ])
        monkeypatch.setattr(sl, "fetch_option_chain_schwab",
                            lambda c, t, e: SimpleNamespace(calls=calls, puts=calls[0:0]))
        v = ov._schwab_value(object(), "DVN", "Call", date(2026, 12, 18), 32.0,
                             12, root="DVN1")
        assert v == pytest.approx(-1.63 * 100 * 12)

    def test_estimate_scales_by_deliverable(self, monkeypatch):
        import stocks_shared.option_value as ov
        monkeypatch.setattr(ov, "_nearest_strike_iv", lambda *a: 0.30)
        std = ov._estimate_value("DVN", "Call", date(2026, 12, 18), 45.714286,
                                 1, 44.12, date(2026, 11, 4), 100.0)
        adj = ov._estimate_value("DVN", "Call", date(2026, 12, 18), 32.0,
                                 1, 44.12, date(2026, 11, 4), 70.0)
        # 70 shares at an effective $45.71 strike == 0.7 of a standard one.
        assert adj == pytest.approx(0.7 * std, rel=1e-3)


def test_repeated_rows_scale_linearly(tmp_path):
    """Merge verification parses rows next to a copy of themselves; the
    merger output must double with them, not vanish as 'ambiguous'."""
    body = CTRA_DVN[len(RH_HDR):]
    once, twice = tmp_path / "1.csv", tmp_path / "2.csv"
    once.write_text(CTRA_DVN, encoding="utf-8", newline="")
    twice.write_text(RH_HDR + body + body, encoding="utf-8", newline="")
    t1, _ = parse_all_transactions(str(once))
    t2, _ = parse_all_transactions(str(twice))
    for tk in ("CTRA", "DVN"):
        assert len(t2[tk]) == 2 * len(t1[tk]), tk


# ── Schwab ────────────────────────────────────────────────────────────────
# The real Planet 13 rows from schwab556.csv: bought as PLNHF, renamed PLNH
# in 2023, merged into Vireo (VREOF) in 2026.

SCHWAB_HDR = ('"Date","Action","Symbol","Description","Quantity","Price",'
              '"Fees & Comm","Amount"\n')
P13_OUT = '"12/16/2026","Stock Merger","72707C108","PLANET 13 HLDGS INC NXXXMANDATORY MERGER EFF: 12/15/26","-5,000","","",""\n'
P13_NEW = (
    '"12/18/2026 as of 12/17/2026","Cash In Lieu","VREOF","VIREO GROWTH INC F","","","","$6.31"\n'
    '"12/17/2026","Journal","VREOF","VIREO GROWTH INC F","-76","","",""\n'
    '"12/17/2026","Journal","VREOF","VIREO GROWTH INC F","76","","",""\n'
    '"12/16/2026","Stock Merger","VREOF","VIREO GROWTH INC F","76","","",""\n'
    + P13_OUT)
P13_OLD = (
    '"01/19/2024","Journal","PLNH","PLANET 13 HOLDINGS INC N","-5,000","","",""\n'
    '"01/19/2024","Journal","PLNH","PLANET 13 HOLDINGS INC N","5,000","","",""\n'
    '"09/18/2023","Stock Merger","PLNH","PLANET 13 HOLDINGS INC N","5,000","","",""\n'
    '"09/18/2023","Stock Merger","72706K101","PLANET 13 HOLDINGS INC F","-5,000","","",""\n'
    '"06/15/2022","Journal","PLNHF","PLANET 13 HOLDINGS INC F","-5,000","","",""\n'
    '"06/15/2022","Journal","PLNHF","PLANET 13 HOLDINGS INC F","5,000","","",""\n'
    '"12/31/2021","Buy","PLNHF","","5,000","$2.98","$6.95","-$14,906.95"\n')


def _schwab(tmp_path, body, name="s.csv"):
    from stocks_shared.parsers.schwab import parse_all_transactions as parse
    p = tmp_path / name
    p.write_text(SCHWAB_HDR + body, encoding="utf-8", newline="")
    return parse(str(p))


class TestSchwabMerger:
    def test_old_position_closes_with_original_cost(self, tmp_path):
        txns, other = _schwab(tmp_path, P13_NEW + P13_OLD)
        assert set(txns) == {"PLNH", "VREOF"} and other == []
        resolve_merger_values(txns, lambda t, d: 6.50)
        assert compute_status(txns["PLNH"], [])[0] == "Closed"
        # Cost, 76 VREOF at market, and the fractional share's cash.
        assert sum(r[9] for r in txns["PLNH"] if r[9] != "") == pytest.approx(
            -14906.95 + 76 * 6.50 + 6.31)

    def test_new_position_opens_at_market(self, tmp_path):
        txns, _ = _schwab(tmp_path, P13_NEW + P13_OLD)
        asked = []
        resolve_merger_values(txns, lambda t, d: asked.append((t, d)) or 6.50)
        assert asked == [("VREOF", date(2026, 12, 16))]
        (buy,) = [r for r in txns["VREOF"] if r[9] != ""]
        assert (buy[1], buy[6], buy[9]) == ("Buy", 76.0, -494.0)
        assert compute_status(txns["VREOF"], [])[0] == "Consistent"

    def test_rename_keeps_position_open(self, tmp_path):
        txns, _ = _schwab(tmp_path, P13_OLD)
        assert set(txns) == {"PLNH"}
        assert compute_status(txns["PLNH"], [])[0] == "Consistent"
        assert not [r for r in txns["PLNH"] if r[1] == "Sell"]

    def test_unknown_cusip_left_in_other(self, tmp_path):
        """The export alone never names PLNH, so nothing can be paired."""
        txns, other = _schwab(tmp_path, P13_NEW)
        assert txns == {}
        assert len(other) == 5

    def test_ambiguous_name_left_alone(self, tmp_path):
        extra = '"01/02/2024","Buy","PLNX","PLANET 13 HOLDINGS INC PFD","1","$1","","-$1"\n'
        txns, _ = _schwab(tmp_path, P13_NEW + extra + P13_OLD)
        assert "VREOF" not in txns

    def test_same_day_sale_of_new_shares(self, tmp_path):
        sale = '"12/16/2026","Sell","VREOF","VIREO GROWTH INC F","76","$6.50","","$494.00"\n'
        txns, _ = _schwab(tmp_path, sale + P13_NEW + P13_OLD)
        assert compute_status(txns["VREOF"], [])[0] == "Closed"

    def test_merging_the_export_verifies(self, tmp_path):
        from stocks_shared.csv_merge import merge_csv
        old, new = tmp_path / "old.csv", tmp_path / "new.csv"
        old.write_text(SCHWAB_HDR + P13_OLD, encoding="utf-8", newline="")
        new.write_text(SCHWAB_HDR + P13_NEW, encoding="utf-8", newline="")
        res = merge_csv(old, new, "schwab")
        assert len(res.added) == 5


def test_linked_account_journal_nets_out(tmp_path):
    """Shares moved to a sec-lending account whose export is merged into
    the same CSV: both sides are kept and the holding is unchanged."""
    from setup_tab import _held_shares
    from stocks_shared.csv_merge import merge_csv
    from stocks_shared.parsers.schwab import parse_all_transactions as parse
    row = '"12/21/2026","Journaled Shares","FLNC","FLUENCE","%s2,000","$6.555","",""\n'
    buy = '"03/11/2025","Buy","FLNC","FLUENCE","2,000","$14.00","","-$28000.00"\n'
    main, lending = tmp_path / "main.csv", tmp_path / "lending.csv"
    main.write_text(SCHWAB_HDR + row % "-" + buy, encoding="utf-8", newline="")
    lending.write_text(SCHWAB_HDR + row % "", encoding="utf-8", newline="")
    main.write_text(merge_csv(main, lending, "schwab").text,
                    encoding="utf-8", newline="")
    flnc = parse(str(main))[0]["FLNC"]
    assert sorted(r[6] for r in flnc if r[1] == "Journaled Shares") == [-2000, 2000]
    assert _held_shares(flnc) == 2000
    # Re-merging the same export adds nothing.
    assert merge_csv(main, lending, "schwab").added == []


class TestExpiredStillOpen:
    STO = ["03/21/2023", "Sell to Open", "Put", "USB 04/21/2023 35.00 P",
           35.0, "04/21/2023", 1.0, 1.2, "", 119.34, ""]

    def status(self, today):
        return compute_status([self.STO], detect_open_positions([self.STO]),
                              today=today)

    def test_long_expired_option_is_inconsistent(self):
        status, issues = self.status(date(2026, 12, 21))
        assert status == "Inconsistent"
        assert "USB 04/21/2023 35.00 P" in issues[0]

    def test_recently_expired_option_waits_for_export(self):
        assert self.status(date(2023, 4, 28))[0] == "Consistent"
        assert self.status(date(2023, 4, 29))[0] == "Inconsistent"
