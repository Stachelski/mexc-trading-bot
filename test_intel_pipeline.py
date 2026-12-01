"""Testes determinísticos para o News Shield, Bear Devil's Advocate e Plugin Hook."""

from __future__ import annotations

import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from bear_devil_advocate import BearDevilAdvocate, CandidateSignal
from intel_feeds import (
    IntelSnapshot,
    MarketMicrostructure,
    NewsItem,
    evaluate_news_shield,
)
from mexc_skills import MexcRiskGatePlugin, simulate_argon_ladder
from shadow_ledger import ShadowLedger


def _sample_micro(**overrides: object) -> MarketMicrostructure:
    base = dict(
        symbol="BTC_USDT",
        last_price=71500.0,
        index_price=71502.0,
        fair_price=71500.0,
        funding_rate=0.0001,
        hold_vol=600_000_000.0,
        oi_change_15m_pct=0.1,
        volume_24h=400_000_000.0,
        amount_24h=2_900_000_000.0,
        rise_fall_rate_24h=-0.01,
        basis_bps=-0.28,
        spread_usd=0.1,
        spread_bps=0.014,
        book_imbalance=0.1,
    )
    base.update(overrides)
    return MarketMicrostructure(**base)  # type: ignore[arg-type]


def _sample_snapshot(
    micro: MarketMicrostructure | None = None,
    news_shield_active: bool = False,
    news_shield_reasons: list[str] | None = None,
    fear_greed_value: int | None = 28,
) -> IntelSnapshot:
    return IntelSnapshot(
        collected_at_ts=time.time(),
        collected_at_iso="2026-11-12T19:50:00-03:00",
        microstructure=micro if micro is not None else _sample_micro(),
        fear_greed_value=fear_greed_value,
        fear_greed_label="Fear" if fear_greed_value == 28 else "Neutral",
        fear_greed_delta=-2,
        news_shield_active=news_shield_active,
        news_shield_reasons=news_shield_reasons or [],
        news_items=[],
        mexc_announcements=[],
    )


class DummyClaudeSkillPlugin:
    name = "ClaudeSkillMock"

    def evaluate(self, signal: CandidateSignal, snapshot: IntelSnapshot):
        if signal.rsi14 is not None and signal.rsi14 > 80 and signal.side == "LONG":
            return ["RSI > 80 bloqueado pela skill"], [], -0.30
        return [], ["Skill aprovou contexto"], +0.05


class TestIntelPipeline(unittest.TestCase):
    def test_news_shield_triggers_on_recent_macro(self) -> None:
        rss = [
            NewsItem(
                source="CoinDesk",
                title="Fed signals emergency rate hike after hot CPI",
                url="https://example.com",
                published_ts=time.time() - 600,
                age_minutes=10.0,
                category="MACRO",
                matched_keywords=["fed", "cpi"],
            )
        ]
        active, reasons = evaluate_news_shield(rss, [], shield_window_minutes=35.0)
        self.assertTrue(active)
        self.assertEqual(len(reasons), 1)

    def test_bear_vetoes_when_news_shield_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "test.db"
            bear = BearDevilAdvocate(db_path=db)
            snap = _sample_snapshot(
                news_shield_active=True,
                news_shield_reasons=["[MACRO · 5m atrás] CoinDesk: CPI surprise"],
            )
            verdict = bear.evaluate_signal(
                CandidateSignal(symbol="BTC_USDT", side="LONG", price=71500.0),
                snap,
            )
            self.assertFalse(verdict.approved)
            self.assertEqual(verdict.regime, "NEWS_SHIELD")
            self.assertTrue(any("NEWS SHIELD" in x for x in verdict.bear_objections))

            conn = sqlite3.connect(db)
            try:
                cnt = conn.execute("SELECT COUNT(*) FROM signal_audit_log WHERE approved = 0").fetchone()[0]
                self.assertEqual(cnt, 1)
            finally:
                conn.close()

    def test_bear_vetoes_crowded_short_squeeze(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bear = BearDevilAdvocate(db_path=Path(tmp) / "test.db")
            snap = _sample_snapshot(micro=_sample_micro(funding_rate=-0.0008))
            verdict = bear.evaluate_signal(
                CandidateSignal(symbol="BTC_USDT", side="SHORT", price=71500.0),
                snap,
                persist_log=False,
            )
            self.assertFalse(verdict.approved)
            self.assertTrue(any("short squeeze" in x for x in verdict.bear_objections))

    def test_plugin_hook_integrates_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bear = BearDevilAdvocate(
                db_path=Path(tmp) / "test.db",
                plugins=[DummyClaudeSkillPlugin()],
            )
            snap = _sample_snapshot()
            ok = bear.evaluate_signal(
                CandidateSignal(symbol="BTC_USDT", side="LONG", price=71500.0, rsi14=32.0),
                snap,
                persist_log=False,
            )
            self.assertTrue(ok.approved)
            self.assertTrue(any("ClaudeSkillMock" in s for s in ok.supporting_factors))

            blocked = bear.evaluate_signal(
                CandidateSignal(symbol="BTC_USDT", side="LONG", price=71500.0, rsi14=85.0),
                snap,
                persist_log=False,
            )
            self.assertFalse(blocked.approved)
            self.assertTrue(any("ClaudeSkillMock" in v for v in blocked.bear_objections))

    def test_time_machine_simulation_returns_valid_probabilities(self) -> None:
        # 60 barras determinísticas subindo/oscilando levemente para testar a escada
        ratios = [(1.003, 0.999, 1.001) if i % 2 == 0 else (1.002, 0.9985, 0.9995) for i in range(60)]
        res = simulate_argon_ladder(ratios, entry_price=70000.0, side="LONG", replays=200, seed=7)
        self.assertIsNotNone(res)
        assert res is not None
        prob_sum = res.p_tp + res.p_stage2 + res.p_stage1 + res.p_sl + res.p_timeout
        self.assertAlmostEqual(prob_sum, 1.0, places=2)

    def test_risk_gate_blocks_on_recent_consecutive_losses_only(self) -> None:
        from datetime import datetime, timedelta
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "fake_trades.db"
            conn = sqlite3.connect(db)
            conn.execute(
                "CREATE TABLE trades (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT, symbol TEXT, side TEXT, pnl REAL, outcome TEXT)"
            )
            recent_ts = (datetime.now() - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
            for _ in range(4):
                conn.execute(
                    "INSERT INTO trades (timestamp, symbol, side, pnl, outcome) VALUES (?, 'BTC_USDT', 'LONG', -0.05, 'LOSS')",
                    (recent_ts,),
                )
            conn.commit()
            conn.close()

            rg = MexcRiskGatePlugin(db_path=db, max_consecutive_losses=4, streak_cooldown_minutes=90.0)
            vetos, _sup, _delta = rg.evaluate(
                CandidateSignal(symbol="BTC_USDT", side="LONG", price=71000.0),
                _sample_snapshot(),
            )
            self.assertTrue(any("4 LOSS seguidos" in v for v in vetos))

            # Quando o último loss já passou da janela de cooldown (>90m), não trava para sempre
            old_ts = (datetime.now() - timedelta(minutes=120)).strftime("%Y-%m-%d %H:%M:%S")
            conn = sqlite3.connect(db)
            conn.execute("UPDATE trades SET timestamp = ?", (old_ts,))
            conn.commit()
            conn.close()
            vetos_after, sup_after, _ = rg.evaluate(
                CandidateSignal(symbol="BTC_USDT", side="LONG", price=71000.0),
                _sample_snapshot(),
            )
            self.assertEqual(vetos_after, [])
            self.assertTrue(any("já esfriou" in s for s in sup_after))

    def test_shadow_ledger_reconciles_approved_vs_vetoed_fees(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ShadowLedger(db_path=Path(tmp) / "shadow.db")
            # 1. Sinal aprovado (LONG @ 70000) bate Stage1 (+350) e volta para trava (+200): líquido positivo
            ledger.record_signal("BTC_USDT", "LONG", 70000.0, approved=True, confidence_score=0.75, reasons=["OK"])
            ledger.update_open_positions("BTC_USDT", 70360.0)  # Ativa Stage1 (+200 -> 70200) no trade 1

            # 2. Sinal vetado (contrafactual LONG @ 70360) cai direto para SL (70360 - 420 = 69940)
            ledger.record_signal("BTC_USDT", "LONG", 70360.0, approved=False, confidence_score=0.30, reasons=["VETO"])
            closed = ledger.update_open_positions("BTC_USDT", 69570.0)  # Fecha trade 1 em +200 e trade 2 no SL -420
            self.assertEqual(len(closed), 2)

            summary = ledger.reconcile_summary("BTC_USDT")
            self.assertEqual(summary["bear_approved"]["wins"], 1)
            self.assertEqual(summary["bear_vetoed_counterfactual"]["losses"], 1)
            self.assertGreater(summary["veto_value_saved_usdt"], 0.0)
            self.assertGreater(summary["bear_approved"]["fees_paid"], 0.0)

    def test_calibrated_ema200_context_blocks_shallow_and_approves_deep_exhaustion(self) -> None:
        import pandas as pd
        from mexc_skills import Ema200ContextPlugin

        # Série em forte queda (último close ~64000, EMA200 > 64500 e caindo > 25 pts/1h)
        closes = [66000.0 - (i * 10.0) for i in range(210)]
        df_down = pd.DataFrame({"close": closes})
        plugin = Ema200ContextPlugin(df_5m=df_down, min_abs_z_ext3=1.85, enable_trend_guard=True)
        snap = _sample_snapshot()

        # 1. Sinal raso (Z_min3 = -1.70, RSI = 33.6, dist50 = -180) -> DEVE SER VETADO
        shallow_sig = CandidateSignal(
            symbol="BTC_USDT",
            side="LONG",
            price=64000.0,
            rsi14=33.6,
            z20=-1.70,
            dist50=-180.0,
            z20_ext3=-1.70,
            rsi_ext3=33.6,
        )
        vetos_sh, _sup_sh, _d_sh = plugin.evaluate(shallow_sig, snap)
        self.assertGreaterEqual(len(vetos_sh), 1)
        self.assertTrue(any("Exaustão Z-Score rasa" in v or "TrendGuard EMA200" in v for v in vetos_sh))

        # 2. Sinal de capitulação profunda real (Z_min3 = -2.39, RSI = 19.7, dist50 = -277.8) -> DEVE PASSAR (0 vetos)
        deep_sig = CandidateSignal(
            symbol="BTC_USDT",
            side="LONG",
            price=64000.0,
            rsi14=24.0,
            z20=-2.10,
            dist50=-277.8,
            z20_ext3=-2.39,
            rsi_ext3=19.7,
        )
        vetos_dp, sup_dp, _d_dp = plugin.evaluate(deep_sig, snap)
        self.assertEqual(vetos_dp, [])
        self.assertTrue(any("Exaustão Z-Score profunda" in s for s in sup_dp))

    def test_shadow_ledger_reconcile_open_with_klines_captures_intrabar_stage1(self) -> None:
        import pandas as pd

        with tempfile.TemporaryDirectory() as tmp:
            ledger = ShadowLedger(db_path=Path(tmp) / "shadow_klines.db")
            tid = ledger.record_signal("BTC_USDT", "LONG", 64061.7, approved=False, confidence_score=0.42, reasons=["VETO"])
            conn = sqlite3.connect(ledger.db_path)
            opened_ts = int(conn.execute("SELECT opened_ts FROM shadow_trades WHERE id = ?", (tid,)).fetchone()[0])
            conn.close()

            # Vela 1 sobe +380 pts (ativa Stage1 +350 -> trava em +200 = 64261.7), Vela 2 recua até 64100 (fecha no Stage1 +200!)
            df_bars = pd.DataFrame([
                {"time": opened_ts + 60, "open": 64061.7, "high": 64445.0, "low": 64050.0, "close": 64380.0},
                {"time": opened_ts + 360, "open": 64380.0, "high": 64390.0, "low": 64100.0, "close": 64150.0},
            ])
            closed = ledger.reconcile_open_with_klines("BTC_USDT", df_bars)
            self.assertEqual(len(closed), 1)
            self.assertEqual(closed[0]["exit_reason"], "LOCK_STAGE1")
            self.assertGreater(closed[0]["net_pnl"], 0.0)

    def test_timemachine_audit_metrics_and_side_segregation(self) -> None:
        import math
        import pandas as pd
        from argon_timemachine_audit import replay_argon_signals

        # Gera 260 velas sintéticas com oscilação senoidal ampla para acionar sinais LONG e SHORT
        rows = []
        base = 70000.0
        for i in range(260):
            wave = math.sin(i / 3.0) * 320.0
            cl = base + wave
            op = base + math.sin((i - 0.5) / 3.0) * 320.0
            hi = max(op, cl) + 180.0
            lo = min(op, cl) - 180.0
            rows.append({"time": 1700000000 + i * 300, "open": op, "high": hi, "low": lo, "close": cl, "vol": 100.0})
        df = pd.DataFrame(rows)
        res = replay_argon_signals(df, z_threshold=1.50)
        for key in ("bars", "n_trades", "wins", "losses", "win_rate", "total_net_pnl", "profit_factor", "max_drawdown", "ev_per_trade", "by_side", "trades"):
            self.assertIn(key, res)
        self.assertIn("LONG", res["by_side"])
        self.assertIn("SHORT", res["by_side"])

    def test_staging_autohedge_and_vibe_regime_flags_default_false_and_math(self) -> None:
        import pandas as pd
        import staging_risk_vibe as srv

        # Garantia R2: feature flags iniciam estritamente False por padrão
        self.assertFalse(srv.ENABLE_VIBE_REGIME_STAGING)
        self.assertFalse(srv.ENABLE_AUTOHEDGE_STAGING)

        # Sizer com flag padrão False devolve lote fixo de 2 contratos
        sizer_default = srv.AutoHedgePositionSizerStaging()
        plan_default = sizer_default.compute_sizing_plan(entry_price=68000.0)
        self.assertTrue(plan_default.approved)
        self.assertEqual(plan_default.recommended_contracts, 2)

        # Sizer habilitado explicitamente em modo de teste calcula Half-Kelly e bloqueia EV negativo
        sizer_active = srv.AutoHedgePositionSizerStaging(equity_usdt=20.0, enabled=True)
        plan_pos = sizer_active.compute_sizing_plan(entry_price=68000.0, win_rate=0.78, avg_win_usdt=0.045, avg_loss_usdt=0.115)
        self.assertTrue(plan_pos.approved)
        self.assertGreater(plan_pos.kelly_fraction, 0.0)

        plan_neg = sizer_active.compute_sizing_plan(entry_price=68000.0, win_rate=0.50, avg_win_usdt=0.030, avg_loss_usdt=0.115)
        self.assertFalse(plan_neg.approved)
        self.assertEqual(plan_neg.recommended_contracts, 0)

        # Detector de regime classifica cascata direcional vs lateralidade
        detector = srv.VibeMarketRegimeDetectorStaging(enabled=True)
        df_cascade = pd.DataFrame([
            {"open": 70000 - i * 45, "high": 70010 - i * 45, "low": 69950 - i * 45, "close": 69955 - i * 45}
            for i in range(60)
        ])
        reg_cascade = detector.classify(df_cascade)
        self.assertEqual(reg_cascade.regime, "DIRECTIONAL_CASCADE")
        self.assertFalse(reg_cascade.allow_contrarian_entries)

    def test_fincept_autohedge_vibe_and_daytrade_plugins_v43(self) -> None:
        import math
        import pandas as pd
        from argon_advisor import ArgonAdvisor
        from mexc_skills import (
            AutoHedgeRiskGuardPlugin,
            DayTraderChecklistPlugin,
            FinceptTechnicalPlugin,
            VibeRegimePlugin,
        )

        # 1. Série lateral controlada -> deve passar ADX <= 35, VaR95 <= 27bps, ATR >= 25
        range_rows = []
        for i in range(90):
            w = math.sin(i / 2.5) * 120.0
            c = 65000.0 + w
            o = 65000.0 + math.sin((i - 0.5) / 2.5) * 120.0
            range_rows.append({
                "time": 1700000000 + i * 300,
                "open": o,
                "high": max(o, c) + 60.0,
                "low": min(o, c) - 60.0,
                "close": c,
                "vol": 120.0,
            })
        df_range = pd.DataFrame(range_rows)

        snap = _sample_snapshot()
        sig = CandidateSignal(symbol="BTC_USDT", side="LONG", price=64900.0, rsi14=32.0, z20=-2.0)

        fincept = FinceptTechnicalPlugin(df_5m=df_range, max_adx=35.0)
        veto_f, sup_f, _ = fincept.evaluate(sig, snap)
        self.assertEqual(veto_f, [])
        self.assertTrue(any("ADX14=" in s for s in sup_f))

        ah = AutoHedgeRiskGuardPlugin(df_5m=df_range, max_var95_bps=27.0)
        veto_a, sup_a, _ = ah.evaluate(sig, snap)
        self.assertEqual(veto_a, [])
        self.assertTrue(any("VaR(95%)=" in s for s in sup_a))

        vibe = VibeRegimePlugin(df_5m=df_range)
        veto_v, sup_v, d_v = vibe.evaluate(sig, snap)
        self.assertEqual(veto_v, [])
        self.assertTrue(any("RANGE_MEAN_REVERTING" in s for s in sup_v))
        self.assertGreater(d_v, 0.0)

        dc = DayTraderChecklistPlugin(df_5m=df_range, min_atr_pts=25.0, max_spread_bps=5.0)
        veto_d, sup_d, _ = dc.evaluate(sig, snap)
        self.assertEqual(veto_d, [])
        self.assertTrue(any("Checklist DayTrade OK" in s for s in sup_d))

        # 2. Série em cascata extrema -> Fincept (ADX > 35) e AutoHedge (VaR95 > 27bps) devem vetar
        cascade_rows = []
        p = 70000.0
        for i in range(90):
            drop = 260.0 if i > 65 else 90.0
            o = p
            c = o - drop
            cascade_rows.append({
                "time": 1700000000 + i * 300,
                "open": o,
                "high": o + 15.0,
                "low": c - 15.0,
                "close": c,
                "vol": 200.0,
            })
            p = c
        df_crash = pd.DataFrame(cascade_rows)

        fincept.update_df(df_crash)
        v_fc, _, _ = fincept.evaluate(sig, snap)
        self.assertTrue(any("ADX14=" in v for v in v_fc))

        ah.update_df(df_crash)
        v_ah, _, _ = ah.evaluate(sig, snap)
        self.assertTrue(any("VaR(95%)=" in v for v in v_ah))

        vibe.update_df(df_crash)
        _, sup_vc, d_vc = vibe.evaluate(sig, snap)
        self.assertTrue(any("TREND_CASCADE" in s for s in sup_vc))
        self.assertLess(d_vc, 0.0)

        # 3. ArgonAdvisor integra todos os 7 plugins
        with tempfile.TemporaryDirectory() as tmp:
            adv = ArgonAdvisor(intel_db_path=Path(tmp) / "intel.db", state_path=Path(tmp) / "state.json")
            names = [p.name for p in adv.advocate.plugins]
            for expected in (
                "TimeMachineMEXC",
                "EMA200Regime",
                "RiskGate",
                "FinceptTechnicals",
                "AutoHedgeGuard",
                "VibeRegime",
                "DayTradeChecklist",
            ):
                self.assertIn(expected, names)

    def test_v50_cache_merge_and_no_retrovisor_lockout(self) -> None:
        import math
        import pandas as pd
        from argon_advisor import ArgonAdvisor
        from argon_timemachine_audit import enrich_argon_indicators
        from mexc_skills import MexcTimeMachinePlugin

        # 1. Verifica que TimeMachineMEXC NÃO bloqueia capitulação extrema nem modo Trend por stops passados
        tm = MexcTimeMachinePlugin(min_setup_ev_usdt=-0.010, min_setup_trades=3, replays=100)
        tm._cached_df = pd.DataFrame({"open": [60000.0] * 60, "high": [60050.0] * 60, "low": [59950.0] * 60, "close": [60000.0] * 60})
        tm._cached_ratios = [(1.001, 0.999, 1.0)] * 60
        tm._cached_setup_replay = {
            "trades": [
                {"side": "LONG", "net_pnl": -0.05},
                {"side": "LONG", "net_pnl": -0.05},
                {"side": "LONG", "net_pnl": -0.05},
            ]
        }
        snap = _sample_snapshot()

        # Sinal raso -> deve vetar normalmente
        v_shallow, _, _ = tm.evaluate(
            CandidateSignal(symbol="BTC_USDT", side="LONG", price=60000.0, z20_ext3=-1.86, rsi_ext3=34.0, strategy_name="ArgonRev_v5.0"),
            snap,
        )
        self.assertEqual(len(v_shallow), 1)

        # Sinal de capitulação real (|Z|>=2.15, RSI<=28) -> NÃO veta (libera fundo real!)
        v_cap, sup_cap, _ = tm.evaluate(
            CandidateSignal(symbol="BTC_USDT", side="LONG", price=60000.0, z20_ext3=-2.35, rsi_ext3=22.0, strategy_name="ArgonRev_v5.0"),
            snap,
        )
        self.assertEqual(v_cap, [])
        self.assertTrue(any("liberado" in s for s in sup_cap))

        # Sinal Trend Pullback -> NÃO veta por stops passados de reversão
        v_trd, sup_trd, _ = tm.evaluate(
            CandidateSignal(symbol="BTC_USDT", side="LONG", price=60000.0, z20_ext3=-1.10, rsi_ext3=39.0, strategy_name="ArgonTrend_v5.0"),
            snap,
        )
        self.assertEqual(v_trd, [])
        self.assertTrue(any("liberado" in s for s in sup_trd))

        # 2. Verifica que passar df_5m curto (210 barras) NÃO apaga o histórico longo no ArgonAdvisor
        with tempfile.TemporaryDirectory() as tmp:
            adv = ArgonAdvisor(intel_db_path=Path(tmp) / "i.db", state_path=Path(tmp) / "s.json")
            rows_800 = [
                {
                    "time": 1700000000 + i * 300,
                    "open": 60000.0 + math.sin(i / 5.0) * 100.0,
                    "high": 60120.0 + math.sin(i / 5.0) * 100.0,
                    "low": 59880.0 + math.sin(i / 5.0) * 100.0,
                    "close": 60010.0 + math.sin(i / 5.0) * 100.0,
                    "vol": 100.0,
                }
                for i in range(900)
            ]
            adv.time_machine._cached_df = enrich_argon_indicators(pd.DataFrame(rows_800))
            adv._last_kline_ts = 1e12
            adv._last_snapshot = snap
            adv._last_snapshot_ts = 1e12

            short_df = pd.DataFrame(rows_800[-150:])
            for _ in range(5):
                adv.refresh_context(df_5m=short_df, force=False)
            self.assertGreater(len(adv.ema200_ctx._df_5m), 750)


if __name__ == "__main__":
    unittest.main()
