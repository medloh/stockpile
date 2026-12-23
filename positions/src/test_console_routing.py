"""Tests for how the console picks the account an export merges into."""

import pytest
from streamlit.testing.v1 import AppTest

import console_app
from config import AccountConfig
from stocks_shared.csv_merge import matching_rows

HDR = ("Run Date,Action,Symbol,Description,Type,Price ($),Quantity,"
       "Commission ($),Fees ($),Accrued Interest ($),Amount ($),"
       "Cash Balance ($),Settlement Date")


def buy(date, sym, qty, price, balance="100"):
    return (f"{date},YOU BOUGHT {sym} INC COM ({sym}) (Cash),{sym},{sym} INC,"
            f"Cash,{price},{qty},,,,-{qty * price},{balance},{date}")


UBER_522 = buy("10/27/2026", "UBER", 10, 65.5)
UBER_954 = buy("10/27/2026", "UBER", 15, 66.0)
NKE_954 = buy("04/24/2026", "NKE", 75, 44.0)
UBER_NEW = buy("12/01/2026", "UBER", 5, 70.0)
# A known row re-exported with its volatile column changed.
UBER_954_RESETTLED = buy("10/27/2026", "UBER", 15, 66.0, "Processing")


def write(folder, name, *rows):
    p = folder / name
    p.write_text("\n".join(["", "", HDR, *rows]) + "\n", encoding="utf-8")
    return p


@pytest.fixture
def accounts(tmp_path):
    # 522 first, as in the real config: it used to win every tie.
    return [
        AccountConfig("fidelity", "s1",
                      str(write(tmp_path, "fidelity_522.csv", UBER_522))),
        AccountConfig("fidelity", "s2",
                      str(write(tmp_path, "fidelity_954.csv", UBER_954, NKE_954))),
    ]


def route(path, accounts):
    acct, note = console_app._route(path, "fidelity", accounts)
    return acct.name if acct else None, note


class TestRoute:
    def test_matching_rows_break_a_ticker_tie(self, tmp_path, accounts):
        p = write(tmp_path, "export.csv", UBER_NEW, UBER_954_RESETTLED)
        assert route(p, accounts) == ("fidelity_954", "1 matching row(s)")

    def test_account_number_when_no_rows_match(self, tmp_path, accounts):
        p = write(tmp_path, "History_for_Account_Z00000954.csv", UBER_NEW)
        assert route(p, accounts) == ("fidelity_954",
                                      "account number in filename")

    def test_account_number_breaks_a_matching_row_tie(self, tmp_path, accounts):
        p = write(tmp_path, "fid_954.csv", UBER_522, UBER_954)
        assert route(p, accounts)[0] == "fidelity_954"

    def test_tickers_are_the_last_resort(self, tmp_path, accounts):
        p = write(tmp_path, "export.csv", UBER_NEW,
                  buy("12/02/2026", "NKE", 1, 50.0))
        assert route(p, accounts) == ("fidelity_954", "2 ticker(s) in common")

    def test_tie_selects_nothing(self, tmp_path, accounts):
        p = write(tmp_path, "export.csv", UBER_NEW)
        assert route(p, accounts) == (None, "tied: fidelity_522, fidelity_954")

    def test_filename_contradicting_rows_selects_nothing(self, tmp_path, accounts):
        p = write(tmp_path, "fid_522.csv", UBER_954)
        acct, note = route(p, accounts)
        assert acct is None
        assert "fidelity_522" in note and "fidelity_954" in note

    def test_only_account_for_brokerage(self, tmp_path, accounts):
        p = write(tmp_path, "export.csv", UBER_NEW)
        assert route(p, accounts[:1])[0] == "fidelity_522"


@pytest.mark.parametrize("name, expected", [
    ("Designated_Bene_Individual_XXX556_Transactions_20261204-212444.csv", "schwab556"),
    ("Sec_Lending_-_556_XXX158_Transactions_20261221-130749.csv", "schwab556"),
    ("Transactions_20261204-212444.csv", None),   # the time ends in 444
    ("ExportData_2026-12-04_20-48-32_ET.csv", None),
    ("schwab556_and_444.csv", None),              # names two accounts
])
def test_numbered_account(tmp_path, name, expected):
    accts = [AccountConfig("schwab", "s", f"input/{n}.csv")
             for n in ("schwab556", "schwab444")]
    hit = console_app._numbered_account(tmp_path / name, accts)
    assert (hit.name if hit else None) == expected


def test_matching_rows_is_zero_on_unreadable_file(tmp_path, accounts):
    assert matching_rows(accounts[0].csv, tmp_path / "gone.csv", "fidelity") == 0


class TestMergePanel:
    @pytest.fixture
    def panel(self, tmp_path, accounts, monkeypatch):
        monkeypatch.setattr(console_app, "INPUT_DIR", tmp_path)
        monkeypatch.setattr(console_app, "_accounts", lambda: accounts)

        def script():
            import console_app
            console_app.panel_merge(console_app._accounts())

        return AppTest.from_function(script, default_timeout=30)

    @staticmethod
    def target(at):
        return next(s for s in at.selectbox if s.label.startswith("Merge "))

    @staticmethod
    def exports(at):
        return [o for s in at.selectbox if s.key == "merge_pick"
                for o in s.options]

    def test_tie_warns_and_offers_no_merge_until_chosen(self, tmp_path, panel):
        write(tmp_path, "export.csv", UBER_NEW)
        at = panel.run()
        assert not at.exception
        assert self.target(at).value is None
        assert any("⚠️ tied" in c.value for c in at.caption)
        assert self.exports(at) == []

        self.target(at).select("fidelity_954").run()
        assert not at.exception
        assert len(self.exports(at)) == 1
        assert "fidelity_954" in self.exports(at)[0]

    def test_override_replaces_the_routed_account(self, tmp_path, panel):
        write(tmp_path, "export.csv", UBER_NEW, UBER_954)
        at = panel.run()
        assert self.target(at).value == "fidelity_954"

        self.target(at).select("fidelity_522").run()
        assert not at.exception
        assert "fidelity_522" in self.exports(at)[0]
        assert any("suggested fidelity_954" in c.value for c in at.caption)

        at.selectbox(key="merge_pick").select(self.exports(at)[0]).run()
        assert not at.exception
        assert any(b.label == "Merge into fidelity_522.csv" for b in at.button)
