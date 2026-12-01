"""Monitor CLI em modo leitura (Shadow Mode) para o Intel Radar + Bear Advocate.

Uso:
  python intel_cli.py --once          # Executa 1 coleta completa, exibe o briefing e grava snapshot
  python intel_cli.py --loop 60       # Atualiza continuamente a cada 60 segundos
"""

from __future__ import annotations

import argparse
import sys
import time

from argon_advisor import ArgonAdvisor
from intel_feeds import IntelSnapshot

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def print_briefing(snapshot: IntelSnapshot, advisor: ArgonAdvisor) -> None:
    """Imprime o briefing de mercado e a simulação do Advogado do Diabo."""
    print("=" * 74)
    print(f"INTEL RADAR MEXC | {snapshot.collected_at_iso}")
    print("=" * 74)

    m = snapshot.microstructure
    if m:
        oi_delta = f"{m.oi_change_15m_pct:+.3f}%" if m.oi_change_15m_pct is not None else "n/d (aquecendo)"
        print(
            f"[{m.symbol}] Preço: ${m.last_price:,.2f} (24h: {m.rise_fall_rate_24h*100:+.2f}%) | "
            f"Funding: {m.funding_rate*100:+.4f}%"
        )
        print(
            f"Open Interest (holdVol): {m.hold_vol:,.0f} (Δ15m: {oi_delta}) | "
            f"Basis: {m.basis_bps:+.2f} bps"
        )
        print(
            f"Spread: ${m.spread_usd:.2f} ({m.spread_bps:.3f} bps) | "
            f"Book Imbalance (top5): {m.book_imbalance:+.3f}"
        )
    else:
        print("[MICROESTRUTURA] Indisponível neste ciclo.")

    if snapshot.fear_greed_value is not None:
        delta_txt = f" ({snapshot.fear_greed_delta:+d} vs ontem)" if snapshot.fear_greed_delta is not None else ""
        print(f"Fear & Greed Index: {snapshot.fear_greed_value} ({snapshot.fear_greed_label}){delta_txt}")

    shield_txt = "ATIVO 🚨" if snapshot.news_shield_active else "DESARMADO ✅"
    print(f"News Shield (anti-evento): {shield_txt}")
    for reason in snapshot.news_shield_reasons:
        print(f"   ! {reason}")

    print("\n--- Últimas Notícias Cripto (RSS) ---")
    for item in snapshot.news_items[:5]:
        tag = f"[{item.category}]" if item.category != "INFO" else "[NEWS]"
        print(f"  {tag:<8} {item.age_minutes:>5.0f}m | {item.source}: {item.title}")

    print("\n--- MEXC Announcements ---")
    for item in snapshot.mexc_announcements[:3]:
        print(f"  [{item.category:<4}] {item.age_minutes:>5.0f}m | {item.title}")

    if m:
        print("\n--- Simulação Bear / Advogado do Diabo (Shadow Mode) ---")
        for side in ("LONG", "SHORT"):
            verdict = advisor.evaluate_entry(
                side=side,
                price=m.last_price,
                record_shadow=False,
                persist_audit=False,
            )
            status = "PASS ✅" if verdict.approved else "VETO 🛑"
            print(f"  Se sinal {side:<5} agora -> {status} | Score: {verdict.confidence_score:.2f} | Regime: {verdict.regime}")
            for obj in verdict.bear_objections:
                print(f"     - VETO: {obj}")
            for warn in verdict.warnings:
                print(f"     - AVISO: {warn}")
            for sup in verdict.supporting_factors:
                print(f"     + A FAVOR: {sup}")

        shadow = advisor.get_shadow_summary()
        raw = shadow["raw_argon"]
        ap = shadow["bear_approved"]
        vt = shadow["bear_vetoed_counterfactual"]
        print(
            f"\n--- Shadow Ledger (Reconciliação) | Abertos: {shadow['open_shadow']} ---\n"
            f"  Argon Bruto : {raw['trades']} trades ({raw['win_rate']}% WR) | PnL ${raw['net_pnl']:+.4f}\n"
            f"  Bear PASS   : {ap['trades']} trades ({ap['win_rate']}% WR) | PnL ${ap['net_pnl']:+.4f}\n"
            f"  Bear VETO   : {vt['trades']} vetados ({vt['win_rate']}% WR contrafactual) | "
            f"Economia dos Vetos: ${shadow['veto_value_saved_usdt']:+.4f}"
        )

    if snapshot.errors:
        print("\n--- Avisos de Coleta ---")
        for err in snapshot.errors:
            print(f"  * {err}")
    print("=" * 74)


def main() -> None:
    parser = argparse.ArgumentParser(description="MEXC Intel Radar + Bear Devil's Advocate (Shadow Mode)")
    parser.add_argument("--symbol", default="BTC_USDT", help="Símbolo de futuros MEXC (padrão: BTC_USDT)")
    parser.add_argument("--once", action="store_true", help="Executa apenas uma coleta e sai")
    parser.add_argument("--loop", type=int, default=60, help="Intervalo em segundos no modo contínuo")
    args = parser.parse_args()

    advisor = ArgonAdvisor(symbol=args.symbol)

    if args.once:
        snap = advisor.refresh_context(force=True)
        print_briefing(snap, advisor)
        return

    while True:
        snap = advisor.refresh_context(force=True)
        if snap.microstructure:
            advisor.tick_shadow(snap.microstructure.last_price)
        print_briefing(snap, advisor)
        time.sleep(max(10, args.loop))


if __name__ == "__main__":
    main()
