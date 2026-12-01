"""Módulo de Indicadores e Sinais Quantitativos (FinceptTerminal + Vibe-Trading + AutoHedge).

Adapta indicadores técnicos e métricas de risco de cauda extraídos dos repositórios:
- `FinceptTerminal` (`qlib_feature_engineering.py`): ATR14, Volume Ratio, Bollinger %B,
  Stochastic %K/%D e Wilder ADX14 para medir força direcional.
- `Vibe-Trading` (`regime.py`): Kaufman Efficiency Ratio (`ER_20`) e máquina de estados
  de regime com histerese (Schmitt trigger) para suprimir oscilações espúrias.
- `AutoHedge` (`prompts.py` Quant/Risk Director): Historical VaR 95%, Expected Shortfall
  (CVaR 95%) em basis points para bloqueio de cascatas de alta variância.
"""

from __future__ import annotations

from dataclasses import dataclass
import numpy as np
import pandas as pd


@dataclass(frozen=True)
class QuantMarketContext:
    """Snapshot técnico/estatístico calculado causalmente sobre velas fechadas."""

    atr14: float
    atr_bps: float
    adx14: float
    plus_di: float
    minus_di: float
    er20: float
    vol_ratio: float
    bb_pct_b: float
    stoch_k: float
    stoch_d: float
    var95_bps: float
    cvar95_bps: float
    regime_state: str  # "RANGE_MEAN_REVERTING" | "CHOP_HIGH_VOL" | "TREND_CASCADE"


def compute_atr14(high: pd.Series, low: pd.Series, close: pd.Series, window: int = 14) -> pd.Series:
    """Average True Range (FinceptTerminal)."""
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(span=window, adjust=False).mean()


def compute_adx14(
    high: pd.Series, low: pd.Series, close: pd.Series, window: int = 14
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Wilder ADX14, +DI e -DI para detectar tendências direcionais fortes."""
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr_w = tr.ewm(alpha=1.0 / window, min_periods=window, adjust=False).mean()

    up_move = high.diff()
    dn_move = -low.diff()
    plus_dm = up_move.where((up_move > dn_move) & (up_move > 0), 0.0)
    minus_dm = dn_move.where((dn_move > up_move) & (dn_move > 0), 0.0)

    plus_di = 100.0 * (plus_dm.ewm(alpha=1.0 / window, min_periods=window, adjust=False).mean() / (atr_w + 1e-9))
    minus_di = 100.0 * (minus_dm.ewm(alpha=1.0 / window, min_periods=window, adjust=False).mean() / (atr_w + 1e-9))
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di + 1e-9)
    adx = dx.ewm(alpha=1.0 / window, min_periods=window, adjust=False).mean().fillna(20.0)
    return adx, plus_di.fillna(0.0), minus_di.fillna(0.0)


def compute_kaufman_er(close: pd.Series, window: int = 20) -> pd.Series:
    """Kaufman Efficiency Ratio (causal, usado na classificação de regime do Vibe-Trading)."""
    net_change = (close - close.shift(window)).abs()
    sum_abs = close.diff().abs().rolling(window).sum()
    return (net_change / (sum_abs + 1e-9)).clip(0.0, 1.0).fillna(0.25)


def detect_hysteresis_regime(
    adx_series: pd.Series,
    er_series: pd.Series,
    atr_bps_series: pd.Series,
    enter_adx: float = 35.0,
    exit_adx: float = 28.0,
    enter_er: float = 0.55,
    high_vol_atr_bps: float = 42.0,
) -> pd.Series:
    """Máquina de estados com histerese (adaptada de `Vibe-Trading/regime.py`).

    Entra em `TREND_CASCADE` quando `ADX >= enter_adx` (ou `ER >= enter_er` com `ADX >= 28`)
    e só sai quando `ADX <= exit_adx`, suprimindo trocas falsas no limiar.
    """
    adx_arr = adx_series.to_numpy(dtype=float)
    er_arr = er_series.to_numpy(dtype=float)
    atr_arr = atr_bps_series.to_numpy(dtype=float)

    states: list[str] = []
    in_cascade = False
    for adx_v, er_v, atr_v in zip(adx_arr, er_arr, atr_arr):
        if np.isnan(adx_v):
            states.append("TREND_CASCADE" if in_cascade else "RANGE_MEAN_REVERTING")
            continue
        if not in_cascade and (adx_v >= enter_adx or (er_v >= enter_er and adx_v >= exit_adx)):
            in_cascade = True
        elif in_cascade and adx_v <= exit_adx and er_v < enter_er:
            in_cascade = False

        if in_cascade:
            states.append("TREND_CASCADE")
        elif not np.isnan(atr_v) and atr_v >= high_vol_atr_bps:
            states.append("CHOP_HIGH_VOL")
        else:
            states.append("RANGE_MEAN_REVERTING")

    return pd.Series(states, index=adx_series.index)


def compute_historical_var_cvar_bps(
    close: pd.Series, window: int = 60, alpha: float = 0.05
) -> tuple[pd.Series, pd.Series]:
    """VaR 95% e Expected Shortfall (CVaR 95%) históricos em basis points (AutoHedge / Vibe-Trading)."""
    rets = close.pct_change().fillna(0.0)
    var_q = -rets.rolling(window, min_periods=20).quantile(alpha) * 10000.0

    def _es(arr: np.ndarray) -> float:
        if len(arr) < 20:
            return 0.0
        q = np.quantile(arr, alpha)
        tail = arr[arr <= q]
        return float(-np.mean(tail) * 10000.0) if len(tail) > 0 else float(-q * 10000.0)

    cvar = rets.rolling(window, min_periods=20).apply(_es, raw=True)
    return var_q.clip(lower=0.0).fillna(0.0), cvar.clip(lower=0.0).fillna(0.0)


def enrich_fincept_vibe_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Adiciona ao DataFrame OHLCV as colunas quantitativas sem mutar o original."""
    if df is None or df.empty:
        return df

    out = df.copy()
    close = out["close"].astype(float)
    high = out["high"].astype(float)
    low = out["low"].astype(float)
    vol = out["vol"].astype(float) if "vol" in out.columns else pd.Series(1.0, index=out.index)

    out["atr14"] = compute_atr14(high, low, close, window=14)
    out["atr_bps"] = (out["atr14"] / (close + 1e-9)) * 10000.0

    adx, plus_di, minus_di = compute_adx14(high, low, close, window=14)
    out["adx14"] = adx
    out["plus_di"] = plus_di
    out["minus_di"] = minus_di

    out["er20"] = compute_kaufman_er(close, window=20)
    out["vol_ratio"] = (vol / (vol.rolling(20).mean() + 1e-9)).fillna(1.0)

    bb_mid = close.rolling(20).mean()
    bb_std = close.rolling(20).std()
    bb_lo = bb_mid - 2.0 * bb_std
    bb_hi = bb_mid + 2.0 * bb_std
    out["bb_pct_b"] = ((close - bb_lo) / ((bb_hi - bb_lo) + 1e-9)).fillna(0.5)

    lo14 = low.rolling(14).min()
    hi14 = high.rolling(14).max()
    out["stoch_k"] = (100.0 * (close - lo14) / ((hi14 - lo14) + 1e-9)).fillna(50.0)
    out["stoch_d"] = out["stoch_k"].rolling(3).mean().fillna(50.0)

    var95, cvar95 = compute_historical_var_cvar_bps(close, window=60, alpha=0.05)
    out["var95_bps"] = var95
    out["cvar95_bps"] = cvar95

    out["regime_state"] = detect_hysteresis_regime(out["adx14"], out["er20"], out["atr_bps"])
    return out


def extract_latest_context(df: pd.DataFrame, bar_offset: int = -2) -> QuantMarketContext | None:
    """Extrai o contexto quantitativo da última vela fechada (`iloc[-2]` por padrão causal)."""
    if df is None or len(df) < 30:
        return None
    enriched = enrich_fincept_vibe_columns(df) if "adx14" not in df.columns else df
    idx = bar_offset if abs(bar_offset) <= len(enriched) else -1
    row = enriched.iloc[idx]
    return QuantMarketContext(
        atr14=round(float(row["atr14"]), 2),
        atr_bps=round(float(row["atr_bps"]), 2),
        adx14=round(float(row["adx14"]), 2),
        plus_di=round(float(row["plus_di"]), 2),
        minus_di=round(float(row["minus_di"]), 2),
        er20=round(float(row["er20"]), 4),
        vol_ratio=round(float(row["vol_ratio"]), 3),
        bb_pct_b=round(float(row["bb_pct_b"]), 3),
        stoch_k=round(float(row["stoch_k"]), 2),
        stoch_d=round(float(row["stoch_d"]), 2),
        var95_bps=round(float(row["var95_bps"]), 2),
        cvar95_bps=round(float(row["cvar95_bps"]), 2),
        regime_state=str(row["regime_state"]),
    )
