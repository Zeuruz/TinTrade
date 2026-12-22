import json
import os
import math
import urllib.request
from datetime import datetime, timezone

CONFIG_PATH = os.path.join(os.path.dirname(__file__), "..", "config", "instruments.json")
OUT_PATH = os.path.join(os.path.dirname(__file__), "..", "signals_latest.json")

def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)

def fetch_yahoo_chart(ticker, range_="3mo", interval="1d"):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range={range_}&interval={interval}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    result = data["chart"]["result"][0]
    closes = [c for c in result["indicators"]["quote"][0]["close"] if c is not None]
    meta = result["meta"]
    return meta.get("regularMarketPrice", closes[-1] if closes else 0), closes, meta.get("currency", "USD")

def fetch_usd_mxn():
    try:
        price, _, _ = fetch_yahoo_chart("MXN=X", range_="5d", interval="1d")
        if price and price > 10:
            return float(price)
    except Exception:
        pass
    return float(os.getenv("FX_USD_MXN", "20.0"))

def compute_support_signal(ticker, name, market, is_radar, cfg, fx_usd_mxn):
    try:
        price, closes, currency = fetch_yahoo_chart(ticker)
        if len(closes) < 20:
            return None
    except Exception as e:
        return {
            "ticker": ticker,
            "name": name,
            "market": market,
            "is_radar": is_radar,
            "status": "STALE",
            "error": str(e),
            "score": 0,
            "updated_at": datetime.now(timezone.utc).isoformat()
        }

    ma20 = sum(closes[-20:]) / 20.0
    low20 = min(closes[-20:])
    high20 = max(closes[-20:])
    span = max(high20 - low20, 0.01)
    pos_in_range = (price - low20) / span

    dist_ma20 = (price - ma20) / ma20
    score = int(max(10, min(95, round((1.0 - pos_in_range) * 70 + max(0, -dist_ma20) * 180))))

    prev_close = closes[-2] if len(closes) >= 2 else price
    day_change_pct = ((price - prev_close) / prev_close) * 100.0

    # Candado "cuchillo cayendo"
    if day_change_pct <= -8.0:
        status = "EN VIGILANCIA"
        note = f"Caída fuerte ({day_change_pct:.1f}% hoy). Esperar vela de confirmación antes de entrar."
    elif score >= 68:
        status = "COMPRAR TRAMO 1"
        note = f"Cerca de soporte de 20 días ({low20:.2f} {currency})."
    elif score >= 45:
        status = "ESPERAR"
        note = f"En zona media respecto al soporte ({low20:.2f} {currency})."
    else:
        status = "NO TOCAR"
        note = f"Sobreextendida cerca de máximos de 20 días ({high20:.2f} {currency})."

    price_mxn = price * fx_usd_mxn if currency == "USD" else price
    weekly_budget = cfg.get("weekly_budget_reference_mxn", 1000)
    recommended_shares = max(1, math.floor(weekly_budget / price_mxn)) if price_mxn > 0 else 0
    cost_mxn = recommended_shares * price_mxn

    if price_mxn > weekly_budget:
        qty_note = f"1 título ≈ ${price_mxn:,.0f} MXN (requiere +${price_mxn - weekly_budget:,.0f} MXN sobre el margen semanal)"
    else:
        qty_note = f"{recommended_shares} título(s) ≈ ${cost_mxn:,.0f} MXN (margen semanal ${weekly_budget:,.0f} MXN)"

    return {
        "ticker": ticker,
        "name": name,
        "market": market,
        "is_radar": is_radar,
        "price": round(price, 2),
        "currency": currency,
        "price_mxn_est": round(price_mxn, 2),
        "fx_usd_mxn": round(fx_usd_mxn, 2),
        "support_20d": round(low20, 2),
        "resistance_20d": round(high20, 2),
        "day_change_pct": round(day_change_pct, 2),
        "score": score,
        "status": status,
        "note": note,
        "qty_note": qty_note,
        "tranches": cfg.get("scaling_tranches", {}),
        "updated_at": datetime.now(timezone.utc).isoformat()
    }

def run_scan():
    cfg = load_config()
    fx_usd_mxn = fetch_usd_mxn()
    print(f"[TinTrade v{cfg['version']}] FX USD/MXN={fx_usd_mxn:.2f} | Base fija ({len(cfg['core_watchlist'])} activos)...")
    signals = []
    for item in cfg["core_watchlist"]:
        sig = compute_support_signal(item["ticker"], item["name"], item["market"], False, cfg, fx_usd_mxn)
        if sig:
            signals.append(sig)
            print(f"  - {item['ticker']}: score={sig['score']} status={sig['status']}")

    radar_cfg = cfg.get("radar", {})
    if radar_cfg.get("enabled"):
        max_new = radar_cfg.get("max_new_per_week", 3)
        radar_candidates = []
        print(f"[Radar] Evaluando {len(cfg.get('radar_pool', []))} candidatas (máx. {max_new} nuevas)...")
        for item in cfg.get("radar_pool", []):
            sig = compute_support_signal(item["ticker"], item["name"], item["market"], True, cfg, fx_usd_mxn)
            if sig and sig.get("score", 0) >= 45:
                radar_candidates.append(sig)
        radar_candidates.sort(key=lambda x: x["score"], reverse=True)
        signals.extend(radar_candidates[:max_new])

    signals.sort(key=lambda x: x["score"], reverse=True)
    for idx, s in enumerate(signals, start=1):
        s["rank"] = idx

    payload = {
        "version": cfg["version"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "fx_usd_mxn": round(fx_usd_mxn, 2),
        "capital_total_mxn": cfg["capital_total_mxn"],
        "weekly_budget_reference_mxn": cfg["weekly_budget_reference_mxn"],
        "excluded_positions": cfg["excluded_positions"],
        "signals": signals
    }
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    print(f"Listo: {len(signals)} señales guardadas en signals_latest.json")

if __name__ == "__main__":
    run_scan()
