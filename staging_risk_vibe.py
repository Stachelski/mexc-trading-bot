"""Módulo isolado de Staging (R2): AutoHedge & Vibe-Trading para Argon Quant.

IMPORTANTE (Regra de Segurança Operacional):
- Este módulo implementa os protótipos de detecção de regime de mercado
  (inspirado em HKUDS/Vibe-Trading) e dimensionamento dinâmico / hedge
  (inspirado em The-Swarm-Corporation/AutoHedge).
- Por padrão, TODAS as feature flags de produção iniciam DESATIVADAS (`False`),
  garantindo impacto zero sobre o loop de execução real do `mexc_gui_bot.py`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd

# Feature Flags globais (estritamente False por padrão em produção)
ENABLE_VIBE_REGIME_STAGING: bool = False
ENABLE_AUTOHEDGE_STAGING: bool = False


@dataclass
class VibeRegimeClassification:
    regime: str  # "MEAN_REVERTING_RANGE" | "DIRECTIONAL_CASCADE" | "HIGH_VOL_CHOP"
    efficiency_ratio: float
    atr_bps: float
    ema200_slope_1h: float
    recommended_z_cutoff: float
    recommended_stage1_trigger: float
    allow_contrarian_entries: bool
    rationale: str


@dataclass
class AutoHedgeSizingPlan:
    approved: bool
    base_contracts: int
    recommended_contracts: int
    kelly_fraction: float
    volatility_scalar: float
    max_risk_usdt: float
    hedge_trigger_pts: float | None
    hedge_contracts: int
    rationale: str


class VibeMarketRegimeDetectorStaging:
    """Classificador quantitativo de regime (inspirado na camada de regime do Vibe-Trading).

    Combina:
    1. Efficiency Ratio de Kaufman (`ER = |Close_t - Close_{t-n}| / sum(|Delta Close|)`):
       - `ER < 0.30`: Mercado lateral com forte reversão à média (ideal para Argon Contrarian).
       - `ER > 0.55`: Tendência direcional limpa / cascata (exige filtro `TrendGuard` rígido).
    2. Volatilidade normalizada (`ATR14 / Close` em basis points).
    3. Inclinação de 1h da `EMA200` (`slope_1h`).
    """

    def __init__(
        self,
        er_window: int = 20,
        cascade_er_threshold: float = 0.55,
        high_vol_atr_bps: float = 45.0,
        enabled: bool = ENABLE_VIBE_REGIME_STAGING,
    ) -> None:
        self.er_window = er_window
        self.cascade_er_threshold = cascade_er_threshold
        self.high_vol_atr_bps = high_vol_atr_bps
        self.enabled = enabled

    def classify(self, df_5m: pd.DataFrame) -> VibeRegimeClassification:
        if df_5m is None or len(df_5m) < max(30, self.er_window + 5):
            return VibeRegimeClassification(
                regime="MEAN_REVERTING_RANGE",
                efficiency_ratio=0.25,
                atr_bps=20.0,
                ema200_slope_1h=0.0,
                recommended_z_cutoff=1.85,
                recommended_stage1_trigger=350.0,
                allow_contrarian_entries=True,
                rationale="Histórico insuficiente; mantendo parâmetros padrão calibrados.",
            )

        closes = df_5m["close"].astype(float)
        highs = df_5m["high"].astype(float)
        lows = df_5m["low"].astype(float)
        last_close = float(closes.iloc[-1])

        # 1. Efficiency Ratio (Kaufman)
        net_change = abs(float(closes.iloc[-1]) - float(closes.iloc[-self.er_window]))
        sum_abs_changes = float(closes.diff().abs().tail(self.er_window).sum())
        er = (net_change / sum_abs_changes) if sum_abs_changes > 0 else 0.0

        # 2. ATR14 em bps
        prev_close = closes.shift(1)
        tr = pd.concat(
            [
                (highs - lows).abs(),
                (highs - prev_close).abs(),
                (lows - prev_close).abs(),
            ],
            axis=1,
        ).max(axis=1)
        atr14 = float(tr.rolling(14).mean().iloc[-1])
        atr_bps = (atr14 / last_close) * 10000.0 if last_close > 0 else 0.0

        # 3. Inclinação EMA200 (1h = 12 barras de 5m)
        ema200 = closes.ewm(span=200, adjust=False).mean()
        slope_1h = float(ema200.iloc[-1]) - float(ema200.iloc[-13] if len(ema200) >= 13 else ema200.iloc[0])

        if er >= self.cascade_er_threshold and abs(slope_1h) >= 40.0:
            return VibeRegimeClassification(
                regime="DIRECTIONAL_CASCADE",
                efficiency_ratio=round(er, 4),
                atr_bps=round(atr_bps, 2),
                ema200_slope_1h=round(slope_1h, 2),
                recommended_z_cutoff=2.05,
                recommended_stage1_trigger=300.0,
                allow_contrarian_entries=False,
                rationale=(
                    f"Cascata direcional detectada (ER={er:.2f}, slope_1h={slope_1h:+.1f}): "
                    "exige exaustão extrema |Z|>=2.05 e Trava 1 curta (+300->+210)."
                ),
            )

        if atr_bps >= self.high_vol_atr_bps:
            return VibeRegimeClassification(
                regime="HIGH_VOL_CHOP",
                efficiency_ratio=round(er, 4),
                atr_bps=round(atr_bps, 2),
                ema200_slope_1h=round(slope_1h, 2),
                recommended_z_cutoff=1.90,
                recommended_stage1_trigger=300.0,
                allow_contrarian_entries=True,
                rationale=(
                    f"Volatilidade expandida ({atr_bps:.1f} bps/vela, ER={er:.2f}): "
                    "favorável a repiques rápidos com Trava 1 antecipada (+300->+210)."
                ),
            )

        return VibeRegimeClassification(
            regime="MEAN_REVERTING_RANGE",
            efficiency_ratio=round(er, 4),
            atr_bps=round(atr_bps, 2),
            ema200_slope_1h=round(slope_1h, 2),
            recommended_z_cutoff=1.85,
            recommended_stage1_trigger=350.0,
            allow_contrarian_entries=True,
            rationale=(
                f"Lateralidade / reversão à média saudável (ER={er:.2f}, ATR={atr_bps:.1f} bps): "
                "parâmetros calibrados v4.2 (|Z|>=1.85)."
            ),
        )


class AutoHedgePositionSizerStaging:
    """Diretor de Risco e Dimensionamento Dinâmico (inspirado em AutoHedge).

    Calcula:
    - Fração de Kelly fracionária (`Half-Kelly`) baseada no Win Rate e Payoff líquido pós-taxas.
    - Escalonador de volatilidade inversa (`target_atr_bps / current_atr_bps`).
    - Gatilho de micro-hedge parcial quando a operação opera com múltiplos contratos.
    """

    def __init__(
        self,
        equity_usdt: float = 15.0,
        max_risk_pct_per_trade: float = 0.015,
        base_contracts: int = 2,
        max_contracts: int = 4,
        contract_size_btc: float = 0.0001,
        enabled: bool = ENABLE_AUTOHEDGE_STAGING,
    ) -> None:
        self.equity_usdt = equity_usdt
        self.max_risk_pct_per_trade = max_risk_pct_per_trade
        self.base_contracts = base_contracts
        self.max_contracts = max_contracts
        self.contract_size_btc = contract_size_btc
        self.enabled = enabled

    def compute_sizing_plan(
        self,
        entry_price: float,
        sl_pts: float = 420.0,
        win_rate: float = 0.762,
        avg_win_usdt: float = 0.0445,
        avg_loss_usdt: float = 0.1160,
        current_atr_bps: float = 22.0,
        target_atr_bps: float = 22.0,
        taker_fee_rate: float = 0.0008,
    ) -> AutoHedgeSizingPlan:
        if entry_price <= 0 or avg_loss_usdt <= 0 or avg_win_usdt <= 0:
            return AutoHedgeSizingPlan(
                approved=False,
                base_contracts=self.base_contracts,
                recommended_contracts=0,
                kelly_fraction=0.0,
                volatility_scalar=1.0,
                max_risk_usdt=0.0,
                hedge_trigger_pts=None,
                hedge_contracts=0,
                rationale="Parâmetros inválidos de preço ou payoff.",
            )

        # Se a feature flag estiver desativada, retorna exatamente o lote fixo padrão (2 contratos)
        if not self.enabled:
            vol_btc = self.base_contracts * self.contract_size_btc
            fee_rt = entry_price * vol_btc * taker_fee_rate * 2.0
            risk_usdt = (sl_pts * vol_btc) + fee_rt
            return AutoHedgeSizingPlan(
                approved=True,
                base_contracts=self.base_contracts,
                recommended_contracts=self.base_contracts,
                kelly_fraction=0.0,
                volatility_scalar=1.0,
                max_risk_usdt=round(risk_usdt, 4),
                hedge_trigger_pts=None,
                hedge_contracts=0,
                rationale="Staging AutoHedge inativo (ENABLE_AUTOHEDGE_STAGING=False): mantendo lote padrão de 2 contratos.",
            )

        payoff_b = avg_win_usdt / avg_loss_usdt
        p = max(0.0, min(1.0, win_rate))
        q = 1.0 - p
        raw_kelly = p - (q / payoff_b) if payoff_b > 0 else 0.0
        half_kelly = max(0.0, raw_kelly * 0.5)

        if raw_kelly <= 0:
            return AutoHedgeSizingPlan(
                approved=False,
                base_contracts=self.base_contracts,
                recommended_contracts=0,
                kelly_fraction=round(raw_kelly, 4),
                volatility_scalar=1.0,
                max_risk_usdt=0.0,
                hedge_trigger_pts=None,
                hedge_contracts=0,
                rationale=f"Expectativa matemática negativa (Kelly={raw_kelly:.3f} <= 0): bloquear entrada.",
            )

        vol_scalar = (
            max(0.5, min(1.5, target_atr_bps / current_atr_bps))
            if current_atr_bps > 0
            else 1.0
        )

        # Risco unitário de 1 contrato (0.0001 BTC) no Stop Loss + taxa round-trip
        unit_fee = entry_price * self.contract_size_btc * taker_fee_rate * 2.0
        unit_risk_usdt = (sl_pts * self.contract_size_btc) + unit_fee
        risk_budget_usdt = self.equity_usdt * self.max_risk_pct_per_trade * vol_scalar

        raw_contracts = int(round((risk_budget_usdt / unit_risk_usdt))) if unit_risk_usdt > 0 else self.base_contracts
        recommended = max(1, min(self.max_contracts, raw_contracts))
        total_risk = round(recommended * unit_risk_usdt, 4)

        # Gatilho de micro-hedge (50% da posição em -260 pts se operar >= 2 contratos em alta vol)
        hedge_trigger = 260.0 if (recommended >= 2 and current_atr_bps > 35.0) else None
        hedge_contracts = (recommended // 2) if hedge_trigger is not None else 0

        return AutoHedgeSizingPlan(
            approved=True,
            base_contracts=self.base_contracts,
            recommended_contracts=recommended,
            kelly_fraction=round(half_kelly, 4),
            volatility_scalar=round(vol_scalar, 3),
            max_risk_usdt=total_risk,
            hedge_trigger_pts=hedge_trigger,
            hedge_contracts=hedge_contracts,
            rationale=(
                f"AutoHedge Staging ativo: Half-Kelly={half_kelly:.2%}, VolScalar={vol_scalar:.2f}x "
                f"-> {recommended} contrato(s) (risco máx ${total_risk:.4f} USDT)."
            ),
        )
