"""Fachada única de inteligência para o bot Argon Quant v4.0.

Reúne com cache (TTL) o coletor de feeds (`intel_feeds`), os plugins
adaptados (`TimeMachineMEXC`, `EMA200Regime`, `RiskGate`), o `BearDevilAdvocate`
e o `ShadowLedger` para uso direto pelo CLI ou com 1 chamada pelo `mexc_gui_bot.py`.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pandas as pd

from bear_devil_advocate import BearDevilAdvocate, CandidateSignal, TradeVerdict
from intel_feeds import (
    DEFAULT_DB_PATH,
    DEFAULT_STATE_PATH,
    IntelSnapshot,
    collect_intel_snapshot,
)
from mexc_skills import (
    ARGON_DB_PATH,
    AutoHedgeRiskGuardPlugin,
    DayTraderChecklistPlugin,
    Ema200ContextPlugin,
    FinceptTechnicalPlugin,
    MexcRiskGatePlugin,
    MexcTimeMachinePlugin,
    VibeRegimePlugin,
)
from shadow_ledger import ShadowLedger


class ArgonAdvisor:
    """Orquestrador v4.3 com cache de snapshots/candles e auditoria sombra."""

    def __init__(
        self,
        symbol: str = "BTC_USDT",
        intel_ttl_seconds: float = 45.0,
        kline_ttl_seconds: float = 180.0,
        intel_db_path: Path = DEFAULT_DB_PATH,
        state_path: Path = DEFAULT_STATE_PATH,
        trades_db_path: Path = ARGON_DB_PATH,
    ) -> None:
        self.symbol = symbol
        self.intel_ttl_seconds = intel_ttl_seconds
        self.kline_ttl_seconds = kline_ttl_seconds
        self.intel_db_path = intel_db_path
        self.state_path = state_path

        self.time_machine = MexcTimeMachinePlugin()
        self.ema200_ctx = Ema200ContextPlugin()
        self.risk_gate = MexcRiskGatePlugin(db_path=trades_db_path)
        self.fincept_ctx = FinceptTechnicalPlugin()
        self.autohedge_ctx = AutoHedgeRiskGuardPlugin()
        self.vibe_ctx = VibeRegimePlugin()
        self.daytrade_ctx = DayTraderChecklistPlugin()
        self._df_plugins = (
            self.ema200_ctx,
            self.fincept_ctx,
            self.autohedge_ctx,
            self.vibe_ctx,
            self.daytrade_ctx,
        )
        self.advocate = BearDevilAdvocate(
            db_path=intel_db_path,
            plugins=[
                self.time_machine,
                self.ema200_ctx,
                self.risk_gate,
                self.fincept_ctx,
                self.autohedge_ctx,
                self.vibe_ctx,
                self.daytrade_ctx,
            ],
        )
        self.shadow_ledger = ShadowLedger(db_path=intel_db_path)

        self._last_snapshot: IntelSnapshot | None = None
        self._last_snapshot_ts = 0.0
        self._last_kline_ts = 0.0

    def _sync_df_plugins(self, df: pd.DataFrame) -> None:
        for plugin in self._df_plugins:
            plugin.update_df(df)

    def refresh_context(
        self, df_5m: pd.DataFrame | None = None, force: bool = False
    ) -> IntelSnapshot:
        """Atualiza snapshot e histórico de velas sem sobrescrever cache longo com janela curta."""
        now = time.time()
        if force or self.time_machine._cached_df is None or (now - self._last_kline_ts >= self.kline_ttl_seconds):
            self.time_machine.load_market_history(self.symbol)
            self._last_kline_ts = now

        base_df = self.time_machine._cached_df
        if df_5m is not None and base_df is not None and len(df_5m) < len(base_df) and "time" in df_5m.columns and "time" in base_df.columns:
            # Mescla as velas mais recentes sem perder o aquecimento de 2.000 barras da EMA200/VaR95
            cols = [c for c in ("time", "open", "high", "low", "close", "vol") if c in df_5m.columns and c in base_df.columns]
            merged = (
                pd.concat([base_df[cols], df_5m[cols]], ignore_index=True)
                .drop_duplicates(subset=["time"], keep="last")
                .sort_values("time")
                .tail(2000)
                .reset_index(drop=True)
            )
            from argon_timemachine_audit import enrich_argon_indicators
            full_df = enrich_argon_indicators(merged)
            self._sync_df_plugins(full_df)
        elif df_5m is not None:
            self._sync_df_plugins(df_5m)
        elif base_df is not None:
            self._sync_df_plugins(base_df)

        if force or self._last_snapshot is None or (now - self._last_snapshot_ts >= self.intel_ttl_seconds):
            self._last_snapshot = collect_intel_snapshot(
                symbol=self.symbol,
                state_path=self.state_path,
                db_path=self.intel_db_path,
            )
            self._last_snapshot_ts = now

        return self._last_snapshot

    def evaluate_entry(
        self,
        side: str,
        price: float,
        rsi14: float | None = None,
        z20: float | None = None,
        dist50: float | None = None,
        df_5m: pd.DataFrame | None = None,
        record_shadow: bool = True,
        persist_audit: bool = True,
        z20_ext3: float | None = None,
        rsi_ext3: float | None = None,
        strategy_name: str = "ArgonQuant_v5.0",
    ) -> TradeVerdict:
        """Avalia um sinal candidato, registra auditoria e opcionalmente abre trade sombra."""
        snap = self.refresh_context(df_5m=df_5m, force=False)
        signal = CandidateSignal(
            symbol=self.symbol,
            side=side.upper(),
            price=price,
            rsi14=rsi14,
            z20=z20,
            dist50=dist50,
            strategy_name=strategy_name,
            z20_ext3=z20_ext3,
            rsi_ext3=rsi_ext3,
        )
        verdict = self.advocate.evaluate_signal(signal, snap, persist_log=persist_audit)

        if record_shadow:
            reasons = verdict.bear_objections or verdict.warnings or verdict.supporting_factors
            self.shadow_ledger.record_signal(
                symbol=self.symbol,
                side=signal.side,
                entry_price=price,
                approved=verdict.approved,
                confidence_score=verdict.confidence_score,
                reasons=reasons,
            )

        return verdict

    def tick_shadow(self, current_price: float) -> list[dict[str, Any]]:
        """Atualiza escada e saídas de trades sombra abertos com o preço atual."""
        return self.shadow_ledger.update_open_positions(self.symbol, current_price)

    def get_shadow_summary(self) -> dict[str, Any]:
        return self.shadow_ledger.reconcile_summary(self.symbol)
