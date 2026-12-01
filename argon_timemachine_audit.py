"""Auditoria histórica (Setup Replay) e Calibração Quantitativa do Argon Quant.

Suporta extração paginada de até ~6.000 candles `Min5` (~21 dias) da MEXC,
cálculo de métricas institucionais (Win Rate, Profit Factor, Max Drawdown,
Expectativa Matemática segregada por LONG e SHORT) e comparação direta entre
o Baseline Argon v4.0 e o Pipeline Calibrado (`TrendGuard + |Z|>=1.85 + Stage1`).
"""

from __future__ import annotations

import time
from typing import Any

import numpy as np
import pandas as pd
import requests

from intel_feeds import BASE_CONTRACT_URL
from fincept_indicators import enrich_fincept_vibe_columns


def fetch_mexc_5m_df(symbol: str = "BTC_USDT", max_bars: int = 2000) -> pd.DataFrame:
    """Busca candles Min5 da MEXC (com paginação automática se max_bars > 2000)."""
    pages = max(1, (max_bars + 1999) // 2000)
    chunks: list[pd.DataFrame] = []
    end_ts = int(time.time())

    for page_idx in range(pages):
        params: dict[str, Any] = {"interval": "Min5"}
        if pages > 1 or page_idx > 0:
            params["end"] = end_ts
            params["start"] = end_ts - 2000 * 300

        resp = requests.get(
            f"{BASE_CONTRACT_URL}/api/v1/contract/kline/{symbol}",
            params=params,
            timeout=8,
        ).json()
        data = resp.get("data", {})
        times = data.get("time", [])
        if not times:
            break

        df_chunk = pd.DataFrame({
            "time": [int(x) for x in times],
            "open": [float(x) for x in data.get("open", [])],
            "high": [float(x) for x in data.get("high", [])],
            "low": [float(x) for x in data.get("low", [])],
            "close": [float(x) for x in data.get("close", [])],
            "vol": [float(x) for x in data.get("vol", [])],
        })
        chunks.append(df_chunk)
        end_ts = int(times[0]) - 300
        if len(times) < 100:
            break

    if not chunks:
        return pd.DataFrame()

    df = (
        pd.concat(chunks, ignore_index=True)
        .drop_duplicates(subset=["time"])
        .sort_values("time")
        .tail(max_bars)
        .reset_index(drop=True)
    )
    return enrich_argon_indicators(df)


def enrich_argon_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Calcula EMAs, RSI14 Wilder, Z-Score 20, Canal 50v e inclinação EMA200."""
    if df.empty:
        return df
    df = df.copy()
    df["ema9"] = df["close"].ewm(span=9, adjust=False).mean()
    df["ema21"] = df["close"].ewm(span=21, adjust=False).mean()
    df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()
    df["ema200"] = df["close"].ewm(span=200, adjust=False).mean()
    df["ema200_slope_1h"] = df["ema200"] - df["ema200"].shift(12)

    delta = df["close"].diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    df["rsi14"] = 100 - (100 / (1 + gain / loss.replace(0, 1e-6)))

    bb_mid = df["close"].rolling(20).mean()
    bb_std = df["close"].rolling(20).std()
    df["z20"] = (df["close"] - bb_mid) / (bb_std + 1e-6)

    hi50 = df["high"].rolling(50).max()
    lo50 = df["low"].rolling(50).min()
    df["pos50"] = (df["close"] - lo50) / (hi50 - lo50 + 1e-6)
    df["dist50"] = df["close"] - df["ema50"]

    df["z20_min3"] = df["z20"].shift(1).rolling(3).min()
    df["z20_max3"] = df["z20"].shift(1).rolling(3).max()
    df["rsi_min3"] = df["rsi14"].shift(1).rolling(3).min()
    df["rsi_max3"] = df["rsi14"].shift(1).rolling(3).max()
    df["pos50_min3"] = df["pos50"].shift(1).rolling(3).min()
    df["pos50_max3"] = df["pos50"].shift(1).rolling(3).max()
    df = enrich_fincept_vibe_columns(df)
    return df.dropna().reset_index(drop=True)


def _compute_side_metrics(pnls: list[float]) -> dict[str, float | int]:
    n = len(pnls)
    if n == 0:
        return {
            "n_trades": 0,
            "wins": 0,
            "losses": 0,
            "win_rate": 0.0,
            "total_net_pnl": 0.0,
            "ev_per_trade": 0.0,
            "profit_factor": 0.0,
            "max_drawdown": 0.0,
        }
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = (gross_win / gross_loss) if gross_loss > 1e-9 else (99.0 if gross_win > 0 else 0.0)
    cum = np.cumsum(pnls)
    peaks = np.maximum.accumulate(np.insert(cum, 0, 0.0))[1:]
    mdd = float(np.max(peaks - cum)) if len(cum) > 0 else 0.0
    return {
        "n_trades": n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round((len(wins) / n) * 100.0, 1),
        "total_net_pnl": round(float(sum(pnls)), 4),
        "ev_per_trade": round(float(np.mean(pnls)), 4),
        "profit_factor": round(float(pf), 2),
        "max_drawdown": round(mdd, 4),
    }


def replay_argon_signals(
    df: pd.DataFrame,
    tp_pts: float = 500.0,
    sl_pts: float = 420.0,
    stage1_trigger: float = 350.0,
    stage1_lock: float = 200.0,
    stage2_trigger: float = 430.0,
    stage2_lock: float = 320.0,
    contract_vol: int = 2,
    fee_rate: float = 0.0008,
    cooldown_bars: int = 6,
    z_threshold: float = 1.65,
    rsi_oversold: float = 36.0,
    rsi_overbought: float = 64.0,
    trend_guard: bool = False,
    max_adx: float | None = None,
    max_var95_bps: float | None = None,
    min_atr_pts: float = 0.0,
) -> dict[str, Any]:
    """Reproduz historicamente sinais Argon nos candles recebidos com métricas completas."""
    if "ema200" not in df.columns or "ema200_slope_1h" not in df.columns or "adx14" not in df.columns:
        df = enrich_argon_indicators(df)

    vol_btc = contract_vol * 0.0001
    trades: list[dict[str, Any]] = []
    skip_until_idx = -1

    for i in range(1, len(df) - 1):
        if i < skip_until_idx:
            continue

        prev_bar = df.iloc[i - 1]
        closed_bar = df.iloc[i]

        ema9 = float(closed_bar["ema9"])
        dist50 = float(closed_bar["dist50"])
        vs200 = float(closed_bar["close"] - closed_bar["ema200"])
        slope1h = float(closed_bar["ema200_slope_1h"])
        z_min3 = float(closed_bar["z20_min3"])
        z_max3 = float(closed_bar["z20_max3"])
        r_min3 = float(closed_bar["rsi_min3"])
        r_max3 = float(closed_bar["rsi_max3"])

        oversold = (
            z_min3 <= -z_threshold
            and r_min3 <= rsi_oversold
            and float(closed_bar["pos50_min3"]) <= 0.20
        )
        overbought = (
            z_max3 >= z_threshold
            and r_max3 >= rsi_overbought
            and float(closed_bar["pos50_max3"]) >= 0.80
        )
        cross_up = (
            float(prev_bar["close"]) <= float(prev_bar["ema9"])
            and float(closed_bar["close"]) > ema9
            and float(closed_bar["close"]) > float(closed_bar["open"])
            and float(closed_bar["close"]) > float(prev_bar["high"])
        )
        cross_dn = (
            float(prev_bar["close"]) >= float(prev_bar["ema9"])
            and float(closed_bar["close"]) < ema9
            and float(closed_bar["close"]) < float(closed_bar["open"])
            and float(closed_bar["close"]) < float(prev_bar["low"])
        )

        side = None
        if oversold and cross_up and (-290.0 <= dist50 <= -55.0):
            if trend_guard and vs200 < -150.0 and slope1h < -25.0 and r_min3 > 31.5 and dist50 > -230.0:
                continue
            side = "LONG"
        elif overbought and cross_dn and (55.0 <= dist50 <= 290.0):
            if trend_guard and vs200 > 150.0 and slope1h > 25.0 and r_max3 < 68.5 and dist50 < 230.0:
                continue
            side = "SHORT"
        if side is None:
            continue

        if max_adx is not None and float(closed_bar.get("adx14", 0.0)) > max_adx:
            continue
        if max_var95_bps is not None and float(closed_bar.get("var95_bps", 0.0)) > max_var95_bps:
            continue
        if min_atr_pts > 0.0 and float(closed_bar.get("atr14", 0.0)) < min_atr_pts:
            continue

        entry = float(closed_bar["close"])
        is_long = side == "LONG"
        sl = (entry - sl_pts) if is_long else (entry + sl_pts)
        tp = (entry + tp_pts) if is_long else (entry - tp_pts)
        stage = 0
        exit_price = entry
        exit_reason = "OPEN_END"
        exit_idx = len(df) - 1

        max_idx = min(len(df), i + 1 + 96)
        for j in range(i + 1, max_idx):
            bar = df.iloc[j]
            hi = float(bar["high"])
            lo = float(bar["low"])
            if is_long:
                if lo <= sl:
                    exit_price = sl
                    exit_reason = f"STAGE{stage}" if stage > 0 else "SL"
                    exit_idx = j
                    break
                mv = hi - entry
                if stage < 2 and mv >= stage2_trigger:
                    sl = entry + stage2_lock
                    stage = 2
                elif stage < 1 and mv >= stage1_trigger:
                    sl = entry + stage1_lock
                    stage = 1
                if hi >= tp:
                    exit_price = tp
                    exit_reason = "TP"
                    exit_idx = j
                    break
            else:
                if hi >= sl:
                    exit_price = sl
                    exit_reason = f"STAGE{stage}" if stage > 0 else "SL"
                    exit_idx = j
                    break
                mv = entry - lo
                if stage < 2 and mv >= stage2_trigger:
                    sl = entry - stage2_lock
                    stage = 2
                elif stage < 1 and mv >= stage1_trigger:
                    sl = entry - stage1_lock
                    stage = 1
                if lo <= tp:
                    exit_price = tp
                    exit_reason = "TP"
                    exit_idx = j
                    break
        else:
            exit_idx = max_idx - 1
            exit_price = float(df.iloc[exit_idx]["close"])
            exit_reason = "TIME"

        fee = ((entry + exit_price) * vol_btc) * fee_rate
        gross = ((exit_price - entry) if is_long else (entry - exit_price)) * vol_btc
        net = gross - fee
        trades.append({
            "side": side,
            "entry": entry,
            "exit": exit_price,
            "reason": exit_reason,
            "net_pnl": round(net, 4),
            "z_ext3": round(z_min3 if is_long else z_max3, 2),
            "rsi_ext3": round(r_min3 if is_long else r_max3, 1),
            "dist50": round(dist50, 1),
            "vs200": round(vs200, 1),
            "slope1h": round(slope1h, 1),
        })
        skip_until_idx = exit_idx + cooldown_bars

    all_pnls = [float(t["net_pnl"]) for t in trades]
    long_pnls = [float(t["net_pnl"]) for t in trades if t["side"] == "LONG"]
    short_pnls = [float(t["net_pnl"]) for t in trades if t["side"] == "SHORT"]

    tot = _compute_side_metrics(all_pnls)
    return {
        "bars": len(df),
        "n_trades": tot["n_trades"],
        "wins": tot["wins"],
        "losses": tot["losses"],
        "win_rate": tot["win_rate"],
        "total_net_pnl": tot["total_net_pnl"],
        "ev_per_trade": tot["ev_per_trade"],
        "profit_factor": tot["profit_factor"],
        "max_drawdown": tot["max_drawdown"],
        "by_side": {
            "LONG": _compute_side_metrics(long_pnls),
            "SHORT": _compute_side_metrics(short_pnls),
        },
        "trades": trades,
    }


if __name__ == "__main__":
    df5 = fetch_mexc_5m_df(max_bars=6000)
    print(f"Candles Min5 analisados: {len(df5)} (~{len(df5)*5/60/24:.1f} dias)")
    for label, kw in [
        ("1. Baseline Argon v4.0 (Z>=1.65, sem TrendGuard)", dict()),
        ("2. Calibrado v4.2 (Z>=1.85 + TrendGuard EMA200)", dict(z_threshold=1.85, trend_guard=True)),
        (
            "3. Calibrado v4.2 + Stage1 Rápida (+300->+210)",
            dict(z_threshold=1.85, trend_guard=True, stage1_trigger=300.0, stage1_lock=210.0),
        ),
    ]:
        res = replay_argon_signals(df5, **kw)
        lg = res["by_side"]["LONG"]
        sh = res["by_side"]["SHORT"]
        print(
            f"\n{label}:\n"
            f"  TOTAL: {res['n_trades']} trades | {res['wins']}V-{res['losses']}D ({res['win_rate']}% WR) | "
            f"PF: {res['profit_factor']:.2f} | MDD: ${res['max_drawdown']:.4f} | EV: ${res['ev_per_trade']:+.4f} | PnL: ${res['total_net_pnl']:+.4f}\n"
            f"  LONG : {lg['n_trades']} trades | {lg['wins']}V-{lg['losses']}D ({lg['win_rate']}% WR) | "
            f"PF: {lg['profit_factor']:.2f} | MDD: ${lg['max_drawdown']:.4f} | EV: ${lg['ev_per_trade']:+.4f} | PnL: ${lg['total_net_pnl']:+.4f}\n"
            f"  SHORT: {sh['n_trades']} trades | {sh['wins']}V-{sh['losses']}D ({sh['win_rate']}% WR) | "
            f"PF: {sh['profit_factor']:.2f} | MDD: ${sh['max_drawdown']:.4f} | EV: ${sh['ev_per_trade']:+.4f} | PnL: ${sh['total_net_pnl']:+.4f}"
        )
