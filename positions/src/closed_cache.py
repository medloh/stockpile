"""Remember closed ticker tabs so later runs can leave them alone.

A closed position's tab only changes when its transactions do, or when
the code that draws it does. Rebuilding it anyway costs Yahoo lookups
plus a dozen Sheets API calls, and most tickers in these accounts are
closed. So a run keeps the tab already in the spreadsheet and only
rewrites its Summary-Closed row, provided all of these hold:

- the ticker is still Closed,
- its transactions fingerprint the same as when the tab was built,
- the tab-drawing code fingerprints the same (``code_version``),
- the tab still exists in the spreadsheet.

The cache file (``positions/closed_cache.json``, gitignored) is keyed by
spreadsheet ID, since one ticker can be closed in one account and open in
another. Losing or deleting it is harmless: the next run rebuilds all.
"""

import hashlib
import json
from pathlib import Path

CACHE_PATH = Path(__file__).parent.parent / "closed_cache.json"

_SRC = Path(__file__).parent
# Everything that decides what a closed tab looks like. Conservative on
# purpose: any edit here rebuilds every closed tab once, which is slow
# but never wrong.
_CODE_FILES = [_SRC / "layout.py", _SRC / "setup_tab.py", _SRC / "sheets.py"]


def _analysis_file():
    try:
        from stocks_shared import analysis
        return Path(analysis.__file__)
    except Exception:
        return None


def code_version(files=None) -> str:
    h = hashlib.sha256()
    if files is None:
        files = list(_CODE_FILES)
        af = _analysis_file()
        if af:
            files.append(af)
    for f in files:
        try:
            h.update(Path(f).read_bytes())
        except OSError:
            h.update(f"missing:{f}".encode())
    return h.hexdigest()[:16]


def fingerprint(brokerage: str, transactions) -> str:
    payload = json.dumps([brokerage, transactions], default=str)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


class ClosedCache:
    """Per-spreadsheet view of the cache file."""

    def __init__(self, spreadsheet_id: str, path: Path = CACHE_PATH,
                 version: str | None = None):
        self.path = Path(path)
        self.spreadsheet_id = spreadsheet_id
        self.version = version or code_version()
        try:
            self._all = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._all = {}
        sheet = self._all.get(spreadsheet_id) or {}
        # Entries drawn by different code are stale as a whole.
        self.entries = (dict(sheet.get("tickers", {}))
                        if sheet.get("code_version") == self.version else {})

    def reusable(self, ticker, fp, existing_tabs) -> dict | None:
        """The stored entry when `ticker`'s tab can be kept as-is."""
        e = self.entries.get(ticker)
        if e and e.get("fingerprint") == fp and ticker in existing_tabs:
            return e
        return None

    def record(self, ticker, fp, show_calls, show_puts, built):
        self.entries[ticker] = {"fingerprint": fp, "show_calls": show_calls,
                                "show_puts": show_puts, "built": built}

    def forget(self, ticker):
        self.entries.pop(ticker, None)

    def prune(self, tickers):
        """Drop entries for tickers no longer in the CSV."""
        for t in set(self.entries) - set(tickers):
            del self.entries[t]

    def save(self):
        self._all[self.spreadsheet_id] = {"code_version": self.version,
                                          "tickers": self.entries}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._all, indent=1, sort_keys=True),
                       encoding="utf-8")
        tmp.replace(self.path)
