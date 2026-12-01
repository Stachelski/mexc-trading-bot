"""Adaptação para Futuros MEXC das skills do repo `day-trader-skill`.

Implementa dois plugins reais acopláveis ao `BearDevilAdvocate`:
1. `MexcTimeMachinePlugin` (inspirado em `trader-timemachine`):
   Simula N cenários Monte Carlo sobre retornos reais de barras 5m da MEXC
   usando EXATAMENTE a matemática do Argon v4.0 (TP +500, SL -420, Trava 1 +350->+200,
   Trava 2 +430->+320 e taxa taker real), além de replay histórico nos últimos candles.
2. `MexcRiskGatePlugin` (inspirado em `trader-risk`):
   Lê em modo somente leitura o `trading_memory.db` para impor travas duras de
   risco diário, limite de trades no dia e freio após sequência de stops.
"""

from __future__ import annotations

import random
import sqlite3
import statistics
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import requests

from argon_timemachine_audit import fetch_mexc_5m_df, replay_argon_signals
from bear_devil_advocate import CandidateSignal
from fincept_indicators import QuantMarketContext, extract_latest_context
from intel_feeds import BASE_CONTRACT_URL, IntelSnapshot

ARGON_DB_PATH = Path(r"C:\Users\Caio\binance-trading-bot\trading_memory.db")


@dataclass
class TimeMachineResult:
    bars_sampled: int
    replays: int
    p_tp: float
    p_stage2: float
    p_stage1: float
    p_sl: float
    p_timeout: float
    win_rate_net_positive: float
    expected_net_usdt: float
    expected_r: float
    verdict_label: str


def fetch_mexc_klines_ratios(
    symbol: str = "BTC_USDT",
    interval: str = "Min5",
    limit_bars: int = 800,
) -> list[tuple[float, float, float]]:
    """Busca candles recentes da MEXC e retorna lista de (hi_ratio, lo_ratio, close_ratio).

    Cada barra vira multiplicadores relativos ao seu open/prev_close para
    preservar a amplitude real dos pavios e da volatilidade de 5m da MEXC.
    """
    resp = requests.get(
        f"{BASE_CONTRACT_URL}/api/v1/contract/kline/{symbol}",
        params={"interval": interval},
        timeout=8,
    ).json()
    if not resp or not resp.get("success"):
        return []

    data = resp.get("data", {})
    opens = [float(x) for x in data.get("open", [])[-limit_bars:]]
    highs = [float(x) for x in data.get("high", [])[-limit_bars:]]
    lows = [float(x) for x in data.get("low", [])[-limit_bars:]]
    closes = [float(x) for x in data.get("close", [])[-limit_bars:]]

    ratios: list[tuple[float, float, float]] = []
    for o, h, l, c in zip(opens, highs, lows, closes):
        if o <= 0:
            continue
        ratios.append((h / o, l / o, c / o))
    return ratios


def simulate_argon_ladder(
    ratios: list[tuple[float, float, float]],
    entry_price: float,
    side: str,
    tp_pts: float = 500.0,
    sl_pts: float = 420.0,
    stage1_trigger: float = 350.0,
    stage1_lock: float = 200.0,
    stage2_trigger: float = 430.0,
    stage2_lock: float = 320.0,
    contract_vol: int = 2,
    taker_fee_rate: float = 0.0008,
    horizon_bars: int = 96,  # 96 velas de 5m = 8 horas (mesmo Time Exit do Argon v4.0)
    replays: int = 2000,
    seed: int = 42,
) -> TimeMachineResult | None:
    """Executa simulação Monte Carlo respeitando a escada e taxa real da MEXC."""
    if len(ratios) < 50 or entry_price <= 0:
        return None

    is_long = side.upper() == "LONG"
    vol_btc = contract_vol * 0.0001
    round_trip_fee = entry_price * vol_btc * taker_fee_rate * 2.0
    max_risk_usdt = (sl_pts * vol_btc) + round_trip_fee

    rng = random.Random(seed)
    choice = rng.choice

    counts = {"TP": 0, "STAGE2": 0, "STAGE1": 0, "SL": 0, "TIME": 0}
    net_pnls: list[float] = []
    r_multiples: list[float] = []

    for _ in range(replays):
        price = entry_price
        sl_price = (entry_price - sl_pts) if is_long else (entry_price + sl_pts)
        tp_price = (entry_price + tp_pts) if is_long else (entry_price - tp_pts)
        stage = 0
        exit_price = price
        outcome = "TIME"

        for _bar in range(horizon_bars):
            hi_r, lo_r, cl_r = choice(ratios)
            bar_hi = price * hi_r
            bar_lo = price * lo_r
            bar_cl = price * cl_r

            if is_long:
                # Conservador: verifica stop antes de alvo dentro da mesma barra
                if bar_lo <= sl_price:
                    exit_price = sl_price
                    outcome = f"STAGE{stage}" if stage > 0 else "SL"
                    break
                best_move = bar_hi - entry_price
                if stage < 2 and best_move >= stage2_trigger:
                    sl_price = entry_price + stage2_lock
                    stage = 2
                elif stage < 1 and best_move >= stage1_trigger:
                    sl_price = entry_price + stage1_lock
                    stage = 1
                if bar_hi >= tp_price:
                    exit_price = tp_price
                    outcome = "TP"
                    break
            else:
                if bar_hi >= sl_price:
                    exit_price = sl_price
                    outcome = f"STAGE{stage}" if stage > 0 else "SL"
                    break
                best_move = entry_price - bar_lo
                if stage < 2 and best_move >= stage2_trigger:
                    sl_price = entry_price - stage2_lock
                    stage = 2
                elif stage < 1 and best_move >= stage1_trigger:
                    sl_price = entry_price - stage1_lock
                    stage = 1
                if bar_lo <= tp_price:
                    exit_price = tp_price
                    outcome = "TP"
                    break

            price = bar_cl
        else:
            exit_price = price

        counts[outcome] += 1
        gross = ((exit_price - entry_price) if is_long else (entry_price - exit_price)) * vol_btc
        net = gross - round_trip_fee
        net_pnls.append(net)
        r_multiples.append(net / max_risk_usdt if max_risk_usdt > 0 else 0.0)

    wins = sum(1 for x in net_pnls if x > 0)
    ev = statistics.mean(net_pnls)
    avg_r = statistics.mean(r_multiples)
    win_rate = wins / replays

    if ev >= 0.005:
        label = "EV POSITIVO (Vantagem matemática nas barras recentes)"
    elif ev > -0.005:
        label = "EMPATE / COIN FLIP (A taxa come quase todo o retorno)"
    else:
        label = "EV NEGATIVO (Volatilidade atual favorece o Stop antes do Alvo)"

    return TimeMachineResult(
        bars_sampled=len(ratios),
        replays=replays,
        p_tp=round(counts["TP"] / replays, 4),
        p_stage2=round(counts["STAGE2"] / replays, 4),
        p_stage1=round(counts["STAGE1"] / replays, 4),
        p_sl=round(counts["SL"] / replays, 4),
        p_timeout=round(counts["TIME"] / replays, 4),
        win_rate_net_positive=round(win_rate, 4),
        expected_net_usdt=round(ev, 5),
        expected_r=round(avg_r, 3),
        verdict_label=label,
    )


class MexcTimeMachinePlugin:
    """Plugin Time Machine (Replay Condicional Argon + Monte Carlo 5m MEXC).

    Combina o `history_replay` do setup exato por lado (`LONG` vs `SHORT`)
    nos últimos ~1.950 candles Min5 com a simulação Monte Carlo de volatilidade.
    """

    name = "TimeMachineMEXC"

    def __init__(
        self,
        min_setup_ev_usdt: float = -0.010,
        min_setup_trades: int = 3,
        replays: int = 1200,
        use_calibrated_replay: bool = True,
        calibrated_z_threshold: float = 1.85,
        calibrated_max_adx: float | None = 35.0,
        calibrated_max_var95_bps: float | None = 27.0,
    ) -> None:
        self.min_setup_ev_usdt = min_setup_ev_usdt
        self.min_setup_trades = min_setup_trades
        self.replays = replays
        self.use_calibrated_replay = use_calibrated_replay
        self.calibrated_z_threshold = calibrated_z_threshold
        self.calibrated_max_adx = calibrated_max_adx
        self.calibrated_max_var95_bps = calibrated_max_var95_bps
        self._cached_df: pd.DataFrame | None = None
        self._cached_ratios: list[tuple[float, float, float]] = []
        self._cached_setup_replay: dict[str, Any] | None = None

    def load_market_history(self, symbol: str = "BTC_USDT") -> None:
        df = fetch_mexc_5m_df(symbol=symbol, max_bars=2000)
        self._cached_df = df
        if len(df) >= 60:
            if self.use_calibrated_replay:
                self._cached_setup_replay = replay_argon_signals(
                    df,
                    tp_pts=800.0,
                    sl_pts=420.0,
                    stage1_trigger=450.0,
                    stage1_lock=280.0,
                    stage2_trigger=620.0,
                    stage2_lock=450.0,
                    fee_rate=0.0002,
                    z_threshold=self.calibrated_z_threshold,
                    trend_guard=True,
                    max_adx=self.calibrated_max_adx,
                    max_var95_bps=self.calibrated_max_var95_bps,
                )
            else:
                self._cached_setup_replay = replay_argon_signals(df)
        else:
            self._cached_setup_replay = None
        self._cached_ratios = [
            (float(r.high) / float(r.open), float(r.low) / float(r.open), float(r.close) / float(r.open))
            for r in df.tail(800).itertuples()
            if float(r.open) > 0
        ]

    def evaluate(
        self, signal: CandidateSignal, snapshot: IntelSnapshot
    ) -> tuple[list[str], list[str], float]:
        if self._cached_df is None:
            self.load_market_history(signal.symbol)

        vetos: list[str] = []
        support: list[str] = []
        delta = 0.0
        is_trend_mode = "Trend" in (signal.strategy_name or "")
        deep_capitulation = (
            signal.z20_ext3 is not None
            and abs(signal.z20_ext3) >= 2.15
            and signal.rsi_ext3 is not None
            and (signal.rsi_ext3 <= 28.0 or signal.rsi_ext3 >= 72.0)
        )

        # 1. Replay histórico condicional (evitando auto-bloqueio retrovisor em capitulação real ou modo Trend)
        if self._cached_setup_replay:
            all_trades = self._cached_setup_replay.get("trades", [])
            side_trades = [t for t in all_trades if t["side"] == signal.side.upper()]
            n = len(side_trades)
            if n >= self.min_setup_trades:
                wins = sum(1 for t in side_trades if float(t["net_pnl"]) > 0)
                total_net = sum(float(t["net_pnl"]) for t in side_trades)
                ev_side = total_net / n
                wr = (wins / n) * 100.0
                msg = (
                    f"Replay Argon {signal.side} ({len(self._cached_df)}v): "
                    f"{n} sinais | {wins}V-{n - wins}D ({wr:.1f}% WR) | "
                    f"EV={ev_side:+.4f}/trade (Total ${total_net:+.4f})"
                )
                if ev_side < self.min_setup_ev_usdt:
                    if is_trend_mode or deep_capitulation:
                        support.append(f"{msg} -> cautela retrovisora, mas liberado por modo Trend / capitulação profunda.")
                        delta -= 0.08
                    else:
                        vetos.append(f"{msg} -> expectativa negativa neste lado.")
                        delta -= 0.25
                elif ev_side >= 0.015:
                    support.append(f"{msg} -> lado com forte vantagem recente.")
                    delta += 0.12
                elif ev_side >= 0.0:
                    support.append(f"{msg} -> lado levemente positivo.")
                    delta += 0.03
                else:
                    support.append(f"{msg} -> perto do zero a zero após taxas.")
                    delta -= 0.02

        # 2. Monte Carlo de volatilidade bruta (contexto auxiliar, não veta sozinho setup bom)
        if len(self._cached_ratios) >= 50:
            mc = simulate_argon_ladder(
                ratios=self._cached_ratios,
                entry_price=signal.price,
                side=signal.side,
                replays=self.replays,
            )
            if mc is not None:
                mc_txt = (
                    f"MC volatilidade ({mc.replays}x): WR={mc.win_rate_net_positive*100:.1f}% "
                    f"[TP {mc.p_tp*100:.1f}% | SL {mc.p_sl*100:.1f}%] EV={mc.expected_net_usdt:+.4f}"
                )
                if mc.expected_net_usdt > 0.005:
                    support.append(mc_txt)
                    delta += 0.05
                elif mc.expected_net_usdt < -0.025:
                    delta -= 0.08

        return vetos, support, delta


class Ema200ContextPlugin:
    """Contexto macro de tendência 5m usando EMA200 + TrendGuard calibrado v4.2."""

    name = "EMA200Regime"

    def __init__(
        self,
        df_5m: pd.DataFrame | None = None,
        min_abs_z_ext3: float = 1.85,
        enable_trend_guard: bool = True,
    ) -> None:
        self._df_5m = df_5m
        self.min_abs_z_ext3 = min_abs_z_ext3
        self.enable_trend_guard = enable_trend_guard

    def update_df(self, df_5m: pd.DataFrame) -> None:
        self._df_5m = df_5m

    def evaluate(
        self, signal: CandidateSignal, snapshot: IntelSnapshot
    ) -> tuple[list[str], list[str], float]:
        vetos: list[str] = []
        support: list[str] = []
        delta = 0.0

        side = signal.side.upper()
        z_ext3 = signal.z20_ext3
        rsi_ext3 = signal.rsi_ext3 if signal.rsi_ext3 is not None else signal.rsi14
        is_trend_mode = "Trend" in (signal.strategy_name or "")

        # 1. Filtro de Exaustão Profunda (|Z_ext3| >= 1.85) apenas para sinais contrarian (Reversão)
        if z_ext3 is not None and not is_trend_mode:
            if side == "LONG" and z_ext3 > -self.min_abs_z_ext3:
                vetos.append(
                    f"Exaustão Z-Score rasa (Z_min3={z_ext3:.2f} > -{self.min_abs_z_ext3:.2f}): "
                    f"filtro calibrado exige |Z|>={self.min_abs_z_ext3:.2f} (43.8% WR na faixa rasa)."
                )
                delta -= 0.22
            elif side == "SHORT" and z_ext3 < self.min_abs_z_ext3:
                vetos.append(
                    f"Exaustão Z-Score rasa (Z_max3=+{z_ext3:.2f} < +{self.min_abs_z_ext3:.2f}): "
                    f"filtro calibrado exige |Z|>={self.min_abs_z_ext3:.2f} (43.8% WR na faixa rasa)."
                )
                delta -= 0.22
            else:
                support.append(
                    f"Exaustão Z-Score profunda confirmada (Z_ext3={z_ext3:+.2f}, limiar |Z|>={self.min_abs_z_ext3:.2f})."
                )
                delta += 0.05

        if self._df_5m is None or len(self._df_5m) < 20:
            return vetos, support, delta

        df = self._df_5m
        if "ema200" not in df.columns:
            ema200 = df["close"].ewm(span=200, adjust=False).mean()
        else:
            ema200 = df["ema200"]

        last_close = float(df["close"].iloc[-1])
        last_ema200 = float(ema200.iloc[-1])
        prev_ema200 = float(ema200.iloc[-13]) if len(ema200) >= 13 else float(ema200.iloc[0])
        slope_1h = last_ema200 - prev_ema200
        dist_200 = last_close - last_ema200

        if side == "LONG":
            if dist_200 > 0 and slope_1h > 0:
                support.append(f"A favor da macro EMA200 (+${dist_200:.0f}, inclinação +${slope_1h:.0f}/1h).")
                delta += 0.06
            elif dist_200 < -150.0 and slope_1h < -25.0:
                shallow_contra = (
                    self.enable_trend_guard
                    and (rsi_ext3 is not None and rsi_ext3 > 31.5)
                    and (signal.dist50 is None or signal.dist50 > -230.0)
                )
                if shallow_contra:
                    vetos.append(
                        f"TrendGuard EMA200: LONG raso contra queda forte ({dist_200:+.0f} vs EMA200, "
                        f"inclinação {slope_1h:+.0f}/1h) sem exaustão profunda (RSI={rsi_ext3:.1f} > 31.5)."
                    )
                    delta -= 0.22
                else:
                    support.append(
                        f"TrendGuard EMA200: repique contra-tendência autorizado por exaustão extrema "
                        f"(RSI={rsi_ext3 if rsi_ext3 is not None else 0.0:.1f}, dist50={signal.dist50 or 0.0:+.0f})."
                    )
                    delta -= 0.03
            elif dist_200 < 0 and slope_1h < -20.0:
                delta -= 0.05
        elif side == "SHORT":
            if dist_200 < 0 and slope_1h < 0:
                support.append(f"A favor da tendência de baixa EMA200 (${dist_200:+.0f}, inclinação ${slope_1h:+.0f}/1h).")
                delta += 0.06
            elif dist_200 > 150.0 and slope_1h > 25.0:
                shallow_contra = (
                    self.enable_trend_guard
                    and (rsi_ext3 is not None and rsi_ext3 < 68.5)
                    and (signal.dist50 is None or signal.dist50 < 230.0)
                )
                if shallow_contra:
                    vetos.append(
                        f"TrendGuard EMA200: SHORT raso contra alta forte (+{dist_200:.0f} vs EMA200, "
                        f"inclinação +{slope_1h:.0f}/1h) sem exaustão profunda (RSI={rsi_ext3:.1f} < 68.5)."
                    )
                    delta -= 0.22
                else:
                    support.append(
                        f"TrendGuard EMA200: venda contra-tendência autorizada por exaustão extrema "
                        f"(RSI={rsi_ext3 if rsi_ext3 is not None else 0.0:.1f}, dist50={signal.dist50 or 0.0:+.0f})."
                    )
                    delta -= 0.03
            elif dist_200 > 0 and slope_1h > 20.0:
                delta -= 0.05

        return vetos, support, delta


class MexcRiskGatePlugin:
    """Portão rígido de risco diário e sequência de stops (inspirado no `trader-risk`)."""

    name = "RiskGate"

    def __init__(
        self,
        db_path: Path = ARGON_DB_PATH,
        max_daily_loss_usdt: float = 0.35,
        max_trades_per_day: int = 8,
        max_consecutive_losses: int = 4,
        streak_cooldown_minutes: float = 90.0,
    ) -> None:
        self.db_path = db_path
        self.max_daily_loss_usdt = max_daily_loss_usdt
        self.max_trades_per_day = max_trades_per_day
        self.max_consecutive_losses = max_consecutive_losses
        self.streak_cooldown_minutes = streak_cooldown_minutes

    def read_risk_stats(self, symbol: str = "BTC_USDT") -> dict[str, float | int | None]:
        """Lê em modo somente leitura o desempenho de hoje e sequência de perdas."""
        if not self.db_path.exists():
            return {
                "today_trades": 0,
                "today_pnl": 0.0,
                "consecutive_losses": 0,
                "last_loss_age_min": None,
            }

        now_dt = datetime.now()
        today_prefix = now_dt.strftime("%Y-%m-%d")
        conn = sqlite3.connect(self.db_path)
        try:
            today_row = conn.execute(
                """
                SELECT COUNT(*), COALESCE(SUM(pnl), 0.0)
                FROM trades
                WHERE symbol = ? AND timestamp LIKE ?
                """,
                (symbol, f"{today_prefix}%"),
            ).fetchone()
            recent_outcomes = conn.execute(
                """
                SELECT outcome, timestamp FROM trades
                WHERE symbol = ?
                ORDER BY id DESC LIMIT 15
                """,
                (symbol,),
            ).fetchall()
        finally:
            conn.close()

        streak = 0
        last_loss_age_min: float | None = None
        for outcome, ts_str in recent_outcomes:
            if outcome == "LOSS":
                if streak == 0 and ts_str:
                    try:
                        loss_dt = datetime.strptime(str(ts_str)[:19], "%Y-%m-%d %H:%M:%S")
                        last_loss_age_min = max(0.0, (now_dt - loss_dt).total_seconds() / 60.0)
                    except Exception:
                        last_loss_age_min = None
                streak += 1
            else:
                break

        return {
            "today_trades": int(today_row[0] or 0),
            "today_pnl": float(today_row[1] or 0.0),
            "consecutive_losses": streak,
            "last_loss_age_min": last_loss_age_min,
        }

    def evaluate(
        self, signal: CandidateSignal, snapshot: IntelSnapshot
    ) -> tuple[list[str], list[str], float]:
        stats = self.read_risk_stats(signal.symbol)
        vetos: list[str] = []
        support: list[str] = []
        delta = 0.0

        today_pnl = float(stats["today_pnl"] or 0.0)
        today_trades = int(stats["today_trades"] or 0)
        streak = int(stats["consecutive_losses"] or 0)
        last_loss_age = stats.get("last_loss_age_min")

        if today_pnl <= -abs(self.max_daily_loss_usdt):
            vetos.append(
                f"Limite diário de perda atingido (${today_pnl:+.4f} <= -${self.max_daily_loss_usdt:.2f} USDT)."
            )
            delta -= 0.40

        if today_trades >= self.max_trades_per_day:
            vetos.append(
                f"Teto diário de operações atingido ({today_trades}/{self.max_trades_per_day} trades hoje)."
            )
            delta -= 0.30

        if streak >= self.max_consecutive_losses:
            if last_loss_age is not None and last_loss_age < self.streak_cooldown_minutes:
                wait_min = int(self.streak_cooldown_minutes - last_loss_age)
                vetos.append(
                    f"Sequência de {streak} LOSS seguidos (último há {last_loss_age:.0f}m): freio anti-cascata por +{wait_min}m."
                )
                delta -= 0.25
            else:
                support.append(
                    f"Streak anterior de {streak} LOSS já esfriou ({f'{last_loss_age:.0f}m' if last_loss_age is not None else 'histórico'}): operando com cautela."
                )
                delta -= 0.08
        elif streak == 0 and today_pnl >= 0:
            support.append(
                f"Risco limpo hoje ({today_trades} trades, PnL {today_pnl:+.4f} USDT, 0 stops em sequência)."
            )
            delta += 0.05
        else:
            support.append(
                f"Dentro do orçamento diário ({today_trades}/{self.max_trades_per_day} trades, PnL hoje {today_pnl:+.4f} USDT, streak LOSS={streak})."
            )

        return vetos, support, delta


class FinceptTechnicalPlugin:
    """Enriquece contexto técnico pré-entrada via FinceptTerminal (ADX14, %B, Volume Ratio)."""

    name = "FinceptTechnicals"

    def __init__(
        self,
        df_5m: pd.DataFrame | None = None,
        max_adx: float = 35.0,
        min_atr_pts: float = 25.0,
    ) -> None:
        self._df_5m = df_5m
        self.max_adx = max_adx
        self.min_atr_pts = min_atr_pts

    def update_df(self, df_5m: pd.DataFrame) -> None:
        self._df_5m = df_5m

    def evaluate(
        self, signal: CandidateSignal, snapshot: IntelSnapshot
    ) -> tuple[list[str], list[str], float]:
        ctx = extract_latest_context(self._df_5m) if self._df_5m is not None else None
        if ctx is None:
            return [], [], 0.0

        vetos: list[str] = []
        support: list[str] = []
        delta = 0.0
        side = signal.side.upper()
        is_trend_mode = "Trend" in (signal.strategy_name or "")
        effective_max_adx = max(self.max_adx, 38.0) if is_trend_mode else self.max_adx

        if ctx.adx14 > effective_max_adx:
            vetos.append(
                f"ADX14={ctx.adx14:.1f} > {effective_max_adx:.1f} (tendência direcional extrema): "
                "evita operar reversão contra cascata."
            )
            delta -= 0.22
        else:
            support.append(
                f"ADX14={ctx.adx14:.1f} <= {effective_max_adx:.1f} (regime compatível com {signal.strategy_name})."
            )
            delta += 0.04

        if side == "LONG" and ctx.bb_pct_b <= 0.15:
            support.append(f"Bollinger %B={ctx.bb_pct_b:.2f} confirma sobrevenda na banda inferior.")
            delta += 0.03
        elif side == "SHORT" and ctx.bb_pct_b >= 0.85:
            support.append(f"Bollinger %B={ctx.bb_pct_b:.2f} confirma sobrecompra na banda superior.")
            delta += 0.03

        if ctx.vol_ratio >= 1.25:
            support.append(f"Volume da reversão elevado ({ctx.vol_ratio:.2f}x média 20v).")
            delta += 0.03

        return vetos, support, delta


class AutoHedgeRiskGuardPlugin:
    """Camada de Proteção de Risco & Cobertura Dinâmica (inspirada em AutoHedge).

    Calcula Historical VaR 95% e Expected Shortfall (CVaR 95%) nas últimas 60 velas:
    - Bloqueia entradas em regime de risco de cauda extremo (`var95_bps > max_var95_bps`).
    - Emite nota técnica de gatilho de micro-hedge dinâmico (`-260 pts`) quando CVaR eleva.
    """

    name = "AutoHedgeGuard"

    def __init__(
        self,
        df_5m: pd.DataFrame | None = None,
        max_var95_bps: float = 27.0,
        hedge_advisory_atr_bps: float = 35.0,
    ) -> None:
        self._df_5m = df_5m
        self.max_var95_bps = max_var95_bps
        self.hedge_advisory_atr_bps = hedge_advisory_atr_bps

    def update_df(self, df_5m: pd.DataFrame) -> None:
        self._df_5m = df_5m

    def evaluate(
        self, signal: CandidateSignal, snapshot: IntelSnapshot
    ) -> tuple[list[str], list[str], float]:
        ctx = extract_latest_context(self._df_5m) if self._df_5m is not None else None
        if ctx is None:
            return [], [], 0.0

        vetos: list[str] = []
        support: list[str] = []
        delta = 0.0

        if ctx.var95_bps > self.max_var95_bps:
            vetos.append(
                f"VaR(95%)={ctx.var95_bps:.1f}bps > {self.max_var95_bps:.1f}bps "
                f"(CVaR={ctx.cvar95_bps:.1f}bps): risco de cauda elevado na MEXC."
            )
            delta -= 0.24
        else:
            hedge_note = (
                " | micro-hedge sugerido em -260pts (vol expandida)"
                if ctx.atr_bps >= self.hedge_advisory_atr_bps
                else ""
            )
            support.append(
                f"VaR(95%)={ctx.var95_bps:.1f}bps (CVaR={ctx.cvar95_bps:.1f}bps) dentro do teto AutoHedge{hedge_note}."
            )
            delta += 0.05

        return vetos, support, delta


class VibeRegimePlugin:
    """Detector de Regime com Histerese Schmitt-Trigger (Vibe-Trading)."""

    name = "VibeRegime"

    def __init__(self, df_5m: pd.DataFrame | None = None) -> None:
        self._df_5m = df_5m

    def update_df(self, df_5m: pd.DataFrame) -> None:
        self._df_5m = df_5m

    def evaluate(
        self, signal: CandidateSignal, snapshot: IntelSnapshot
    ) -> tuple[list[str], list[str], float]:
        ctx: QuantMarketContext | None = extract_latest_context(self._df_5m) if self._df_5m is not None else None
        if ctx is None:
            return [], [], 0.0

        if ctx.regime_state == "TREND_CASCADE":
            # Penaliza score forte em cascata direcional; combinado com TrendGuard/ADX filtra ruído
            return [], [f"Regime Vibe-Trading: TREND_CASCADE (ER={ctx.er20:.2f}, ADX={ctx.adx14:.1f})."], -0.10
        if ctx.regime_state == "CHOP_HIGH_VOL":
            return [], [f"Regime Vibe-Trading: CHOP_HIGH_VOL (ATR={ctx.atr_bps:.1f}bps, ER={ctx.er20:.2f})."], +0.02
        return [], [f"Regime Vibe-Trading: RANGE_MEAN_REVERTING (ER={ctx.er20:.2f}, ADX={ctx.adx14:.1f})."], +0.06


class DayTraderChecklistPlugin:
    """Checklist operacional de pré-entrada adaptado do repo `day-trader-skill`."""

    name = "DayTradeChecklist"

    def __init__(
        self,
        df_5m: pd.DataFrame | None = None,
        tp_pts: float = 500.0,
        sl_pts: float = 420.0,
        min_reward_risk: float = 1.0,
        min_atr_pts: float = 25.0,
        max_spread_bps: float = 5.0,
    ) -> None:
        self._df_5m = df_5m
        self.tp_pts = tp_pts
        self.sl_pts = sl_pts
        self.min_reward_risk = min_reward_risk
        self.min_atr_pts = min_atr_pts
        self.max_spread_bps = max_spread_bps

    def update_df(self, df_5m: pd.DataFrame) -> None:
        self._df_5m = df_5m

    def evaluate(
        self, signal: CandidateSignal, snapshot: IntelSnapshot
    ) -> tuple[list[str], list[str], float]:
        vetos: list[str] = []
        support: list[str] = []
        delta = 0.0

        rr = self.tp_pts / self.sl_pts if self.sl_pts > 0 else 0.0
        if rr < self.min_reward_risk:
            vetos.append(f"Reward:Risk {rr:.2f} abaixo do mínimo exigido ({self.min_reward_risk:.2f}).")
            delta -= 0.20

        if snapshot.microstructure is not None and snapshot.microstructure.spread_bps > self.max_spread_bps:
            vetos.append(
                f"Spread book elevado ({snapshot.microstructure.spread_bps:.2f}bps > {self.max_spread_bps:.2f}bps)."
            )
            delta -= 0.15

        ctx = extract_latest_context(self._df_5m) if self._df_5m is not None else None
        if ctx is not None:
            if ctx.atr14 < self.min_atr_pts:
                vetos.append(
                    f"Mercado sem amplitude (ATR14={ctx.atr14:.1f}pts < {self.min_atr_pts:.1f}pts): "
                    "taxa 0.16% corrói trades estagnados."
                )
                delta -= 0.18
            else:
                support.append(f"Checklist DayTrade OK: R:R={rr:.2f}, ATR14={ctx.atr14:.1f}pts.")
                delta += 0.02

        return vetos, support, delta
