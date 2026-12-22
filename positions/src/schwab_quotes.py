"""Schwab client for option quotes in the tracker — never interactive.

Credentials and the token file are the options scanner's: one
``[schwab]`` section in ``options-scanner/config.toml`` serves the scanner,
the trading dashboard and this tracker.

The token has a fixed 7-day life. ``schwab_live.get_client`` answers a
missing token by starting a browser OAuth login, which would hang a run
launched from the console with nobody there to finish it. So the token's
remaining life is checked first, and an expired or absent token simply
means no Schwab quotes this run — the caller falls back to an estimate.
"""

from __future__ import annotations

RENEW_CMD = "uv run options-scanner/schwab_auth.py"

_UNSET = object()


def _config():
    """The scanner's [schwab] section, or None when it isn't configured."""
    from options_scanner.config import get_schwab_config, load_config

    cfg = get_schwab_config(load_config())
    if (not cfg["app_key"] or cfg["app_key"].startswith("your-")
            or not cfg["app_secret"] or cfg["app_secret"].startswith("your-")):
        return None
    return cfg


def token_seconds_left() -> tuple[bool, float | None]:
    """``(configured, seconds_left)`` for the Schwab token — read only.

    Never builds a client or touches the network, so a UI can call it on
    every render. ``seconds_left`` is None when the token file is missing,
    and negative once it has expired.
    """
    from stocks_shared.schwab_live import token_remaining_seconds

    try:
        cfg = _config()
    except Exception:
        return False, None
    if cfg is None:
        return False, None
    return True, token_remaining_seconds(cfg["token_file"])


_client = _UNSET
_status = ""


def client():
    """The Schwab client, or None when Schwab is unusable this run.

    Resolved once per process; :func:`status` says why it is None.
    """
    global _client, _status
    if _client is not _UNSET:
        return _client
    _client = None
    try:
        from stocks_shared.schwab_live import get_client

        cfg = _config()
        if cfg is None:
            _status = "Schwab not configured"
            return None
        _, secs = token_seconds_left()
        if secs is None:
            _status = f"no Schwab token — run {RENEW_CMD}"
            return None
        if secs <= 60:
            _status = f"Schwab token expired — run {RENEW_CMD}"
            return None
        _client = get_client(cfg["app_key"], cfg["app_secret"],
                             cfg["callback_url"], cfg["token_file"])
        _status = f"Schwab token OK, {secs / 86400:.1f} days left"
    except Exception as exc:
        _client = None
        _status = f"Schwab unavailable: {exc}"
    return _client


def status() -> str:
    return _status
