"""Tests for skipping unchanged closed tickers (closed_cache + plan_skips)."""

from datetime import date

import pytest

from closed_cache import ClosedCache, code_version, fingerprint
from setup_tab import frozen_price_note, plan_skips
from sheets import tab_order

SHEET = "sheet-abc"


def stock(d, action, qty, amount):
    return [d, action, "Stock", "TST", "", "", str(qty), "", "", str(amount), ""]


CLOSED = [stock("01/02/2026", "Buy", 100, -1000),
          stock("02/02/2026", "Sell", 100, 1100)]
OPEN = [stock("01/02/2026", "Buy", 100, -1000)]


def built_cache(tmp_path, tickers, version="v1"):
    """A cache that recorded `tickers` (name → txns) as built closed tabs."""
    path = tmp_path / "cache.json"
    c = ClosedCache(SHEET, path=path, version=version)
    for t, txns in tickers.items():
        c.record(t, fingerprint("schwab", txns), True, False, "2026-12-01")
    c.save()
    return path


class TestPlanSkips:
    def test_unchanged_closed_ticker_is_skipped(self, tmp_path):
        path = built_cache(tmp_path, {"AAA": CLOSED})
        cache = ClosedCache(SHEET, path=path, version="v1")
        info, skips = plan_skips({"AAA": CLOSED}, "schwab", cache, {"AAA"}, False)
        assert info["AAA"][0] == "Closed"
        assert skips["AAA"]["show_calls"] is True
        assert skips["AAA"]["built"] == "2026-12-01"

    def test_new_transaction_rebuilds(self, tmp_path):
        path = built_cache(tmp_path, {"AAA": CLOSED})
        cache = ClosedCache(SHEET, path=path, version="v1")
        changed = CLOSED + [["03/01/2026", "Dividend", "Dividend", "TST",
                             "", "", "", "", "", "5", ""]]
        _, skips = plan_skips({"AAA": changed}, "schwab", cache, {"AAA"}, False)
        assert skips == {}

    def test_reopened_ticker_rebuilds(self, tmp_path):
        """Reopening changes the transactions *and* the status."""
        path = built_cache(tmp_path, {"AAA": CLOSED})
        cache = ClosedCache(SHEET, path=path, version="v1")
        reopened = CLOSED + [stock("03/02/2026", "Buy", 50, -600)]
        info, skips = plan_skips({"AAA": reopened}, "schwab", cache, {"AAA"}, False)
        assert info["AAA"][0] != "Closed"
        assert skips == {}

    def test_missing_tab_rebuilds(self, tmp_path):
        path = built_cache(tmp_path, {"AAA": CLOSED})
        cache = ClosedCache(SHEET, path=path, version="v1")
        _, skips = plan_skips({"AAA": CLOSED}, "schwab", cache, set(), False)
        assert skips == {}

    def test_rebuild_flag_rebuilds(self, tmp_path):
        path = built_cache(tmp_path, {"AAA": CLOSED})
        cache = ClosedCache(SHEET, path=path, version="v1")
        _, skips = plan_skips({"AAA": CLOSED}, "schwab", cache, {"AAA"}, True)
        assert skips == {}

    def test_code_change_rebuilds(self, tmp_path):
        path = built_cache(tmp_path, {"AAA": CLOSED}, version="v1")
        cache = ClosedCache(SHEET, path=path, version="v2")
        _, skips = plan_skips({"AAA": CLOSED}, "schwab", cache, {"AAA"}, False)
        assert skips == {}

    def test_other_spreadsheet_not_shared(self, tmp_path):
        path = built_cache(tmp_path, {"AAA": CLOSED})
        cache = ClosedCache("other-sheet", path=path, version="v1")
        _, skips = plan_skips({"AAA": CLOSED}, "schwab", cache, {"AAA"}, False)
        assert skips == {}

    def test_open_ticker_never_skipped(self, tmp_path):
        path = built_cache(tmp_path, {"AAA": OPEN})
        cache = ClosedCache(SHEET, path=path, version="v1")
        _, skips = plan_skips({"AAA": OPEN}, "schwab", cache, {"AAA"}, False)
        assert skips == {}


class TestClosedCache:
    def test_missing_or_corrupt_file_is_empty(self, tmp_path):
        assert ClosedCache(SHEET, path=tmp_path / "nope.json").entries == {}
        bad = tmp_path / "bad.json"
        bad.write_text("{not json")
        assert ClosedCache(SHEET, path=bad).entries == {}

    def test_save_keeps_other_sheets(self, tmp_path):
        path = tmp_path / "c.json"
        a = ClosedCache("A", path=path, version="v")
        a.record("X", "fp", False, False, "2026-12-01")
        a.save()
        b = ClosedCache("B", path=path, version="v")
        b.record("Y", "fp", False, False, "2026-12-01")
        b.save()
        assert "X" in ClosedCache("A", path=path, version="v").entries

    def test_prune_and_forget(self, tmp_path):
        c = ClosedCache(SHEET, path=tmp_path / "c.json", version="v")
        for t in "XYZ":
            c.record(t, "fp", False, False, "d")
        c.prune(["X", "Y"])
        c.forget("Y")
        assert list(c.entries) == ["X"]

    def test_code_version_tracks_file_content(self, tmp_path):
        f = tmp_path / "layout.py"
        f.write_text("a = 1")
        v1 = code_version([f])
        f.write_text("a = 2")
        assert code_version([f]) != v1

    def test_fingerprint_is_brokerage_scoped(self):
        assert fingerprint("schwab", CLOSED) != fingerprint("fidelity", CLOSED)
        assert fingerprint("schwab", CLOSED) == fingerprint("schwab", list(CLOSED))


class TestTabOrder:
    def test_kept_tabs_resorted(self):
        # ZZZ and AAA kept from last run; MMM rebuilt and appended.
        current = ["__init__", "ZZZ", "AAA", "Summary-Closed", "Summary-Open",
                   "MMM", "Other Transactions"]
        order = tab_order(current, dict.fromkeys(["AAA", "MMM", "ZZZ"], "Closed"))
        assert order == ["Summary-Open", "Summary-Closed", "AAA", "MMM", "ZZZ",
                         "__init__", "Other Transactions"]


def test_frozen_note_names_date_and_rebuild():
    note = frozen_price_note(date(2026, 12, 4))
    assert "2026-12-04" in note and "--rebuild" in note and "Yahoo" in note


class TestRetry:
    def test_connection_reset_retries_on_fresh_transport(self, monkeypatch):
        import sheets
        monkeypatch.setattr(sheets.time, "sleep", lambda s: None)
        monkeypatch.setattr(sheets, "_fresh_http", lambda: "fresh")

        class Req:
            http, calls = "stale", 0

            def execute(self):
                self.calls += 1
                if self.calls < 3:
                    raise ConnectionResetError(10054, "forcibly closed")
                return self.http

        req = Req()
        assert sheets._execute_with_retry(req) == "fresh"
        assert req.calls == 3

    def test_gives_up_after_max_retries(self, monkeypatch):
        import sheets
        monkeypatch.setattr(sheets.time, "sleep", lambda s: None)
        monkeypatch.setattr(sheets, "_fresh_http", lambda: None)

        class Req:
            http = None

            def execute(self):
                raise ConnectionResetError(10054, "forcibly closed")

        with pytest.raises(ConnectionResetError):
            sheets._execute_with_retry(Req(), max_retries=3)

    @staticmethod
    def _request(*outcomes):
        """A request whose attempts raise or return each outcome in turn."""
        class Req:
            http, left = None, list(outcomes)

            def execute(self):
                outcome = self.left.pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome

        return Req()

    @staticmethod
    def _http_error(status, message):
        import json
        from googleapiclient.errors import HttpError
        from httplib2 import Response
        return HttpError(
            Response({"status": status, "content-type": "application/json"}),
            json.dumps({"error": {"message": message}}).encode())

    @pytest.mark.parametrize("status", [500, 502, 503, 504])
    def test_server_error_retries(self, monkeypatch, capsys, status):
        import sheets
        monkeypatch.setattr(sheets.time, "sleep", lambda s: None)
        req = self._request(self._http_error(status, "<html>page"), "ok")
        assert sheets._execute_with_retry(req) == "ok"
        out = capsys.readouterr().out
        assert f"HTTP {status}" in out and "<html>" not in out

    def test_retried_add_that_had_worked_is_success(self, monkeypatch):
        import sheets
        monkeypatch.setattr(sheets.time, "sleep", lambda s: None)
        exists = 'A sheet with the name "Summary-Open" already exists.'
        req = self._request(self._http_error(502, "Bad Gateway"),
                            self._http_error(400, exists))
        assert sheets._execute_with_retry(req) == {}

    def test_bad_request_is_not_retried(self, monkeypatch):
        import sheets
        from googleapiclient.errors import HttpError
        monkeypatch.setattr(sheets.time, "sleep", lambda s: None)
        req = self._request(self._http_error(400, "already exists"), "ok")
        with pytest.raises(HttpError):
            sheets._execute_with_retry(req)


class TestSummaryRowQuota:
    """Sheets allows 60 reads a minute. A run that keeps dozens of closed
    tabs must not spend reads (or unretried calls) on each one."""

    class _Service:
        """Fake API: records calls, and 429s the first read."""

        def __init__(self):
            self.reads, self.writes, self.limited = 0, [], False

        def spreadsheets(self):
            return self

        values = spreadsheets

        def _req(self, fn):
            return type("Req", (), {"execute": staticmethod(fn)})()

        def get(self, spreadsheetId, range=None):
            def run():
                self.reads += 1
                if not self.limited:
                    self.limited = True
                    err = Exception("quota")
                    err.resp = type("R", (), {"status": 429})()
                    raise err
                if range:
                    return {"values": [["Underlying Stock"], ["Position"]]}
                return {"sheets": [{"properties": {
                    "title": "Summary-Closed", "sheetId": 1}}]}
            return self._req(run)

        def update(self, **kw):
            return self._req(lambda: self.writes.append(kw["range"]))

        def batchUpdate(self, **kw):
            return self._req(lambda: self.writes.append(
                [d["range"] for d in kw["body"]["data"]]))

    @pytest.fixture
    def service(self, monkeypatch):
        import sheets
        monkeypatch.setattr(sheets.time, "sleep", lambda s: None)
        sheets.configure("sheet", None, None)
        yield self._Service()
        sheets.configure(None, None, None)

    def test_many_skips_cost_few_calls_and_survive_429(self, service):
        import sheets
        for n in range(80):
            sheets._write_summary_row(service, f"T{n}", "Closed", [], defer=True)
        sheets.flush_summary_rows(service)
        assert service.reads == 3            # tab list (429, retried), column A
        (batch,) = service.writes
        assert batch == [f"Summary-Closed!A{r}:L{r}" for r in range(3, 83)]

    def test_deferred_and_immediate_rows_do_not_collide(self, service):
        import sheets
        sheets._write_summary_row(service, "AAA", "Closed", [], defer=True)
        sheets._write_summary_row(service, "BBB", "Closed", [])
        sheets.flush_summary_rows(service)
        assert service.writes == ["Summary-Closed!A4:L4",
                                  ["Summary-Closed!A3:L3"]]


def test_tabs_colored_by_status():
    from sheets import _STATUS_COLORS, arrange_requests
    tabs = {"ZZZ": 1, "AAA": 2, "BAD": 3, "Summary-Open": 4,
            "Other Transactions": 5}
    reqs = arrange_requests(tabs, {"ZZZ": "Closed", "AAA": "Consistent",
                                   "BAD": "Inconsistent"})
    props = [r["updateSheetProperties"]["properties"] for r in reqs]
    assert [p["sheetId"] for p in props] == [4, 2, 3, 1, 5]
    color = {p["sheetId"]: p.get("tabColorStyle", {}).get("rgbColor")
             for p in props}
    assert color == {4: _STATUS_COLORS["Consistent"],
                     2: _STATUS_COLORS["Consistent"],
                     3: _STATUS_COLORS["Inconsistent"],
                     1: _STATUS_COLORS["Closed"], 5: None}
    assert reqs[-1]["updateSheetProperties"]["fields"] == "index"


def test_tabs_grouped_by_status():
    statuses = {"AAA": "Closed", "BBB": "Consistent", "CCC": "Inconsistent",
                "DDD": "Consistent", "EEE": "Closed"}
    current = ["Other Transactions", "EEE", "DDD", "CCC", "BBB", "AAA",
               "Summary-Open"]
    assert tab_order(current, statuses) == [
        "Summary-Open", "BBB", "DDD", "CCC", "AAA", "EEE",
        "Other Transactions"]
