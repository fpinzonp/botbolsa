"""Una ejecución del bot. GitHub Actions la corre cada 15 minutos.

Flujo: salidas por riesgo -> noticias nuevas -> LLM -> órdenes -> datos del dashboard.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from . import analyzer, config, matching, strategy
from .alpaca import Alpaca, is_not_tradable, is_transient, norm

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "data" / "state.json"
# Ventas pedidas a mano: {"SIMBOLO": "fecha ISO"}. Se edita a mano; el bot solo lo lee.
CLOSE_FILE = ROOT / "data" / "close_requests.json"
DASHBOARD_FILE = ROOT / "docs" / "data.json"

BENCHMARK = "SPY"         # índice con el que se compara el bot en el dashboard
MAX_SEEN_IDS = 2000
MAX_DECISIONS = 300
MAX_TRADES = 500
MAX_RUNS = 200
MAX_EQUITY_POINTS = 4000
MAX_FETCH_PER_RUN = 500   # el feed trae miles de noticias por hora, casi todas de otros mercados
MAX_ANALYZE_PER_RUN = 40  # para no agotar el cupo diario gratis de Groq
MAX_SYMBOLS_PER_NEWS = 3  # más símbolos suele ser un resumen de mercado: ruido que gasta tokens
STALE_HOURS = 6           # noticias más viejas ya no se analizan (p. ej. tras un límite diario)


def load_json(path: Path, default: dict) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def save_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def run() -> None:
    cfg = config.load()
    now = datetime.now(timezone.utc)
    state = load_json(STATE_FILE, {"news_cursor": None, "seen_ids": [], "opened_at": {}, "pending": []})
    dash = load_json(DASHBOARD_FILE, {"equity_history": [], "decisions": [], "trades": [], "runs": []})

    alpaca = Alpaca(cfg.alpaca_key, cfg.alpaca_secret)

    account = alpaca.account()
    positions = alpaca.positions()
    market_open = bool(alpaca.clock().get("is_open"))
    held = {norm(p["symbol"]) for p in positions}
    manual = frozenset(held - set(state["opened_at"]))  # posiciones que no abrió el bot
    # Posiciones del bot que Alpaca ya no deja operar ({símbolo: {"t", "reason"}}): no se
    # reintenta venderlas. Se revisan en cada ejecución por si vuelven a operarse.
    inactive = state.setdefault("inactive", {})
    converted = state.setdefault("converted", {})   # inactivas que desaparecieron (canje)
    received = state.setdefault("received", {})     # {símbolo recibido por canje: símbolo original}
    for sym in [s for s in inactive if s in held]:
        try:
            asset = alpaca.asset(sym)
        except requests.RequestException:
            continue
        if asset.get("status") == "active" and asset.get("tradable"):
            inactive.pop(sym)
            print(f"{sym} vuelve a operarse en Alpaca; el bot puede venderla otra vez")
    run_log = {"t": iso(now), "fetched": 0, "news": 0, "signals": 0, "orders": 0, "errors": []}
    trades: list[dict] = []

    def can_trade(is_crypto: bool) -> bool:
        return cfg.trade_crypto if is_crypto else (cfg.trade_stocks and market_open)

    def execute(order: strategy.Order, asset: dict | None = None) -> str:
        """Envía la orden y devuelve un texto con el resultado."""
        record = {"t": iso(now), "symbol": order.symbol, "side": order.kind, "reason": order.reason,
                  "notional": order.notional, "news_id": order.news_id, "crypto": order.is_crypto}
        if cfg.dry_run:
            record["status"] = "simulada (DRY_RUN)"
        else:
            try:
                if order.kind == "buy":
                    alpaca.buy_notional(asset, order.notional)
                    state["opened_at"][order.symbol] = iso(now)
                else:
                    alpaca.close_position(order.symbol)
                    state["opened_at"].pop(order.symbol, None)
                record["status"] = "enviada"
            except requests.HTTPError as e:
                detail = e.response.text[:200] if e.response is not None else str(e)
                if order.kind == "close" and is_not_tradable(e):
                    reason = ("Alpaca ya no permite operarla (activo inactivo: posible fusión, "
                              "canje o salida de bolsa). No se reintenta la venta")
                    inactive[order.symbol] = {"t": iso(now), "reason": reason}
                    record["status"] = f"no negociable: {reason}"
                    run_log["errors"].append(f"{order.symbol}: {reason}")
                    print(f"{order.symbol}: {reason}. Respuesta de Alpaca: {detail}")
                else:
                    record["status"] = f"error: {detail}"
                    run_log["errors"].append(f"{order.kind} {order.symbol}: {detail}")
        trades.append(record)
        run_log["orders"] += 1
        return record["status"]

    # 1) Salidas por riesgo (no dependen del LLM).
    closing: set[str] = set()
    close_requests = load_json(CLOSE_FILE, {})
    for order in strategy.exit_orders(positions, state["opened_at"], now, cfg, close_requests):
        if order.symbol in inactive:
            continue
        if can_trade(order.is_crypto):
            execute(order)
            closing.add(order.symbol)

    # 2) Noticias nuevas desde la última ejecución (de la más nueva a la más vieja).
    cursor = state["news_cursor"] or iso(now - timedelta(hours=1))
    seen = set(state["seen_ids"])
    fresh = [n for n in alpaca.news(cursor, MAX_FETCH_PER_RUN) if n["id"] not in seen]
    # Filtro sin costo antes del LLM: noticias recientes sobre 1-3 símbolos que Alpaca opera.
    stale_limit = now - timedelta(hours=STALE_HOURS)
    # Además, el feed a veces etiqueta mal (Roche -> ROP, Airbus -> AIR): solo quedan los
    # símbolos cuya empresa aparece en el titular o el resumen.
    news, mismatched = [], []
    for n in fresh:
        symbols = n.get("symbols") or []
        if not symbols or len(symbols) > MAX_SYMBOLS_PER_NEWS \
                or datetime.fromisoformat(n["created_at"]) < stale_limit:
            continue
        assets = {norm(s): a for s in symbols if (a := alpaca.tradable_asset(s))}
        text = f"{n.get('headline') or ''}\n{n.get('summary') or ''}"
        named = [s for s, a in assets.items() if matching.mentions_company(s, a, text)]
        mismatched += [f"{s} ({matching.company_name(assets[s])}): {n.get('headline', '')[:90]}"
                       for s in assets if s not in named]
        if named:
            news.append({**n, "symbols": named,
                         "companies": {s: matching.company_name(assets[s]) for s in named}})
    news = news[:MAX_ANALYZE_PER_RUN]
    run_log["fetched"] = len(fresh)
    run_log["mismatched"] = len(mismatched)
    for line in mismatched[:10]:
        print(f"Descartada, la noticia no nombra a la empresa: {line}")

    # Se analiza por lotes; si un lote falla (p. ej. límite de Groq), el resto queda para después.
    signals: list[analyzer.Signal] = []
    analyzed: list[dict] = []
    for batch in analyzer.chunks(news):
        try:
            signals += analyzer.analyze(cfg.analyzer, cfg.model, cfg.analyzer_key, batch,
                                        sorted(held - manual))
        except analyzer.AnalyzerError as e:
            run_log["errors"].append(str(e))
            break
        analyzed += batch
    run_log["news"] = len(analyzed)
    run_log["signals"] = len(signals)
    run_log["tokens"] = analyzer.usage["tokens"]

    enriched = [{**s.model_dump(), "asset": alpaca.tradable_asset(s.symbol), "t": iso(now)}
                for s in signals]

    # Las señales de acciones con el mercado cerrado quedan en cola hasta la apertura.
    limit = now - timedelta(hours=cfg.pending_max_hours)
    pending = [p for p in state["pending"] if datetime.fromisoformat(p["t"]) >= limit]
    # Al abrir el mercado se compara el precio actual con el de la señal: si ya subió más de
    # MAX_CHASE_PCT, reject_reason la descarta (el movimiento ya ocurrió sin nosotros).
    if pending and market_open:
        prices = alpaca.latest_stock_prices([p["symbol"] for p in pending if p.get("ref_price")])
        pending = [{**p, "price_now": prices.get(p["symbol"])} for p in pending]
    actionable, queued = [], []
    for s in pending + enriched:
        is_crypto = bool(s["asset"]) and s["asset"].get("class") == "crypto"
        if strategy.reject_reason(s, cfg) or can_trade(is_crypto):
            actionable.append(s)
        elif not is_crypto and cfg.trade_stocks:
            queued.append(s)
    # Precio de referencia de las señales que entran a la cola (el de este momento).
    prices = alpaca.latest_stock_prices([s["symbol"] for s in queued if not s.get("ref_price")])
    for s in queued:
        if not s.get("ref_price"):
            s["ref_price"] = prices.get(s["symbol"])
            if not s["ref_price"]:
                run_log["errors"].append(f"Sin precio de referencia para {s['symbol']}")
    state["pending"] = queued

    cash = float(account.get("non_marginable_buying_power") or account.get("cash") or 0)
    # Límite de pérdida diaria: una vez alcanzado, no hay compras hasta el día siguiente aunque la
    # cuenta se recupere. Las ventas (stops, noticias negativas) siguen funcionando.
    equity_now = float(account["equity"])
    day_start = strategy.day_start_equity(dash["equity_history"], now)
    today = strategy.trading_day(now)
    if strategy.daily_loss_hit(equity_now, day_start, cfg) and state.get("loss_halt") != today:
        state["loss_halt"] = today
        print(f"Límite de pérdida diaria: ${day_start:,.2f} → ${equity_now:,.2f}. Sin compras hasta mañana")
    buys_halted = state.get("loss_halt") == today and cfg.max_daily_loss_pct > 0

    orders, outcomes = strategy.signal_orders(
        actionable, held, closing, equity_now, cash, cfg, manual, frozenset(inactive), buys_halted)
    assets = {s["symbol"]: s["asset"] for s in actionable}
    for order in orders:
        key = (order.news_id, order.symbol)
        if order.kind == "close" and order.symbol in inactive:
            outcomes[key] = "Sin acción: Alpaca ya no permite operar este activo"
            continue
        status = execute(order, assets.get(order.symbol))
        outcomes[key] = f"{outcomes[key]} ${order.notional:,.0f} · {status}" if order.kind == "buy" \
            else f"{outcomes[key]} · {status}"
    for s in queued:
        outcomes.setdefault((s["news_id"], s["symbol"]), "En cola: mercado cerrado")
    if not cfg.trade_crypto:
        for s in enriched:
            if s["asset"] and s["asset"].get("class") == "crypto":
                outcomes.setdefault((s["news_id"], s["symbol"]), "Ignorada: cripto desactivado")

    # Registro de decisiones para el dashboard (una entrada por noticia analizada).
    by_news: dict[int, list] = {}
    for s in enriched:
        by_news.setdefault(s["news_id"], []).append({
            "symbol": s["symbol"], "action": s["action"], "confidence": s["confidence"],
            "impact": s["impact"], "rationale": s["rationale"],
            "outcome": outcomes.get((s["news_id"], s["symbol"]), ""),
        })
    # Las señales que salieron de la cola actualizan el resultado de su noticia ya publicada.
    for d in dash["decisions"]:
        for sig in d["signals"]:
            key = (d["news_id"], sig["symbol"])
            if key in outcomes and sig.get("outcome", "").startswith("En cola"):
                sig["outcome"] = outcomes[key]
    for n in analyzed:
        dash["decisions"].append({
            "t": n.get("created_at"), "news_id": n["id"], "headline": n.get("headline"),
            "url": n.get("url"), "source": n.get("source"), "symbols": n.get("symbols", []),
            "signals": by_news.get(n["id"], []),
        })

    # El cursor avanza hasta la noticia más vieja que quedó sin analizar por un error del
    # proveedor (para reintentarla), o hasta la más nueva si no hubo errores.
    analyzed_ids = {n["id"] for n in analyzed}
    left_ids = {n["id"] for n in news} - analyzed_ids
    if left_ids:
        state["news_cursor"] = min(n["created_at"] for n in news if n["id"] in left_ids)
    elif fresh:
        state["news_cursor"] = max(n["created_at"] for n in fresh)
    done = [n["id"] for n in fresh if n["id"] not in left_ids]
    state["seen_ids"] = (state["seen_ids"] + done)[-MAX_SEEN_IDS:]

    # 3) Datos para el dashboard. Si se enviaron órdenes, primero se espera a que Alpaca las
    # ejecute; si no, el dashboard mostraría la cuenta como estaba antes de operar.
    if any(t["status"] == "enviada" for t in trades) and not alpaca.wait_for_fills():
        run_log["errors"].append("Órdenes aún pendientes al guardar el dashboard")
    account = alpaca.account()
    positions = alpaca.positions()
    # Olvida posiciones que ya no existen, salvo las compradas en esta ejecución: la orden
    # de mercado puede tardar unos segundos en ejecutarse y aún no aparecer como posición.
    current = {norm(p["symbol"]) for p in positions}
    previous = {p["symbol"] for p in dash.get("positions", [])}
    for sym, opened in list(state["opened_at"].items()):
        if sym not in current and opened != iso(now):
            state["opened_at"].pop(sym)
            if sym in inactive:
                # La posición inactiva desapareció: Alpaca aplicó el canje o la liquidación.
                converted[sym] = {"opened_at": opened, "gone": iso(now)}
                print(f"{sym} ya no está en la cuenta (canje o liquidación)")
    for sym in [s for s in inactive if s not in state["opened_at"]]:
        inactive.pop(sym)
    # Acciones que aparecieron sin compra del bot justo tras un canje (p. ej. RKLB por IRDM):
    # el bot las adopta con la fecha de la original y les aplica las mismas reglas de salida.
    arrivals = sorted(current - previous - set(state["opened_at"]))
    adopted, state["converted"] = strategy.adopt_received(converted, arrivals, now)
    for sym, src in adopted.items():
        state["opened_at"][sym] = src["opened_at"]
        received[sym] = src["from"]
        print(f"{sym} llegó por el canje de {src['from']}; el bot la maneja como a {src['from']}")
    for sym in [s for s in received if s not in state["opened_at"]]:
        received.pop(sym)
    equity = float(account["equity"])
    dash.setdefault("starting_equity", equity)
    dash["equity_history"] = (dash["equity_history"] + [{"t": iso(now), "v": equity}])[-MAX_EQUITY_POINTS:]
    # El inicio se guarda aparte porque equity_history descarta los puntos más viejos.
    dash.setdefault("started_at", dash["equity_history"][0]["t"])
    # Si SPY no responde se conserva la comparación anterior.
    dash["benchmark"] = alpaca.benchmark(BENCHMARK, dash["started_at"]) or dash.get("benchmark")
    dash["decisions"] = dash["decisions"][-MAX_DECISIONS:]
    dash["trades"] = (dash["trades"] + trades)[-MAX_TRADES:]
    dash["runs"] = (dash["runs"] + [run_log])[-MAX_RUNS:]
    dash.update({
        "updated_at": iso(now),
        "market_open": market_open,
        "dry_run": cfg.dry_run,
        "model": f"{cfg.analyzer} · {cfg.model}",
        "rules": {
            "min_confidence": cfg.min_confidence, "position_pct": cfg.position_pct,
            "max_positions": cfg.max_positions, "stop_loss_pct": cfg.stop_loss_pct,
            "take_profit_pct": cfg.take_profit_pct, "max_hold_days": cfg.max_hold_days,
            "max_daily_loss_pct": cfg.max_daily_loss_pct,
        },
        "account": {k: float(account.get(k) or 0) for k in ("equity", "cash", "last_equity", "buying_power")},
        "day_start_equity": day_start,
        "buys_halted": buys_halted,
        "pending": len(state["pending"]),
        "positions": [{
            "symbol": norm(p["symbol"]),
            "crypto": p.get("asset_class") == "crypto",
            "qty": float(p["qty"]),
            "avg_entry_price": float(p["avg_entry_price"]),
            "current_price": float(p["current_price"]),
            "market_value": float(p["market_value"]),
            "unrealized_pl": float(p["unrealized_pl"]),
            "unrealized_plpc": float(p["unrealized_plpc"]),
            "opened_at": state["opened_at"].get(norm(p["symbol"])),
            "note": (inactive.get(norm(p["symbol"])) or {}).get("reason")
            or (f"Recibida por el canje de {received[norm(p['symbol'])]}"
                if norm(p["symbol"]) in received else None),
        } for p in positions],
    })

    save_json(STATE_FILE, state)
    save_json(DASHBOARD_FILE, dash)
    print(json.dumps(run_log, ensure_ascii=False))


def main() -> None:
    try:
        run()
    except requests.RequestException as e:
        if not is_transient(e):
            raise
        # Alpaca no responde (p. ej. mantenimiento programado): no se guarda nada y la
        # próxima ejecución retoma desde el mismo estado. Queda como aviso, no como fallo.
        print(f"::warning::Alpaca no disponible, se omite esta ejecución: {e}")


if __name__ == "__main__":
    main()
