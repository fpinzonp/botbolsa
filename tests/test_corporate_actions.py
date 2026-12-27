"""Acciones inactivas (fusión, canje) y acciones recibidas por canje, como IRDM -> RKLB."""
from datetime import datetime, timedelta, timezone

import pytest
import requests

from bot import main as bot_main
from bot import strategy
from bot.alpaca import is_not_tradable
from tests.test_strategy import CFG

NOW = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)


class Resp:
    def __init__(self, status, text):
        self.status_code, self.text = status, text


def test_detects_inactive_asset_error():
    inactive = requests.HTTPError(response=Resp(422, '{"code":40010001,"message":"asset IRDM is not active"}'))
    other = requests.HTTPError(response=Resp(403, '{"message":"insufficient qty available"}'))
    assert is_not_tradable(inactive)
    assert not is_not_tradable(other)


def test_received_shares_inherit_the_original_position():
    converted = {"IRDM": {"opened_at": "2026-12-16T14:37:17Z", "gone": "2026-12-22T14:00:00Z"}}
    adopted, left = strategy.adopt_received(converted, ["RKLB"], datetime(2026, 12, 22, 15, tzinfo=timezone.utc))
    assert adopted == {"RKLB": {"from": "IRDM", "opened_at": "2026-12-16T14:37:17Z"}}
    assert left == {}


def test_nothing_adopted_without_a_recent_swap():
    old = {"IRDM": {"opened_at": "2026-12-16T14:37:17Z", "gone": (NOW - timedelta(days=6)).isoformat()}}
    assert strategy.adopt_received(old, ["RKLB"], NOW) == ({}, {})
    assert strategy.adopt_received({}, ["AAPL"], NOW) == ({}, {})


class FakeAlpaca:
    """Cuenta de Alpaca de juguete: IRDM ya no se opera."""

    def __init__(self, *_):
        self.positions_list = []
        self.closes = []
        self.irdm_active = False
        self.equity = "100000"
        self.bench = {"symbol": "SPY", "start_price": 100.0, "closes": []}

    def account(self):
        return {"equity": self.equity, "cash": "50000"}

    def positions(self):
        return self.positions_list

    def clock(self):
        return {"is_open": True}

    def asset(self, sym):
        ok = sym != "IRDM" or self.irdm_active
        return {"symbol": sym, "status": "active" if ok else "inactive", "tradable": ok}

    def close_position(self, sym):
        self.closes.append(sym)
        if sym == "IRDM" and not self.irdm_active:
            raise requests.HTTPError(response=Resp(422, '{"code":40010001,"message":"asset IRDM is not active"}'))

    def news(self, *_):
        return []

    def tradable_asset(self, sym):
        return None

    def latest_stock_prices(self, *_):
        return {}

    def benchmark(self, symbol, start_iso):
        return self.bench

    def wait_for_fills(self):
        return True


def pos(sym, plpc="-0.009"):
    return {"symbol": sym, "asset_class": "us_equity", "qty": "10", "avg_entry_price": "1",
            "current_price": "1", "market_value": "10", "unrealized_pl": "0", "unrealized_plpc": plpc}


@pytest.fixture
def bot(tmp_path, monkeypatch):
    fake = FakeAlpaca()
    monkeypatch.setattr(bot_main, "Alpaca", lambda *a: fake)
    monkeypatch.setattr(bot_main.config, "load", lambda: CFG)
    monkeypatch.setattr(bot_main, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(bot_main, "CLOSE_FILE", tmp_path / "close.json")
    monkeypatch.setattr(bot_main, "DASHBOARD_FILE", tmp_path / "data.json")
    bot_main.save_json(tmp_path / "state.json", {
        "news_cursor": None, "seen_ids": [], "pending": [],
        "opened_at": {"IRDM": "2026-12-16T14:37:17Z"}})
    return fake, tmp_path


def test_inactive_position_is_tried_once_then_skipped(bot):
    fake, tmp = bot
    fake.positions_list = [pos("IRDM")]
    bot_main.run()
    bot_main.run()
    assert fake.closes == ["IRDM"]  # la segunda ejecución ya no intenta vender
    state = bot_main.load_json(tmp / "state.json", {})
    dash = bot_main.load_json(tmp / "data.json", {})
    assert "IRDM" in state["inactive"]
    assert [t["status"][:14] for t in dash["trades"]] == ["no negociable:"]
    assert dash["positions"][0]["note"].startswith("Alpaca ya no permite operarla")


def test_inactive_position_is_sold_if_it_trades_again(bot):
    fake, tmp = bot
    fake.positions_list = [pos("IRDM")]
    bot_main.run()
    fake.irdm_active = True
    bot_main.run()
    assert fake.closes == ["IRDM", "IRDM"]


def test_shares_received_in_a_swap_follow_the_original_rules(bot):
    fake, tmp = bot
    fake.positions_list = [pos("IRDM"), pos("AAPL")]  # AAPL: manual, del usuario
    bot_main.run()
    # Alpaca aplica el canje: IRDM desaparece y llegan RKLB (y efectivo).
    fake.positions_list = [pos("RKLB"), pos("AAPL")]
    bot_main.run()
    state = bot_main.load_json(tmp / "state.json", {})
    assert state["opened_at"] == {"RKLB": "2026-12-16T14:37:17Z"}
    assert state["received"] == {"RKLB": "IRDM"} and state["inactive"] == {}
    # La siguiente ejecución la vende por tiempo máximo, como habría pasado con IRDM.
    bot_main.run()
    assert fake.closes == ["IRDM", "RKLB"]
    assert "AAPL" not in fake.closes
