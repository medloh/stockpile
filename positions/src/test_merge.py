"""Tests for the brokerage-CSV merge engine (stocks_shared.csv_merge)."""

import csv
import io

import pytest

from stocks_shared.csv_merge import (
    MergeError,
    detect_brokerage,
    get_spec,
    merge_csv,
    read_file,
    render,
)

# ── Fixtures in each brokerage's real dialect ─────────────────────────────

FID_HDR = ("Run Date,Action,Symbol,Description,Type,Price ($),Quantity,"
           "Commission ($),Fees ($),Accrued Interest ($),Amount ($),"
           "Cash Balance ($),Settlement Date")

# The two rows already in fidelity_522.csv before today's merge, plus the
# Fidelity export's blank lead-in and disclaimer footer.
FID_EXISTING = f"""

{FID_HDR}
12/01/2025,YOU BOUGHT UBER TECHNOLOGIES INC COM (UBER) (Cash),UBER,UBER TECHNOLOGIES INC COM,Cash,86.24,230,"","","","-19835.89",645.89,12/02/2025
"""

FID_INCOMING = f"""

{FID_HDR}
08/07/2026,YOU BOUGHT UBER TECHNOLOGIES INC COM (UBER) (Cash),UBER,UBER TECHNOLOGIES INC COM,Cash,74.14,20,"","","","-1482.7",Processing,08/10/2026
12/01/2025,YOU BOUGHT UBER TECHNOLOGIES INC COM (UBER) (Cash),UBER,UBER TECHNOLOGIES INC COM,Cash,86.24,230,"","","","-19835.89",645.89,12/02/2025

"The data and information in this spreadsheet is provided to you solely for your use and is not for distribution."
Date downloaded 08/07/2026 10:16 am
"""

# Same trade as the 08/07 row above, but settled: Cash Balance and
# Settlement Date have filled in. Must replace, not duplicate.
FID_SETTLED = f"""

{FID_HDR}
08/07/2026,YOU BOUGHT UBER TECHNOLOGIES INC COM (UBER) (Cash),UBER,UBER TECHNOLOGIES INC COM,Cash,74.14,20,"","","","-1482.7",20903.12,08/10/2026
"""

SCHWAB_HDR = '"Date","Action","Symbol","Description","Quantity","Price","Fees & Comm","Amount"'

SCHWAB_EXISTING = (
    SCHWAB_HDR + "\r\n"
    '"12/19/2022 as of 12/16/2022","Buy","GOOGL","ALPHABET INC. CLASS A","100","$95.00","","-$9500.00"\r\n'
)
SCHWAB_INCOMING = (
    SCHWAB_HDR + "\r\n"
    '"08/05/2026","Sell","GOOGL","ALPHABET INC CLASS A","100","$371.33","$0.78","$37132.22"\r\n'
    '"12/19/2022 as of 12/16/2022","Buy","GOOGL","ALPHABET INC. CLASS A","100","$95.00","","-$9500.00"\r\n'
)

RH_HDR = ('"Activity Date","Process Date","Settle Date","Instrument",'
          '"Description","Trans Code","Quantity","Price","Amount"')

# Robinhood wraps the stock Description across embedded newlines.
RH_EXISTING = (
    RH_HDR + "\n"
    '"3/24/2025","3/24/2025","3/25/2025","GOOGL","Alphabet Class A\nCommon Stock","Buy","100","$167.27","($16727.23)"\n'
)
RH_INCOMING = (
    RH_HDR + "\n"
    '"6/15/2026","6/15/2026","6/15/2026","GOOGL","Cash Div: R/D 2026-06-08","CDIV","","","$44.00"\n'
    '"3/24/2025","3/24/2025","3/25/2025","GOOGL","Alphabet Class A\nCommon Stock","Buy","100","$167.27","($16727.23)"\n'
)


def write(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8", newline="")
    return p


# ── Core merge behavior ───────────────────────────────────────────────────

class TestMergeBasics:
    def test_appends_new_rows_newest_first(self, tmp_path):
        old = write(tmp_path, "old.csv", FID_EXISTING)
        new = write(tmp_path, "new.csv", FID_INCOMING)
        r = merge_csv(old, new, "fidelity")

        assert len(r.added) == 1
        assert len(r.unchanged) == 1
        assert not r.replaced and not r.existing_only
        assert r.total_rows == 2

        rows = list(csv.reader(io.StringIO(r.text)))
        data = [x for x in rows if x and x[0].startswith(("08/", "12/"))]
        assert data[0][0] == "08/07/2026", "newest row must sort first"
        assert data[1][0] == "12/01/2025"

    def test_full_overlap_is_a_noop(self, tmp_path):
        """Re-merging an export already merged adds nothing.

        This is the state input/fid2522.csv is in after today's hand merge.
        """
        old = write(tmp_path, "old.csv", FID_INCOMING)
        new = write(tmp_path, "new.csv", FID_INCOMING)
        r = merge_csv(old, new, "fidelity")
        assert not r.added and not r.replaced and not r.existing_only
        assert len(r.unchanged) == 2

    def test_disclaimer_and_blank_lines_dropped(self, tmp_path):
        old = write(tmp_path, "old.csv", FID_EXISTING)
        new = write(tmp_path, "new.csv", FID_INCOMING)
        r = merge_csv(old, new, "fidelity")
        assert "not for distribution" not in r.text
        assert "Date downloaded" not in r.text

    def test_preamble_preserved(self, tmp_path):
        old = write(tmp_path, "old.csv", FID_EXISTING)
        new = write(tmp_path, "new.csv", FID_INCOMING)
        r = merge_csv(old, new, "fidelity")
        assert r.text.startswith("\n\nRun Date,"), "Fidelity's blank lead-in"

    def test_rows_only_in_existing_survive(self, tmp_path):
        """Hand-backfilled history (schwab444.csv) must never be dropped."""
        old = write(tmp_path, "old.csv", SCHWAB_EXISTING)
        new = write(
            tmp_path, "new.csv",
            SCHWAB_HDR + "\r\n"
            '"08/05/2026","Sell","GOOGL","ALPHABET INC CLASS A","100","$371.33","$0.78","$37132.22"\r\n')
        r = merge_csv(old, new, "schwab")
        assert len(r.added) == 1
        assert len(r.existing_only) == 1
        assert "-$9500.00" in r.text


class TestVolatileColumns:
    def test_settled_row_replaces_processing(self, tmp_path):
        """The Processing → settled-balance case, the reason for identity keys."""
        old = write(tmp_path, "old.csv", FID_INCOMING)
        new = write(tmp_path, "new.csv", FID_SETTLED)
        r = merge_csv(old, new, "fidelity")

        assert len(r.replaced) == 1
        before, after = r.replaced[0]
        assert before[11] == "Processing"
        assert after[11] == "20903.12"
        assert not r.added

        assert r.text.count("74.14") == 1, "must not duplicate the trade"
        assert "Processing" not in r.text

    def test_identity_ignores_volatile_columns(self):
        spec = get_spec("fidelity")
        assert "Cash Balance ($)" in spec.volatile_cols
        assert "Cash Balance ($)" not in spec.identity_cols

    def test_reformatted_number_is_not_a_change(self, tmp_path):
        """16.30 -> 16.3 is the same balance, not an update."""
        row = ('08/07/2026,YOU BOUGHT UBER TECHNOLOGIES INC COM (UBER) (Cash),'
               'UBER,UBER TECHNOLOGIES INC COM,Cash,74.14,20,"","","",'
               '"-1482.7",{bal},08/10/2026')
        old = write(tmp_path, "old.csv",
                    f"\n\n{FID_HDR}\n{row.format(bal='16.30')}\n")
        new = write(tmp_path, "new.csv",
                    f"\n\n{FID_HDR}\n{row.format(bal='16.3')}\n")
        r = merge_csv(old, new, "fidelity")
        assert not r.replaced and not r.added
        assert len(r.unchanged) == 1

    def test_respelled_identity_is_not_a_new_row(self, tmp_path):
        """-1482.70 and -1482.7 are the same trade, not two of them."""
        row = ('08/07/2026,YOU BOUGHT UBER TECHNOLOGIES INC COM (UBER) (Cash),'
               'UBER,UBER TECHNOLOGIES INC COM,Cash,74.14,20,"","","",'
               '"{amt}",100.00,08/10/2026')
        old = write(tmp_path, "old.csv",
                    f"\n\n{FID_HDR}\n{row.format(amt='-1482.70')}\n")
        new = write(tmp_path, "new.csv",
                    f"\n\n{FID_HDR}\n{row.format(amt='-1482.7')}\n")
        r = merge_csv(old, new, "fidelity")
        assert not r.added, "respelled amount must not look like a new trade"
        assert r.total_rows == 1


class TestNorm:
    @pytest.mark.parametrize("a,b", [
        ("16.30", "16.3"),
        ("$1,234.50", "1234.5"),
        ("(1234.50)", "-1234.50"),
        ("  100  ", "100.0"),
        ("($16,727.23)", "-16727.23"),
    ])
    def test_numerically_equal(self, a, b):
        from stocks_shared.csv_merge import norm
        assert norm(a) == norm(b)

    @pytest.mark.parametrize("a,b", [
        ("16.30", "16.31"),
        ("100", "-100"),
        ("UBER", "UBER "),          # equal after strip
        ("-UBER270617C100", "-UBER270617C100"),
    ])
    def test_non_numeric_and_distinct(self, a, b):
        from stocks_shared.csv_merge import norm
        if a.strip() == b.strip():
            assert norm(a) == norm(b)
        else:
            assert norm(a) != norm(b)


class TestDuplicateTrades:
    def test_two_identical_trades_same_day_both_kept(self, tmp_path):
        """Genuinely repeated trades are not duplicates of each other."""
        dup = (
            '08/07/2026,YOU BOUGHT UBER TECHNOLOGIES INC COM (UBER) (Cash),UBER,'
            'UBER TECHNOLOGIES INC COM,Cash,74.14,20,"","","","-1482.7",100.00,08/10/2026'
        )
        both = f"\n\n{FID_HDR}\n{dup}\n{dup}\n"
        old = write(tmp_path, "old.csv", both)
        new = write(tmp_path, "new.csv", both)
        r = merge_csv(old, new, "fidelity")
        assert len(r.unchanged) == 2
        assert r.total_rows == 2, "both copies survive; neither is dropped"


class TestDialects:
    def test_schwab_crlf_and_quote_all_preserved(self, tmp_path):
        old = write(tmp_path, "old.csv", SCHWAB_EXISTING)
        new = write(tmp_path, "new.csv", SCHWAB_INCOMING)
        r = merge_csv(old, new, "schwab")
        assert "\r\n" in r.text
        assert r.text.startswith('"Date","Action"')

    def test_schwab_as_of_date_matches_verbatim(self, tmp_path):
        old = write(tmp_path, "old.csv", SCHWAB_EXISTING)
        new = write(tmp_path, "new.csv", SCHWAB_INCOMING)
        r = merge_csv(old, new, "schwab")
        assert len(r.unchanged) == 1, "'as of' row must match itself"
        assert len(r.added) == 1

    def test_robinhood_embedded_newlines_round_trip(self, tmp_path):
        old = write(tmp_path, "old.csv", RH_EXISTING)
        new = write(tmp_path, "new.csv", RH_INCOMING)
        r = merge_csv(old, new, "robinhood")
        assert len(r.added) == 1
        assert len(r.unchanged) == 1
        rows = list(csv.reader(io.StringIO(r.text)))
        stock = [x for x in rows if len(x) > 5 and x[5] == "Buy"][0]
        assert stock[4] == "Alphabet Class A\nCommon Stock"

    def test_fidelity_quote_minimal(self, tmp_path):
        old = write(tmp_path, "old.csv", FID_EXISTING)
        new = write(tmp_path, "new.csv", FID_INCOMING)
        r = merge_csv(old, new, "fidelity")
        assert not r.text.lstrip().startswith('"Run Date"')


class TestVerification:
    def test_transaction_counts_reported(self, tmp_path):
        old = write(tmp_path, "old.csv", FID_EXISTING)
        new = write(tmp_path, "new.csv", FID_INCOMING)
        r = merge_csv(old, new, "fidelity")
        assert r.txn_before == 1
        assert r.txn_after == 2

    def test_dropped_row_is_caught(self, tmp_path, monkeypatch):
        """Corrupt the render step; verification must refuse the merge."""
        import stocks_shared.csv_merge as cm

        real_render = cm.render
        monkeypatch.setattr(
            cm, "render", lambda pf, rows: real_render(pf, rows[:-1]))

        old = write(tmp_path, "old.csv", FID_EXISTING)
        new = write(tmp_path, "new.csv", FID_INCOMING)
        with pytest.raises(MergeError, match="failed parser verification"):
            merge_csv(old, new, "fidelity")

    def test_duplicated_transaction_is_caught(self, tmp_path, monkeypatch):
        """The failure that matters: a trade written twice.

        A set-based check would miss this — the copies collapse. Counting
        is what makes it visible.
        """
        import stocks_shared.csv_merge as cm

        real_render = cm.render
        monkeypatch.setattr(
            cm, "render", lambda pf, rows: real_render(pf, rows + rows[:1]))

        old = write(tmp_path, "old.csv", FID_EXISTING)
        new = write(tmp_path, "new.csv", FID_INCOMING)
        with pytest.raises(MergeError, match="duplicated or invented"):
            merge_csv(old, new, "fidelity")

    def test_verify_can_be_skipped(self, tmp_path, monkeypatch):
        import stocks_shared.csv_merge as cm

        real_render = cm.render
        monkeypatch.setattr(
            cm, "render", lambda pf, rows: real_render(pf, rows[:-1]))
        old = write(tmp_path, "old.csv", FID_EXISTING)
        new = write(tmp_path, "new.csv", FID_INCOMING)
        merge_csv(old, new, "fidelity", verify=False)  # no raise

    def test_dividend_for_untraded_ticker_is_not_a_false_duplicate(
            self, tmp_path):
        """A monthly export's dividend row, for a ticker it never trades.

        Every parser decides a row's ticker in two passes: pass 1 finds
        the symbols that *trade*, pass 2 attaches dividends only to those.
        So a one-month export carrying a GOOGL dividend but no GOOGL trade
        yields no GOOGL transactions at all when parsed on its own — the
        dividend lands in ``other_rows`` and counts zero.

        Verification used to compare that isolated 0 against the merged
        file's 1 (where the 2022 buy makes GOOGL a position) and refuse
        the merge as having invented a transaction. Dividends for tickers
        not traded that month are routine, so this blocked ordinary
        merges. The counts are now taken in the merged file's context.
        """
        new = write(tmp_path, "new.csv", (
            SCHWAB_HDR + "\r\n"
            '"08/28/2026","Qualified Dividend","GOOGL",'
            '"ALPHABET INC CLASS A","","","","$96.00"\r\n'
        ))
        old = write(tmp_path, "old.csv", SCHWAB_EXISTING)

        r = merge_csv(old, new, "schwab")          # must not raise
        assert len(r.added) == 1
        assert r.txn_after == r.txn_before + 1

    def test_untraded_ticker_dividend_still_dedupes(self, tmp_path):
        """The same row already present — added once, not twice.

        The context fix must not buy its way out of the false positive by
        going blind to real duplication in the same shape.
        """
        div = ('"08/28/2026","Qualified Dividend","GOOGL",'
               '"ALPHABET INC CLASS A","","","","$96.00"\r\n')
        old = write(tmp_path, "old.csv", SCHWAB_EXISTING + div)
        new = write(tmp_path, "new.csv", SCHWAB_HDR + "\r\n" + div)

        r = merge_csv(old, new, "schwab")
        assert r.added == []
        assert len(r.unchanged) == 1
        assert r.txn_after == r.txn_before


class TestGuards:
    def test_header_mismatch_rejected(self, tmp_path):
        old = write(tmp_path, "old.csv", FID_EXISTING)
        new = write(tmp_path, "new.csv", SCHWAB_INCOMING)
        with pytest.raises(MergeError):
            merge_csv(old, new, "fidelity")

    def test_unknown_brokerage(self, tmp_path):
        old = write(tmp_path, "old.csv", FID_EXISTING)
        with pytest.raises(MergeError, match="No merge spec"):
            merge_csv(old, old, "etrade")

    def test_missing_header_row(self, tmp_path):
        bad = write(tmp_path, "bad.csv", "some,other,file\n1,2,3\n")
        with pytest.raises(MergeError, match="header row"):
            read_file(bad, get_spec("fidelity"))


class TestDetectBrokerage:
    @pytest.mark.parametrize("text,expected", [
        (FID_EXISTING, "fidelity"),
        (SCHWAB_EXISTING, "schwab"),
        (RH_EXISTING, "robinhood"),
        ('"Trade Date" ,"Settlement Date" ,"Account"\n', "merrill"),
    ])
    def test_detects_from_header(self, tmp_path, text, expected):
        p = write(tmp_path, "x.csv", text)
        assert detect_brokerage(p) == expected

    def test_unknown_returns_none(self, tmp_path):
        p = write(tmp_path, "x.csv", "a,b,c\n1,2,3\n")
        assert detect_brokerage(p) is None


# ── Merrill: classic layout vs. the newer settlement-date export ──────────

MER_HDR = ('"Trade Date" ,"Settlement Date" ,"Account" ,"Description" ,"Type" '
           ',"Symbol/ CUSIP" ,"Quantity" ,"Price" ,"Amount" ," "')
MER_BOILER = (" CLIENT ENTERED. ML ACTED AS AGENT. ORDERS MAY BE ROUTED TO A "
              "MERRILL LYNCH AFFILIATE")

# Classic export, carrying a stock buy plus an option open that were still
# pending on the day it was taken — the state merrill.csv was in.
MER_CLASSIC = (
    MER_HDR + "\n"
    '"07/13/2026" ,"07/14/2026 Pending" ,"IRA-Edge 6B1-50X02" ,"Purchase  UBER TECHNOLOGIES INC" ,"" ,"UBER" ,"15" ,"$74.75" ,"-$1,121.32" ,""\n'
    '"07/13/2026" ,"07/14/2026 Pending" ,"IRA-Edge 6B1-50X02" ,"Sell CALL ETSY 00090 ETSY INC SHS EXP 01-21-28" ,"" ,"ETSY#A2128D900000" ,"-1" ,"$19.73" ,"$1,972.31" ,""\n'
    '"06/15/2026" ,"06/15/2026" ,"IRA-Edge 6B1-50X02" ,"Dividend ALPHABET INC SHS CL A HOLDING 100.0000 PAY DATE 06/15/2026" ,"" ,"GOOGL" ,"" ,"" ,"$22.00" ,""\n'
    '"05/01/2026" ,"05/04/2026" ,"IRA-Edge 6B1-50X02" ,"Purchase  ALPHABET INC SHS CL A' + MER_BOILER + '" ,"" ,"GOOGL" ,"100" ,"$150.00" ,"-$15,000.00" ,""\n'
)

MER_SETTLEMENT = (
    '"Exported on: 10/25/2026 11:39 AM ET"\r\n\r\n'
    '"Selected account(s): IRA-Edge 6B1-50X02"\r\n\r\n'
    '"Settlement date","Description","Type","Symbol/ CUSIP","Quantity","Price","Amount"\r\n'
    '"09/14/2026","Dividend ALPHABET INC SHS CL A HOLDING 100.0000 PAY DATE 09/14/2026","Dividends/ Interest","GOOGL","--","--","+$22.00"\r\n'
    '"07/14/2026","Purchase UBER TECHNOLOGIES INC' + MER_BOILER + '","Trades/ Securities","UBER","15","$74.76","-$1,121.33"\r\n'
    '"07/14/2026","Option Sale CALL ETSY 00090 ETSY INC SHS EXP 01-21-28 ETSY JAN 90.00000' + MER_BOILER + '","Trades/ Securities","ETSY#A2128D900000","-1","$19.73","+$1,972.31"\r\n'
    '"Total Jul 2026 - Oct 2026","","","","","","+$872.98"\r\n'
)


class TestMerrillSettlementLayout:
    def test_detected_as_merrill(self, tmp_path):
        assert detect_brokerage(write(tmp_path, "m.csv", MER_SETTLEMENT)) == "merrill"

    def test_rewritten_into_classic_columns(self):
        from stocks_shared.parsers.merrill import read_settlement_layout
        header, rows = read_settlement_layout(MER_SETTLEMENT)
        assert [h.strip() for h in header][:3] == ["Trade Date", "Settlement Date", "Account"]
        div, uber, etsy = rows                     # "Total ..." footer dropped
        assert div[0] == div[1] == "09/14/2026", "dividends post on settlement"
        assert div[6] == div[7] == "", '"--" becomes blank'
        assert div[8] == "$22.00", 'leading "+" stripped'
        assert uber[0] == "07/13/2026", "trade date = one trading day earlier"
        assert uber[2] == "IRA-Edge 6B1-50X02", "account from the preamble"

    @pytest.mark.parametrize("settle,desc,trade", [
        ("07/14/2026", "Purchase UBER", "07/13/2026"),
        ("07/13/2026", "Option Sale CALL X", "07/10/2026"),    # over a weekend
        ("07/06/2026", "Purchase UBER", "07/02/2026"),         # Jul 3 observed
        ("04/06/2026", "Option Purchase PUT X", "04/02/2026"), # Good Friday
        ("03/01/2024", "Purchase UBER", "02/28/2024"),         # T+2 era equity
        ("03/01/2024", "Option Sale CALL X", "02/29/2024"),    # options T+1
        ("07/14/2026", "Sale-Option Assigned UBER", "07/14/2026"),
        ("07/14/2026", "Option Expired CALL X", "07/14/2026"),
    ])
    def test_trade_date_inference(self, settle, desc, trade):
        from stocks_shared.parsers.merrill import _infer_trade_date
        assert _infer_trade_date(settle, desc) == trade

    def test_parser_reads_settlement_layout(self, tmp_path):
        from stocks_shared.parsers.merrill import parse_all_transactions
        txns, _ = parse_all_transactions(write(tmp_path, "m.csv", MER_SETTLEMENT))
        assert txns["UBER"][0][:2] == ["07/13/2026", "Buy"]
        assert txns["ETSY"][0][1] == "Sell to Open"

    def test_merge_supersedes_pending_rows(self, tmp_path):
        """The settled export replaces pending rows instead of doubling them."""
        old = write(tmp_path, "old.csv", MER_CLASSIC)
        new = write(tmp_path, "new.csv", MER_SETTLEMENT)
        r = merge_csv(old, new, "merrill")

        assert len(r.superseded) == 2
        assert len(r.added) == 3
        assert len(r.existing_only) == 2, "older settled history kept"
        assert "Pending" not in r.text
        # 2 GOOGL rows + UBER + ETSY before; one more GOOGL dividend after.
        assert (r.txn_before, r.txn_after) == (4, 5)

    def test_pending_outside_export_range_kept(self, tmp_path):
        """An export that does not reach the pending date proves nothing."""
        old = write(tmp_path, "old.csv", MER_CLASSIC)
        new = write(tmp_path, "new.csv", MER_SETTLEMENT.replace(
            '"07/14/2026"', '"09/15/2026"'))
        r = merge_csv(old, new, "merrill")
        assert r.superseded == []

    def test_self_merge_is_a_noop(self, tmp_path):
        """Pending rows repeated verbatim are not dropped and re-added."""
        old = write(tmp_path, "old.csv", MER_CLASSIC)
        r = merge_csv(old, old, "merrill")
        assert not r.added and not r.superseded and not r.replaced

    def test_pending_rows_in_settlement_layout(self, tmp_path):
        """'Pending 12/07/2026' rows are kept, not dropped as a footer."""
        from stocks_shared.parsers.merrill import (
            parse_all_transactions, read_settlement_layout)
        text = MER_SETTLEMENT.replace(
            '"Total Jul', '"Pending 07/16/2026","Buy UBER TECHNOLOGIES INC",'
            '"Trades/ Securities","UBER","20","$65.52","-$1,310.40"\r\n'
            '"Pending 07/15/2026","Option Purchase CALL ETSY 00090 ETSY INC '
            'SHS EXP 01-21-28","Trades/ Securities","ETSY#A2128D900000","1",'
            '"$3.70","-$370.65"\r\n"Total Jul')
        _, rows = read_settlement_layout(text)
        pend = [r for r in rows if "Pending" in r[1]]
        assert [r[1] for r in pend] == ["07/16/2026 Pending",
                                        "07/15/2026 Pending"]
        assert pend[0][0] == "07/15/2026", "trade date from the pending date"

        txns, _ = parse_all_transactions(write(tmp_path, "m.csv", text))
        assert ["07/15/2026", "Buy"] in [t[:2] for t in txns["UBER"]]
        assert "Buy to Close" in [t[1] for t in txns["ETSY"]]

        # And the merge carries them into the classic file.
        old = write(tmp_path, "old.csv", MER_CLASSIC)
        r = merge_csv(old, write(tmp_path, "new.csv", text), "merrill")
        assert "07/16/2026 Pending" in r.text

    def test_reexport_after_merge_is_a_noop(self, tmp_path):
        old = write(tmp_path, "old.csv", MER_CLASSIC)
        new = write(tmp_path, "new.csv", MER_SETTLEMENT)
        merged = write(tmp_path, "merged.csv", merge_csv(old, new, "merrill").text)
        r = merge_csv(merged, new, "merrill")
        assert not r.added and not r.replaced and not r.superseded


# ── Routing signal ────────────────────────────────────────────────────────

class TestFileSymbols:
    @pytest.mark.parametrize("raw,ticker", [
        ("UBER", "UBER"),
        ("-UBER260618C120", "UBER"),            # Fidelity option
        ("AAPL 07/23/2021 144.00 P", "AAPL"),   # Schwab option
        ("BAC#A1626D350000", "BAC"),            # Merrill option
        ("BRK.B", "BRK.B"),
        ("SPAXX", None),                        # sweep fund
        ("TFDXX", None),
        ("674599CY9", None),                    # CUSIP
        ("", None),
    ])
    def test_underlying(self, raw, ticker):
        from stocks_shared.csv_merge import _underlying
        assert _underlying(raw) == ticker

    def test_dividend_only_symbols_count(self, tmp_path):
        """The fid954 case: OXY/NKE are only dividends, UBER is the one trade.

        The parser keeps only UBER (dividends attach to traded tickers), so
        routing on parsed tickers sent this export to the account holding
        UBER. The raw symbol column keeps all three.
        """
        from stocks_shared.csv_merge import file_symbols, file_tickers
        p = write(tmp_path, "fid.csv", f"""
{FID_HDR}
10/27/2026,YOU BOUGHT UBER TECHNOLOGIES INC COM (UBER) (Margin),UBER,UBER TECHNOLOGIES INC COM,Margin,65.93,15,"","","","-988.88",19.46,10/28/2026
10/15/2026,DIVIDEND RECEIVED OCCIDENTAL PETE CORP COM (OXY) (Margin),OXY,OCCIDENTAL PETE CORP COM,Margin,"",0,"","","",308,1008.34,""
10/01/2026,DIVIDEND RECEIVED NIKE INC CLASS B COM NPV (NKE) (Margin),NKE,NIKE INC CLASS B COM NPV,Margin,"",0,"","","",194.75,700.34,""
09/30/2026,DIVIDEND RECEIVED FIDELITY GOVERNMENT MONEY MARKET (SPAXX) (Cash),SPAXX,FIDELITY GOVERNMENT MONEY MARKET,Cash,"",0,"","","",1.41,505.59,""
""")
        assert file_tickers(p, "fidelity") == {"UBER"}
        assert file_symbols(p, "fidelity") == {"UBER", "OXY", "NKE"}

    def test_unreadable_file_is_empty(self, tmp_path):
        from stocks_shared.csv_merge import file_symbols
        assert file_symbols(write(tmp_path, "x.csv", "a,b\n1,2\n"), "fidelity") == set()


# ── latest_date ───────────────────────────────────────────────────────────

class TestLatestDate:
    def test_newest_row_ignoring_footer(self, tmp_path):
        from stocks_shared.csv_merge import latest_date
        p = write(tmp_path, "f.csv", FID_INCOMING
                  + '"Date downloaded 12/31/2099 10:16 am"\n')
        assert latest_date(p, "fidelity").strftime("%m/%d/%Y") == "08/07/2026"

    def test_unreadable_is_none(self, tmp_path):
        from stocks_shared.csv_merge import latest_date
        assert latest_date(tmp_path / "missing.csv", "fidelity") is None
        assert latest_date(write(tmp_path, "x.csv", "junk\n"), "fidelity") is None
