import pytest
import requests

from bot.alpaca import Alpaca, is_transient


def fake(responses):
    a = Alpaca("k", "s")
    calls = iter(responses)
    a.open_orders = lambda: next(calls)
    return a


def test_wait_for_fills_returns_when_no_open_orders():
    assert fake([[{"id": 1}], []]).wait_for_fills(timeout_s=5, poll_s=0)


def test_wait_for_fills_gives_up_after_timeout():
    a = Alpaca("k", "s")
    a.open_orders = lambda: [{"id": 1}]
    assert not a.wait_for_fills(timeout_s=0.05, poll_s=0.01)


class FakeResp:
    def __init__(self, status, body=b"{}"):
        self.status_code = status
        self.content = body

    def json(self):
        return {"ok": True}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}", response=self)


def client(statuses, monkeypatch):
    monkeypatch.setattr("bot.alpaca.RETRY_WAIT_S", 0)
    a = Alpaca("k", "s")
    seq = iter(statuses)
    calls = []

    def request(method, url, **kw):
        calls.append(method)
        s = next(seq)
        if isinstance(s, Exception):
            raise s
        return FakeResp(s)

    a.http.request = request
    return a, calls


def test_get_retries_through_a_brief_outage(monkeypatch):
    a, calls = client([503, requests.ConnectionError(), 200], monkeypatch)
    assert a.account() == {"ok": True}
    assert len(calls) == 3


def test_get_gives_up_and_error_is_transient(monkeypatch):
    a, _ = client([503, 503, 503], monkeypatch)
    with pytest.raises(requests.HTTPError) as e:
        a.clock()
    assert is_transient(e.value)


def test_bad_key_is_not_retried_nor_transient(monkeypatch):
    a, calls = client([401], monkeypatch)
    with pytest.raises(requests.HTTPError) as e:
        a.account()
    assert len(calls) == 1 and not is_transient(e.value)


def test_orders_are_never_retried(monkeypatch):
    a, calls = client([503], monkeypatch)
    with pytest.raises(requests.HTTPError):
        a.close_position("AAPL")
    assert calls == ["DELETE"]


def test_main_skips_run_when_alpaca_is_down(monkeypatch, capsys):
    from bot import main as bot_main

    def boom():
        raise requests.ConnectionError("down")

    monkeypatch.setattr(bot_main, "run", boom)
    bot_main.main()
    assert "Alpaca no disponible" in capsys.readouterr().out


def test_main_still_fails_on_other_errors(monkeypatch):
    from bot import main as bot_main
    err = requests.HTTPError("401", response=FakeResp(401))

    def boom():
        raise err

    monkeypatch.setattr(bot_main, "run", boom)
    with pytest.raises(requests.HTTPError):
        bot_main.main()


def test_benchmark_start_price_and_closes(monkeypatch):
    a = Alpaca("k", "s")
    asked = []

    def req(method, url, params):
        asked.append(params["timeframe"])
        return {"bars": [{"t": "2026-11-24T15:45:00Z", "o": 100.0, "c": 101.0}]}
    monkeypatch.setattr(a, "_req", req)
    b = a.benchmark("SPY", "2026-11-24T15:43:56Z")
    assert asked == ["15Min", "1Day"]
    assert b["start_price"] == 100.0 and b["closes"][0]["c"] == 101.0


def test_benchmark_failure_does_not_break_the_run(monkeypatch):
    a = Alpaca("k", "s")

    def req(*args, **kwargs):
        raise requests.ConnectionError("caído")
    monkeypatch.setattr(a, "_req", req)
    assert a.benchmark("SPY", "2026-11-24T15:43:56Z") is None
