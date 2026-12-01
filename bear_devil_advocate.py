"""Módulo "Bear / Advogado do Diabo" + Logger de Auditoria + Hook para Skills.

Avalia qualquer sinal candidato (LONG ou SHORT) antes da execução buscando
motivos objetivos para VETAR a entrada (notícias de impacto, crowding no funding,
explosão de Open Interest contra a reversão, spread/basis anômalos, etc.).

Também define o contrato padrão `SignalRulePlugin` para plugar facilmente
regras externas (como a skill de trade do Claude que o usuário vai enviar).
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from intel_feeds import DEFAULT_DB_PATH, IntelSnapshot, init_intel_db


@dataclass
class CandidateSignal:
    """Representa um sinal candidato vindo do Argon v4.0 ou de outra estratégia."""

    symbol: str
    side: str  # "LONG" ou "SHORT"
    price: float
    rsi14: float | None = None
    z20: float | None = None
    dist50: float | None = None
    strategy_name: str = "ArgonQuant_v4.0"
    z20_ext3: float | None = None
    rsi_ext3: float | None = None


@dataclass
class TradeVerdict:
    """Resultado final da checagem do Advogado do Diabo + Skills plugadas."""

    approved: bool
    confidence_score: float  # 0.00 a 1.00
    regime: str  # "NORMAL", "NEWS_SHIELD", "HIGH_CAUTION"
    bear_objections: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    supporting_factors: list[str] = field(default_factory=list)
    plugin_notes: list[str] = field(default_factory=list)


class SignalRulePlugin(Protocol):
    """Interface plugável para acoplar regras de skills externas (ex.: Claude Trade Skill)."""

    name: str

    def evaluate(
        self, signal: CandidateSignal, snapshot: IntelSnapshot
    ) -> tuple[list[str], list[str], float]:
        """Retorna (veto_objections, supporting_factors, score_delta)."""
        ...


class BearDevilAdvocate:
    """Avaliador contrarian pessimista: exige que a operação sobreviva a objeções."""

    def __init__(
        self,
        db_path: Path = DEFAULT_DB_PATH,
        plugins: list[SignalRulePlugin] | None = None,
    ) -> None:
        self.db_path = db_path
        self.plugins: list[SignalRulePlugin] = plugins or []
        init_intel_db(self.db_path)

    def register_plugin(self, plugin: SignalRulePlugin) -> None:
        """Registra uma skill/regra externa no pipeline de avaliação."""
        self.plugins.append(plugin)

    def evaluate_signal(
        self,
        signal: CandidateSignal,
        snapshot: IntelSnapshot,
        persist_log: bool = True,
    ) -> TradeVerdict:
        """Executa todas as checagens de veto e suporte, retornando o veredito."""
        side = signal.side.upper().strip()
        objections: list[str] = []
        warnings: list[str] = []
        support: list[str] = []
        plugin_notes: list[str] = []

        score = 0.65  # Base neutra para sinal técnico já armado
        regime = "NORMAL"

        # 1. Escudo de Notícias (News Shield)
        if snapshot.news_shield_active:
            regime = "NEWS_SHIELD"
            top_reason = snapshot.news_shield_reasons[0] if snapshot.news_shield_reasons else "Evento crítico recente"
            objections.append(f"NEWS SHIELD ativo: {top_reason}")
            score -= 0.35

        # 2. Microestrutura MEXC (Funding, Open Interest, Basis, Book)
        m = snapshot.microstructure
        if m is None:
            warnings.append("Microestrutura MEXC indisponível neste ciclo.")
            score -= 0.10
        else:
            score += self._check_funding(side, m.funding_rate, objections, support)
            score += self._check_oi_pressure(side, m.oi_change_15m_pct, warnings, support)
            score += self._check_book_and_basis(side, m.book_imbalance, m.basis_bps, m.spread_bps, objections, warnings, support)

        # 3. Contexto Macro (Fear & Greed)
        if snapshot.fear_greed_value is not None:
            fg = snapshot.fear_greed_value
            if side == "LONG" and fg <= 25:
                support.append(f"Fear & Greed em {fg} ({snapshot.fear_greed_label}) favorece reversão de fundo.")
                score += 0.08
            elif side == "SHORT" and fg >= 75:
                support.append(f"Fear & Greed em {fg} ({snapshot.fear_greed_label}) favorece exaustão de topo.")
                score += 0.08
            elif side == "SHORT" and fg <= 20:
                warnings.append(f"Fear & Greed extremo ({fg}): cuidado ao shortar fundo já em pânico.")
                score -= 0.07

        # 4. Plugins / Skills externas (ex.: Claude Trade Skill quando acoplada)
        for plugin in self.plugins:
            p_vetos, p_support, delta = plugin.evaluate(signal, snapshot)
            score += delta
            for v in p_vetos:
                objections.append(f"[{plugin.name}] {v}")
                plugin_notes.append(f"VETO {plugin.name}: {v}")
            for s in p_support:
                support.append(f"[{plugin.name}] {s}")
                plugin_notes.append(f"OK {plugin.name}: {s}")

        score = round(max(0.0, min(1.0, score)), 3)
        if not objections and len(warnings) >= 2 and regime == "NORMAL":
            regime = "HIGH_CAUTION"

        approved = (len(objections) == 0) and (score >= 0.45)
        if not approved and not objections:
            objections.append(f"Score final insuficiente ({score:.2f} < 0.45) por acúmulo de cautelas.")

        verdict = TradeVerdict(
            approved=approved,
            confidence_score=score,
            regime=regime,
            bear_objections=objections,
            warnings=warnings,
            supporting_factors=support,
            plugin_notes=plugin_notes,
        )

        if persist_log:
            self._log_verdict(signal, verdict, snapshot)

        return verdict

    def _check_funding(
        self,
        side: str,
        funding_rate: float,
        objections: list[str],
        support: list[str],
    ) -> float:
        fr_pct = funding_rate * 100.0
        if side == "SHORT":
            if funding_rate <= -0.0005:
                objections.append(
                    f"Funding muito negativo ({fr_pct:+.4f}%): mercado lotado de shorts -> alto risco de short squeeze."
                )
                return -0.25
            if funding_rate >= 0.0003:
                support.append(
                    f"Funding elevado positivo ({fr_pct:+.4f}%): varejo alavancado no topo reforça SHORT contrarian."
                )
                return +0.10
        elif side == "LONG":
            if funding_rate >= 0.0008:
                objections.append(
                    f"Funding muito positivo ({fr_pct:+.4f}%): longs lotados -> risco de long squeeze."
                )
                return -0.25
            if funding_rate <= -0.0002:
                support.append(
                    f"Funding negativo ({fr_pct:+.4f}%): shorts pagando taxa reforça repique LONG."
                )
                return +0.10
        return 0.0

    def _check_oi_pressure(
        self,
        side: str,
        oi_change_15m_pct: float | None,
        warnings: list[str],
        support: list[str],
    ) -> float:
        if oi_change_15m_pct is None:
            return 0.0
        if abs(oi_change_15m_pct) >= 1.5:
            warnings.append(
                f"Open Interest variou {oi_change_15m_pct:+.2f}% em 15m: entrada agressiva de contratos novos."
            )
            return -0.08
        if oi_change_15m_pct < -0.5:
            support.append(
                f"OI recuando ({oi_change_15m_pct:+.2f}% em 15m): alavancagem limpando para {side} mais limpo."
            )
            return +0.05
        return 0.0

    def _check_book_and_basis(
        self,
        side: str,
        book_imbalance: float,
        basis_bps: float,
        spread_bps: float,
        objections: list[str],
        warnings: list[str],
        support: list[str],
    ) -> float:
        delta = 0.0
        if spread_bps > 5.0:
            objections.append(f"Spread anormalmente aberto ({spread_bps:.2f} bps) — baixa liquidez.")
            delta -= 0.25

        if abs(basis_bps) > 25.0:
            warnings.append(f"Descolamento alto entre Fair e Index Price ({basis_bps:+.1f} bps).")
            delta -= 0.08

        if side == "LONG" and book_imbalance >= 0.20:
            support.append(f"Book comprador apoiando fundo (imbalance {book_imbalance:+.2f}).")
            delta += 0.05
        elif side == "SHORT" and book_imbalance <= -0.20:
            support.append(f"Book vendedor pressionando topo (imbalance {book_imbalance:+.2f}).")
            delta += 0.05
        elif (side == "LONG" and book_imbalance <= -0.55) or (side == "SHORT" and book_imbalance >= 0.55):
            warnings.append(f"Muralha contrária forte no top-5 do book (imbalance {book_imbalance:+.2f}).")
            delta -= 0.08

        return delta

    def _log_verdict(
        self, signal: CandidateSignal, verdict: TradeVerdict, snapshot: IntelSnapshot
    ) -> None:
        conn = sqlite3.connect(self.db_path)
        try:
            snap_summary = {
                "collected_at": snapshot.collected_at_iso,
                "fear_greed": snapshot.fear_greed_value,
                "news_shield": snapshot.news_shield_active,
                "micro": asdict(snapshot.microstructure) if snapshot.microstructure else None,
            }
            conn.execute(
                """
                INSERT INTO signal_audit_log (
                    ts, symbol, side, price, approved, confidence_score,
                    regime, bear_objections, supporting_factors, snapshot_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    time.time(),
                    signal.symbol,
                    signal.side.upper(),
                    signal.price,
                    1 if verdict.approved else 0,
                    verdict.confidence_score,
                    verdict.regime,
                    json.dumps(verdict.bear_objections, ensure_ascii=False),
                    json.dumps(verdict.supporting_factors, ensure_ascii=False),
                    json.dumps(snap_summary, ensure_ascii=False),
                ),
            )
            conn.commit()
        finally:
            conn.close()
