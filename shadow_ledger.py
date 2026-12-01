"""Shadow Account Ledger & Reconciliador Contrafactual (inspirado no `Vibe-Trading`).

Permite registrar TODOS os sinais do Argon v4.0 (aprovados e vetados pelo Bear),
acompanhar posições virtuais com a mesma matemática de escada e taxa real da MEXC
e responder objetivamente: "Os vetos do Advogado do Diabo estão salvando dinheiro?"
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from intel_feeds import DEFAULT_DB_PATH


@dataclass
class ShadowConfig:
    tp_distance: float = 500.0
    sl_distance: float = 420.0
    stage1_trigger: float = 350.0
    stage1_lock: float = 200.0
    stage2_trigger: float = 430.0
    stage2_lock: float = 320.0
    contract_vol: int = 2
    taker_fee_rate: float = 0.0008
    max_hold_seconds: float = 8 * 3600.0


class ShadowLedger:
    """Gerencia trades virtuais (aprovados + contrafactuais vetados) no SQLite."""

    def __init__(
        self,
        db_path: Path = DEFAULT_DB_PATH,
        config: ShadowConfig | None = None,
    ) -> None:
        self.db_path = db_path
        self.cfg = config or ShadowConfig()
        self._init_tables()

    def _init_tables(self) -> None:
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS shadow_trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    opened_ts REAL NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    sl_price REAL NOT NULL,
                    tp_price REAL NOT NULL,
                    stage INTEGER NOT NULL DEFAULT 0,
                    bear_approved INTEGER NOT NULL,
                    bear_score REAL NOT NULL,
                    bear_reasons TEXT,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    closed_ts REAL,
                    exit_price REAL,
                    exit_reason TEXT,
                    gross_pnl REAL,
                    fee_usdt REAL,
                    net_pnl REAL
                )
                """
            )
            conn.commit()
        finally:
            conn.close()

    def record_signal(
        self,
        symbol: str,
        side: str,
        entry_price: float,
        approved: bool,
        confidence_score: float,
        reasons: list[str],
        now_ts: float | None = None,
    ) -> int:
        """Abre um trade sombra (aprovado ou contrafactual vetado) na base."""
        ts = now_ts if now_ts is not None else time.time()
        is_long = side.upper() == "LONG"
        sl = entry_price - self.cfg.sl_distance if is_long else entry_price + self.cfg.sl_distance
        tp = entry_price + self.cfg.tp_distance if is_long else entry_price - self.cfg.tp_distance

        conn = sqlite3.connect(self.db_path)
        try:
            cur = conn.execute(
                """
                INSERT INTO shadow_trades (
                    opened_ts, symbol, side, entry_price, sl_price, tp_price,
                    stage, bear_approved, bear_score, bear_reasons, status
                ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, 'OPEN')
                """,
                (
                    ts,
                    symbol,
                    side.upper(),
                    entry_price,
                    sl,
                    tp,
                    1 if approved else 0,
                    confidence_score,
                    json.dumps(reasons, ensure_ascii=False),
                ),
            )
            conn.commit()
            return int(cur.lastrowid or 0)
        finally:
            conn.close()

    def update_open_positions(
        self, symbol: str, current_price: float, now_ts: float | None = None
    ) -> list[dict[str, Any]]:
        """Atualiza escada de stop e fecha posições virtuais que bateram TP/SL/Tempo."""
        ts = now_ts if now_ts is not None else time.time()
        closed_now: list[dict[str, Any]] = []
        vol_btc = self.cfg.contract_vol * 0.0001

        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM shadow_trades WHERE status = 'OPEN' AND symbol = ?",
                (symbol,),
            ).fetchall()

            for row in rows:
                trade_id = int(row["id"])
                is_long = row["side"] == "LONG"
                entry = float(row["entry_price"])
                sl = float(row["sl_price"])
                tp = float(row["tp_price"])
                stage = int(row["stage"])
                opened_ts = float(row["opened_ts"])

                move_pts = (current_price - entry) if is_long else (entry - current_price)
                if stage < 2 and move_pts >= self.cfg.stage2_trigger:
                    stage = 2
                    sl = entry + self.cfg.stage2_lock if is_long else entry - self.cfg.stage2_lock
                elif stage < 1 and move_pts >= self.cfg.stage1_trigger:
                    stage = 1
                    sl = entry + self.cfg.stage1_lock if is_long else entry - self.cfg.stage1_lock

                exit_reason = None
                exit_price = None
                if (is_long and current_price >= tp) or (not is_long and current_price <= tp):
                    exit_reason = "TAKE_PROFIT"
                    exit_price = tp
                elif (is_long and current_price <= sl) or (not is_long and current_price >= sl):
                    exit_reason = f"LOCK_STAGE{stage}" if stage > 0 else "STOP_LOSS"
                    exit_price = sl
                elif ts - opened_ts >= self.cfg.max_hold_seconds:
                    exit_reason = "TIME_EXIT"
                    exit_price = current_price

                if exit_reason is not None and exit_price is not None:
                    gross = ((exit_price - entry) if is_long else (entry - exit_price)) * vol_btc
                    fee = ((entry + exit_price) * vol_btc) * self.cfg.taker_fee_rate
                    net = gross - fee
                    conn.execute(
                        """
                        UPDATE shadow_trades
                        SET status = 'CLOSED', stage = ?, sl_price = ?, closed_ts = ?,
                            exit_price = ?, exit_reason = ?, gross_pnl = ?, fee_usdt = ?, net_pnl = ?
                        WHERE id = ?
                        """,
                        (
                            stage,
                            sl,
                            ts,
                            exit_price,
                            exit_reason,
                            round(gross, 6),
                            round(fee, 6),
                            round(net, 6),
                            trade_id,
                        ),
                    )
                    closed_now.append({
                        "id": trade_id,
                        "side": row["side"],
                        "bear_approved": bool(row["bear_approved"]),
                        "exit_reason": exit_reason,
                        "net_pnl": round(net, 4),
                    })
                elif stage != int(row["stage"]):
                    conn.execute(
                        "UPDATE shadow_trades SET stage = ?, sl_price = ? WHERE id = ?",
                        (stage, sl, trade_id),
                    )

            conn.commit()
        finally:
            conn.close()

        return closed_now

    def reconcile_open_with_klines(
        self,
        symbol: str,
        df_5m: Any,
    ) -> list[dict[str, Any]]:
        """Reconcilia trades sombra abertos varrendo velas intermediárias de 5m.

        Garante que travas de lucro intrabar (`STAGE1`, `STAGE2`) ou `TAKE_PROFIT`
        ocorridos enquanto o processo da GUI estava fechado sejam capturados com precisão.
        """
        if df_5m is None or len(df_5m) == 0:
            return []

        vol_btc = self.cfg.contract_vol * 0.0001
        closed_now: list[dict[str, Any]] = []

        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM shadow_trades WHERE status = 'OPEN' AND symbol = ?",
                (symbol,),
            ).fetchall()

            for row in rows:
                trade_id = int(row["id"])
                is_long = row["side"] == "LONG"
                entry = float(row["entry_price"])
                sl = float(row["sl_price"])
                tp = float(row["tp_price"])
                stage = int(row["stage"])
                opened_ts = float(row["opened_ts"])

                bars = df_5m[df_5m["time"] >= int(opened_ts)]
                if len(bars) == 0:
                    continue

                exit_reason = None
                exit_price = None
                exit_ts = None

                for b in bars.itertuples():
                    b_ts = float(b.time)
                    hi = float(b.high)
                    lo = float(b.low)
                    cl = float(b.close)

                    if is_long:
                        if lo <= sl:
                            exit_price = sl
                            exit_reason = f"LOCK_STAGE{stage}" if stage > 0 else "STOP_LOSS"
                            exit_ts = b_ts
                            break
                        best_move = hi - entry
                        if stage < 2 and best_move >= self.cfg.stage2_trigger:
                            stage = 2
                            sl = entry + self.cfg.stage2_lock
                        elif stage < 1 and best_move >= self.cfg.stage1_trigger:
                            stage = 1
                            sl = entry + self.cfg.stage1_lock
                        if hi >= tp:
                            exit_price = tp
                            exit_reason = "TAKE_PROFIT"
                            exit_ts = b_ts
                            break
                    else:
                        if hi >= sl:
                            exit_price = sl
                            exit_reason = f"LOCK_STAGE{stage}" if stage > 0 else "STOP_LOSS"
                            exit_ts = b_ts
                            break
                        best_move = entry - lo
                        if stage < 2 and best_move >= self.cfg.stage2_trigger:
                            stage = 2
                            sl = entry - self.cfg.stage2_lock
                        elif stage < 1 and best_move >= self.cfg.stage1_trigger:
                            stage = 1
                            sl = entry - self.cfg.stage1_lock
                        if lo <= tp:
                            exit_price = tp
                            exit_reason = "TAKE_PROFIT"
                            exit_ts = b_ts
                            break

                    if b_ts - opened_ts >= self.cfg.max_hold_seconds:
                        exit_price = cl
                        exit_reason = "TIME_EXIT"
                        exit_ts = b_ts
                        break

                if exit_reason is not None and exit_price is not None and exit_ts is not None:
                    gross = ((exit_price - entry) if is_long else (entry - exit_price)) * vol_btc
                    fee = ((entry + exit_price) * vol_btc) * self.cfg.taker_fee_rate
                    net = gross - fee
                    conn.execute(
                        """
                        UPDATE shadow_trades
                        SET status = 'CLOSED', stage = ?, sl_price = ?, closed_ts = ?,
                            exit_price = ?, exit_reason = ?, gross_pnl = ?, fee_usdt = ?, net_pnl = ?
                        WHERE id = ?
                        """,
                        (
                            stage,
                            sl,
                            exit_ts,
                            exit_price,
                            exit_reason,
                            round(gross, 6),
                            round(fee, 6),
                            round(net, 6),
                            trade_id,
                        ),
                    )
                    closed_now.append({
                        "id": trade_id,
                        "side": row["side"],
                        "bear_approved": bool(row["bear_approved"]),
                        "exit_reason": exit_reason,
                        "net_pnl": round(net, 4),
                    })
                elif stage != int(row["stage"]):
                    conn.execute(
                        "UPDATE shadow_trades SET stage = ?, sl_price = ? WHERE id = ?",
                        (stage, sl, trade_id),
                    )

            conn.commit()
        finally:
            conn.close()

        return closed_now

    def reconcile_summary(self, symbol: str = "BTC_USDT") -> dict[str, Any]:
        """Compara Argon Bruto vs Argon Filtrado (PASS) vs Economia dos Vetos."""
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            closed = conn.execute(
                "SELECT * FROM shadow_trades WHERE symbol = ? AND status = 'CLOSED'",
                (symbol,),
            ).fetchall()
            open_cnt = conn.execute(
                "SELECT COUNT(*) FROM shadow_trades WHERE symbol = ? AND status = 'OPEN'",
                (symbol,),
            ).fetchone()[0]
        finally:
            conn.close()

        approved = [r for r in closed if int(r["bear_approved"]) == 1]
        vetoed = [r for r in closed if int(r["bear_approved"]) == 0]

        def _stats(items: list[sqlite3.Row]) -> dict[str, Any]:
            n = len(items)
            wins = sum(1 for r in items if float(r["net_pnl"] or 0.0) > 0)
            net = round(sum(float(r["net_pnl"] or 0.0) for r in items), 4)
            fees = round(sum(float(r["fee_usdt"] or 0.0) for r in items), 4)
            return {
                "trades": n,
                "wins": wins,
                "losses": n - wins,
                "win_rate": round((wins / n * 100.0), 1) if n > 0 else 0.0,
                "net_pnl": net,
                "fees_paid": fees,
            }

        approved_stats = _stats(approved)
        vetoed_stats = _stats(vetoed)
        raw_stats = _stats(list(closed))
        # Se o pnl dos vetados for negativo, o Bear economizou dinheiro!
        veto_value_saved = round(-float(vetoed_stats["net_pnl"]), 4)

        return {
            "open_shadow": int(open_cnt or 0),
            "raw_argon": raw_stats,
            "bear_approved": approved_stats,
            "bear_vetoed_counterfactual": vetoed_stats,
            "veto_value_saved_usdt": veto_value_saved,
        }
