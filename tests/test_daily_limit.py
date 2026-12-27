"""Límite de pérdida diaria y comparación con SPY en una ejecución completa."""
from datetime import datetime, timedelta, timezone

from bot import main as bot_main
from bot import strategy
from tests.test_corporate_actions import bot, pos  # noqa: F401  (bot es un fixture)


def set_yesterday(tmp, equity):
    t = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    bot_main.save_json(tmp / "data.json", {"equity_history": [{"t": t, "v": equity}],
                                           "decisions": [], "trades": [], "runs": []})


def test_limit_lasts_all_day_and_stops_still_sell(bot):  # noqa: F811
    fake, tmp = bot
    set_yesterday(tmp, 100_000)
    fake.irdm_active = True
    fake.positions_list = [pos("IRDM", "-0.09")]
    fake.equity = "96000"
    bot_main.run()
    assert fake.closes == ["IRDM"]
    assert bot_main.load_json(tmp / "data.json", {})["buys_halted"] is True
    fake.positions_list, fake.equity = [], "99500"  # se recupera: sigue sin comprar hoy
    bot_main.run()
    assert bot_main.load_json(tmp / "data.json", {})["buys_halted"] is True


def test_limit_ends_the_next_day(bot):  # noqa: F811
    fake, tmp = bot
    set_yesterday(tmp, 100_000)
    state = bot_main.load_json(tmp / "state.json", {})
    state["loss_halt"] = strategy.trading_day(datetime.now(timezone.utc) - timedelta(days=1))
    bot_main.save_json(tmp / "state.json", state)
    bot_main.run()
    assert bot_main.load_json(tmp / "data.json", {})["buys_halted"] is False


def test_benchmark_kept_if_spy_fails(bot):  # noqa: F811
    fake, tmp = bot
    bot_main.run()
    fake.bench = None
    bot_main.run()
    dash = bot_main.load_json(tmp / "data.json", {})
    assert dash["benchmark"]["start_price"] == 100.0
    assert dash["started_at"] == dash["equity_history"][0]["t"]
