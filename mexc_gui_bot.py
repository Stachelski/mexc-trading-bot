import os
import sys
import time
import math
import hmac
import hashlib
import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
import requests
import pandas as pd
import numpy as np
import tkinter as tk
from tkinter import ttk, scrolledtext
from dotenv import load_dotenv

from argon_advisor import ArgonAdvisor
from argon_timemachine_audit import enrich_argon_indicators

# Forçar saída UTF-8
sys.stdout.reconfigure(encoding='utf-8')

# Caminhos e Ambiente
BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
POSITION_STATE_PATH = BASE_DIR / "active_position_state.json"
load_dotenv(ENV_PATH)

API_KEY = os.getenv("MEXC_API_KEY", "").strip()
SECRET_KEY = os.getenv("MEXC_API_SECRET", os.getenv("MEXC_SECRET_KEY", "")).strip()
BASE_URL = os.getenv("MEXC_BASE_URL", "https://contract.mexc.com")
SYMBOL = "BTC_USDT"
CONTRACT_VOL = 2               # 2 Contratos = 0.0002 BTC
MAKER_FEE_RATE = 0.0000        # Taxa Maker oficial MEXC BTC_USDT = 0.00% (Post-Only type=2)
REAL_TAKER_FEE_RATE = 0.0008   # Taxa Taker conservadora em saídas a mercado (SL)
DB_PATH = Path(r"C:\Users\Caio\binance-trading-bot\trading_memory.db")

session = requests.Session()
session.headers.update({
    "Content-Type": "application/json",
    "User-Agent": "MexcArgonDualEngine/5.0"
})


def mexc_api(endpoint, method="GET", params=None, json_body=None):
    ts = str(int(time.time() * 1000))
    param_str = ""
    if params:
        param_str = "&".join([f"{k}={v}" for k, v in sorted(params.items())])
    body_str = json.dumps(json_body, separators=(',', ':')) if json_body else ""
    sign_payload = f"{API_KEY}{ts}{param_str if method == 'GET' else body_str}"
    signature = hmac.new(SECRET_KEY.encode('utf-8'), sign_payload.encode('utf-8'), hashlib.sha256).hexdigest()

    headers = {
        "ApiKey": API_KEY,
        "Request-Time": ts,
        "Signature": signature,
        "Content-Type": "application/json"
    }

    url = f"{BASE_URL}{endpoint}"
    if param_str:
        url += f"?{param_str}"

    try:
        if method == "GET":
            resp = session.get(url, headers=headers, timeout=6)
        else:
            resp = session.post(url, headers=headers, data=body_str, timeout=6)
        return resp.json()
    except Exception as e:
        return {"success": False, "message": str(e)}


class MexcArgonQuantBotGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("🧠 Argon Quant v5.0 - Dual-Engine (Trend + Reversal) | Maker 0% + SL/TP Nativo MEXC")
        self.root.geometry("800x960+30+20")
        self.root.configure(bg="#0b0f19")
        self.root.attributes("-topmost", True)

        self.is_running = False
        self._loop_generation = 0
        self._close_lock = threading.Lock()
        self.position = None
        self.total_trades = 0
        self.wins = 0
        self.losses = 0
        self.cooldown_until = 0
        self.last_signal_candle_ts = 0
        self.real_balance = 0.0
        self.bear_blocking_enabled = True
        self.advisor = ArgonAdvisor(symbol=SYMBOL)

        # === MATEMÁTICA ASSIMÉTRICA ARGON v5.0 (SEM ENFORCAMENTO PRECOCE + MAKER 0%) ===
        # Motor Reversão Calibrada (REV): Alvo +800 / Stop -420 (R:R 1.90:1) | Stage1 +450->+280 | Stage2 +620->+450
        self.tp_distance = 800.0
        self.sl_distance = 420.0
        self.stage1_trigger = 450.0
        self.stage1_lock = 280.0
        self.stage2_trigger = 620.0
        self.stage2_lock = 450.0

        # Motor Pullback de Tendência (TREND): Alvo +1200 / Stop -500 (R:R 2.40:1) | Stage1 +650->+280 | Stage2 +950->+600
        self.trend_tp_distance = 1200.0
        self.trend_sl_distance = 500.0
        self.trend_s1_trigger = 650.0
        self.trend_s1_lock = 280.0
        self.trend_s2_trigger = 950.0
        self.trend_s2_lock = 600.0

        self.setup_ui()
        self.load_history_from_db()
        self.sync_account_balance(log_it=True)
        self.check_existing_position_on_startup()
        self.root.after(800, self.auto_start_if_needed)

    def auto_start_if_needed(self):
        if not self.is_running:
            self.toggle_bot()

    def _save_position_state(self):
        try:
            if self.position:
                POSITION_STATE_PATH.write_text(json.dumps(self.position, indent=2), encoding="utf-8")
            elif POSITION_STATE_PATH.exists():
                POSITION_STATE_PATH.unlink(missing_ok=True)
        except Exception:
            pass

    def _load_position_state(self) -> dict | None:
        try:
            if POSITION_STATE_PATH.exists():
                return json.loads(POSITION_STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
        return None

    def setup_ui(self):
        style = ttk.Style()
        style.theme_use("clam")

        header = tk.Frame(self.root, bg="#131b2e", pady=10)
        header.pack(fill="x")

        lbl_title = tk.Label(
            header,
            text="🧠 ARGON v5.0 DUAL-ENGINE (TREND PULLBACK + REVERSÃO) | MAKER POST-ONLY + SL/TP NATIVO",
            font=("Segoe UI", 10, "bold"),
            fg="#38bdf8",
            bg="#131b2e"
        )
        lbl_title.pack()
        lbl_sub = tk.Label(
            header,
            text=f"Par: {SYMBOL} | REV: TP +$800 / SL -$420 (Trava +450->+280) | TREND: TP +$1200 / SL -$500 | Ordem Maker 0% + Proteção na Corretora",
            font=("Segoe UI", 8),
            fg="#94a3b8",
            bg="#131b2e"
        )
        lbl_sub.pack(pady=(2, 0))

        dash_frame = tk.Frame(self.root, bg="#0b0f19", pady=4)
        dash_frame.pack(fill="x", padx=12)

        c_saldo = tk.LabelFrame(dash_frame, text=" Saldo Futuros MEXC (Ao Vivo) ", font=("Segoe UI", 9, "bold"), fg="#38bdf8", bg="#131b2e", padx=10, pady=5)
        c_saldo.pack(side="left", fill="both", expand=True, padx=(0, 4))

        self.lbl_balance = tk.Label(c_saldo, text="$0.00 USDT", font=("Consolas", 15, "bold"), fg="#4ade80", bg="#131b2e")
        self.lbl_balance.pack(anchor="w")
        self.lbl_profit = tk.Label(c_saldo, text="Histórico MEXC: Carregando...", font=("Segoe UI", 9), fg="#cbd5e1", bg="#131b2e")
        self.lbl_profit.pack(anchor="w")

        c_preco = tk.LabelFrame(dash_frame, text=" Preço Bitcoin (Tempo Real) ", font=("Segoe UI", 9, "bold"), fg="#38bdf8", bg="#131b2e", padx=10, pady=5)
        c_preco.pack(side="right", fill="both", expand=True, padx=(4, 0))

        self.lbl_price = tk.Label(c_preco, text="Conectando...", font=("Consolas", 15, "bold"), fg="#f8fafc", bg="#131b2e")
        self.lbl_price.pack(anchor="w")
        self.lbl_status = tk.Label(c_preco, text="Status: Aguardando início", font=("Segoe UI", 9), fg="#94a3b8", bg="#131b2e")
        self.lbl_status.pack(anchor="w")

        indicator_frame = tk.LabelFrame(self.root, text=" 🧭 Radar Dual-Engine 5M (1.200 Velas Aquecidas: EMA200 + ADX14 + VaR95 + Z-Score) ", font=("Segoe UI", 9, "bold"), fg="#a855f7", bg="#131b2e", padx=10, pady=5)
        indicator_frame.pack(fill="x", padx=12, pady=3)

        self.lbl_regime_info = tk.Label(indicator_frame, text="Estado Quant: Carregando histórico completo de 1.200 velas...", font=("Segoe UI", 9, "bold"), fg="#fbbf24", bg="#131b2e")
        self.lbl_regime_info.pack(anchor="w")

        self.lbl_channel_info = tk.Label(indicator_frame, text="Z-Score(3v): -- | RSI: -- | ADX14: -- | VaR95: -- bps | Dist EMA200: --", font=("Segoe UI", 9), fg="#cbd5e1", bg="#131b2e")
        self.lbl_channel_info.pack(anchor="w")

        self.lbl_signal_state = tk.Label(indicator_frame, text="Radar Argon v5.0: Conectando aos servidores da MEXC...", font=("Segoe UI", 9, "italic"), fg="#38bdf8", bg="#131b2e")
        self.lbl_signal_state.pack(anchor="w", pady=(2, 0))

        self.lbl_intel_info = tk.Label(
            indicator_frame,
            text="Bear Advocate: Carregando News Shield, Funding, OI, Fincept, AutoHedge e Shadow Ledger...",
            font=("Consolas", 8),
            fg="#94a3b8",
            bg="#131b2e"
        )
        self.lbl_intel_info.pack(anchor="w", pady=(2, 0))

        pos_frame = tk.LabelFrame(self.root, text=" ⚡ Operação Ativa (Protegida com SL/TP Nativo na MEXC + Escada Assimétrica) ", font=("Segoe UI", 9, "bold"), fg="#fbbf24", bg="#131b2e", padx=10, pady=5)
        pos_frame.pack(fill="x", padx=12, pady=3)

        self.lbl_pos_info = tk.Label(pos_frame, text="NENHUMA OPERAÇÃO ABERTA (Vigiando Pullback de Tendência e Exaustão Limpa)", font=("Consolas", 9, "bold"), fg="#94a3b8", bg="#131b2e")
        self.lbl_pos_info.pack(anchor="w")

        btn_frame = tk.Frame(self.root, bg="#0b0f19", pady=4)
        btn_frame.pack(fill="x", padx=12)

        self.btn_toggle = tk.Button(
            btn_frame,
            text="▶️ INICIAR ROBÔ ARGON v5.0",
            font=("Segoe UI", 10, "bold"),
            bg="#16a34a",
            fg="white",
            activebackground="#15803d",
            activeforeground="white",
            relief="flat",
            cursor="hand2",
            pady=7,
            command=self.toggle_bot
        )
        self.btn_toggle.pack(side="left", fill="both", expand=True, padx=(0, 4))

        self.btn_close_manual = tk.Button(
            btn_frame,
            text="🚨 REALIZAR LUCRO / FECHAR AGORA",
            font=("Segoe UI", 9, "bold"),
            bg="#eab308",
            fg="#0b0f19",
            activebackground="#ca8a04",
            activeforeground="#0b0f19",
            relief="flat",
            cursor="hand2",
            pady=7,
            command=self.manual_close_position
        )
        self.btn_close_manual.pack(side="left", fill="both", expand=True, padx=4)

        self.btn_bear_mode = tk.Button(
            btn_frame,
            text="🛡️ Bear: ATIVO (Veta)",
            font=("Segoe UI", 9, "bold"),
            bg="#7c3aed",
            fg="white",
            activebackground="#6d28d9",
            activeforeground="white",
            relief="flat",
            cursor="hand2",
            pady=7,
            command=self.toggle_bear_mode
        )
        self.btn_bear_mode.pack(side="right", fill="both", expand=True, padx=(4, 0))

        log_frame = tk.LabelFrame(self.root, text=" 📜 Terminal de Auditoria Real v5.0 (Maker Post-Only 0% + SL/TP Nativo na Corretora) ", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#131b2e", padx=6, pady=4)
        log_frame.pack(fill="both", expand=True, padx=12, pady=(3, 8))

        self.txt_log = scrolledtext.ScrolledText(log_frame, bg="#050811", fg="#e2e8f0", font=("Consolas", 9), insertbackground="white", wrap="word")
        self.txt_log.pack(fill="both", expand=True)

    def log(self, msg):
        timestamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{timestamp}] {msg}\n"
        self.txt_log.insert("end", line)
        self.txt_log.see("end")
        try:
            with open(BASE_DIR / "bot_runtime.log", "a", encoding="utf-8") as fh:
                fh.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
        except Exception:
            pass

    def _fetch_exchange_open_position(self) -> tuple[dict | None, bool]:
        """Consulta posição aberta real na MEXC usando `openAvgPrice` oficial."""
        try:
            res = mexc_api("/api/v1/private/position/open_positions", params={"symbol": SYMBOL})
            if res and res.get("success"):
                for p in res.get("data", []):
                    hold_vol = int(p.get("holdVol", 0))
                    if p.get("symbol") == SYMBOL and hold_vol > 0:
                        side = "LONG" if p.get("positionType") == 1 else "SHORT"
                        entry = float(p.get("openAvgPrice") or p.get("holdAvgPrice") or 0.0)
                        return ({
                            "type": side,
                            "entry": entry,
                            "vol": hold_vol,
                            "position_id": p.get("positionId"),
                        }, True)
                return (None, True)
        except Exception:
            pass
        return (None, False)

    def check_existing_position_on_startup(self):
        ex_pos, ok = self._fetch_exchange_open_position()
        if not ok:
            self.log("⚠️ Aviso: não foi possível consultar posições iniciais na MEXC.")
            return
        if ex_pos is None:
            self._save_position_state()
            return

        saved = self._load_position_state()
        side = ex_pos["type"]
        entry = ex_pos["entry"]
        vol = ex_pos["vol"]

        if saved and saved.get("type") == side and abs(float(saved.get("entry", 0.0)) - entry) <= 80.0:
            self.position = saved
            self.position["entry"] = entry
            self.position["vol"] = vol
            self.log(
                f"🔎 Posição Aberta Restaurada com Estado Salvo ({saved.get('mode', 'REV')} Stage {saved.get('stage', 0)}): "
                f"{side} @ ${entry:,.2f} | Alvo: ${self.position['tp']:,.2f} | Stop: ${self.position['sl']:,.2f}"
            )
        else:
            sl = entry - self.sl_distance if side == "LONG" else entry + self.sl_distance
            tp = entry + self.tp_distance if side == "LONG" else entry - self.tp_distance
            self.position = {
                "type": side,
                "mode": "REV",
                "entry": entry,
                "vol": vol,
                "sl": sl,
                "tp": tp,
                "s1_trig": self.stage1_trigger,
                "s1_lock": self.stage1_lock,
                "s2_trig": self.stage2_trigger,
                "s2_lock": self.stage2_lock,
                "stage": 0,
                "entry_fee_rate": MAKER_FEE_RATE,
                "open_ts": time.time(),
                "time": datetime.now().strftime("%H:%M:%S"),
            }
            self._save_position_state()
            self.log(f"🔎 Posição Aberta Detectada na MEXC: {side} @ ${entry:,.2f} ({vol} contratos)")
            self.log(f"   -> Adotada pelo Argon v5.0! Alvo: ${tp:,.2f} | Stop: ${sl:,.2f}")

    def reconcile_exchange_position(self):
        """Detecta se o SL/TP nativo da MEXC já encerrou a posição no servidor."""
        if not self.position:
            return
        ex_pos, ok = self._fetch_exchange_open_position()
        if not ok or ex_pos is not None:
            return

        with self._close_lock:
            if not self.position:
                return
            pos = self.position
            self.position = None
            self._save_position_state()

        side = pos["type"]
        entry = float(pos["entry"])
        vol = int(pos["vol"])
        vol_btc = vol * 0.0001
        exit_price = entry
        net_pnl = 0.0
        reason = "SL/TP Nativo Executado na MEXC"

        try:
            hist = mexc_api("/api/v1/private/position/list/history_positions", params={"symbol": SYMBOL, "page_num": 1, "page_size": 5})
            if hist and hist.get("success") and hist.get("data"):
                for p in hist["data"]:
                    if p.get("symbol") == SYMBOL and abs(float(p.get("openAvgPrice", 0.0)) - entry) <= 50.0:
                        net_pnl = float(p.get("realised", 0.0))
                        exit_price = float(p.get("closeAvgPrice", entry))
                        reason = "Take Profit Nativo MEXC" if net_pnl > 0 else "Stop Loss Nativo MEXC"
                        break
        except Exception:
            pass

        if net_pnl == 0.0 and exit_price == entry:
            lp = self.fetch_live_price() or entry
            exit_price = lp
            gross = ((exit_price - entry) if side == "LONG" else (entry - exit_price)) * vol_btc
            net_pnl = gross - (entry + exit_price) * vol_btc * 0.0004

        self._record_closed_trade_to_db(pos, exit_price, net_pnl, reason)

    def sync_account_balance(self, log_it=False):
        try:
            res = mexc_api("/api/v1/private/account/assets")
            if res and res.get("success"):
                for a in res.get("data", []):
                    if a.get("currency") == "USDT":
                        self.real_balance = float(a.get("equity", 0.0))
                        avail = float(a.get("availableBalance", 0.0))
                        self.lbl_balance.config(text=f"${self.real_balance:.2f} USDT (Livre: ${avail:.2f})")
                        if log_it:
                            self.log(f"💰 Patrimônio MEXC: ${self.real_balance:.2f} USDT (Disponível: ${avail:.2f})")
                        break
            elif res and res.get("code") == 406:
                ip_detected = res.get("_extend", {}).get("ip", "desconhecido")
                if log_it:
                    self.log(f"⚠️ ATENÇÃO: IP ({ip_detected}) não autorizado na chave API da MEXC!")
        except Exception as e:
            if log_it:
                self.log(f"Erro ao ler saldo: {e}")

    def load_history_from_db(self):
        try:
            conn = sqlite3.connect(DB_PATH)
            c = conn.cursor()
            c.execute("""
                SELECT 
                    COUNT(*), 
                    SUM(pnl), 
                    SUM(CASE WHEN outcome = 'WIN' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN outcome = 'LOSS' THEN 1 ELSE 0 END)
                FROM trades 
                WHERE symbol = 'BTC_USDT' AND id >= 726
            """)
            row = c.fetchone()
            cnt = row[0] or 0
            pnl = row[1] or 0.0
            w = row[2] or 0
            l = row[3] or 0
            wr = (w / cnt * 100.0) if cnt > 0 else 0.0

            self.lbl_profit.config(
                text=f"Argon v4/v5: {cnt} trades | {w}V - {l}D ({wr:.1f}% WR) | PnL: ${pnl:+.3f} USDT"
            )
            last_row = c.execute(
                "SELECT timestamp FROM trades WHERE symbol = ? ORDER BY id DESC LIMIT 1",
                (SYMBOL,),
            ).fetchone()
            if last_row and last_row[0]:
                try:
                    last_dt = datetime.strptime(str(last_row[0])[:19], "%Y-%m-%d %H:%M:%S")
                    rem_cd = last_dt.timestamp() + 1800
                    if rem_cd > time.time() and rem_cd > self.cooldown_until:
                        self.cooldown_until = rem_cd
                except Exception:
                    pass
            conn.close()
        except Exception as e:
            self.log(f"Erro ao ler histórico: {e}")

    def toggle_bear_mode(self):
        self.bear_blocking_enabled = not self.bear_blocking_enabled
        if self.bear_blocking_enabled:
            self.btn_bear_mode.config(text="🛡️ Bear: ATIVO (Veta)", bg="#7c3aed", activebackground="#6d28d9")
            self.log("🛡️ Bear Advocate em MODO ATIVO: sinais com VETO serão bloqueados (e simulados no ShadowLedger).")
        else:
            self.btn_bear_mode.config(text="👁️ Bear: SHADOW (Observa)", bg="#475569", activebackground="#334155")
            self.log("👁️ Bear Advocate em SHADOW MODE: sinais executam normal e o parecer é gravado apenas para auditoria.")

    def _refresh_intel_panel(self, current_price, df5=None):
        try:
            closed_shadows = self.advisor.tick_shadow(current_price)
            for item in closed_shadows:
                tag = "PASS" if item["bear_approved"] else "VETO-CONTRAFACTUAL"
                self.log(f"🧪 [Shadow #{item['id']} | {tag}] {item['side']} fechou ({item['exit_reason']}): ${item['net_pnl']:+.4f} USDT")

            snap = self.advisor.refresh_context(df_5m=df5, force=False)
            shadow = self.advisor.get_shadow_summary()
            m = snap.microstructure
            fg_txt = f"F&G:{snap.fear_greed_value}" if snap.fear_greed_value is not None else "F&G:--"
            shield_txt = "NEWS SHIELD🚨" if snap.news_shield_active else "News:OK"
            if m:
                oi_txt = f"{m.oi_change_15m_pct:+.2f}%" if m.oi_change_15m_pct is not None else "--"
                intel_line = (
                    f"Bear: {shield_txt} | {fg_txt} | Fund:{m.funding_rate*100:+.4f}% | "
                    f"OI15m:{oi_txt} | Book:{m.book_imbalance:+.2f} | "
                    f"Shadow({shadow['open_shadow']} abertos) Econ.Vetos:${shadow['veto_value_saved_usdt']:+.3f}"
                )
            else:
                intel_line = f"Bear: {shield_txt} | {fg_txt} | Shadow Econ.Vetos:${shadow['veto_value_saved_usdt']:+.3f}"
            color = "#f87171" if snap.news_shield_active else "#38bdf8"
            self.lbl_intel_info.config(text=intel_line, fg=color)
        except Exception:
            pass

    def toggle_bot(self):
        if not self.is_running:
            self.is_running = True
            self.btn_toggle.config(text="⏹️ PARAR ROBÔ", bg="#dc2626", activebackground="#b91c1c")
            self.lbl_status.config(text="Status: Operando (Argon v5.0 Dual-Engine)", fg="#4ade80")
            self.log("🚀 Argon Quant v5.0 Ativado! (Dual-Engine: Trend Pullback + Reversão Calibrada)")
            self.log("   -> Ordem Limit Post-Only (Maker 0.00%) com fallback seguro + SL/TP nativos gravados na MEXC!")
            self.log("   -> Motor REV: TP +$800 / SL -$420 (Trava 1 +$450->+$280 | Trava 2 +$620->+$450).")
            self.log("   -> Motor TREND: Pullback EMA21 a favor da EMA200 | TP +$1200 / SL -$500 (Trava 1 +$650->+$280).")
            self._loop_generation += 1
            loop_gen = self._loop_generation
            threading.Thread(target=self.trading_loop, args=(loop_gen,), daemon=True).start()
        else:
            self.is_running = False
            self.btn_toggle.config(text="▶️ RETOMAR ROBÔ", bg="#16a34a", activebackground="#15803d")
            self.lbl_status.config(text="Status: Pausado", fg="#f87171")
            self.lbl_signal_state.config(text="Radar: Robô pausado pelo usuário.", fg="#f87171")
            self.log("Robô pausado pelo usuário.")

    def fetch_live_price(self):
        try:
            url = f"{BASE_URL}/api/v1/contract/ticker?symbol={SYMBOL}"
            res = session.get(url, timeout=3).json()
            if res and res.get("success"):
                return float(res["data"]["lastPrice"])
        except Exception:
            pass
        return None

    def fetch_best_bid_ask(self) -> tuple[float | None, float | None]:
        try:
            url = f"{BASE_URL}/api/v1/contract/depth/{SYMBOL}?limit=5"
            res = session.get(url, timeout=3).json()
            if res and res.get("success"):
                data = res.get("data", {})
                bids = data.get("bids", [])
                asks = data.get("asks", [])
                bid1 = float(bids[0][0]) if bids else None
                ask1 = float(asks[0][0]) if asks else None
                return bid1, ask1
        except Exception:
            pass
        return None, None

    def fetch_quant_klines_5m(self):
        """Busca 1.200 velas Min5 para convergência real da EMA200, ADX14 e VaR95."""
        try:
            url = f"{BASE_URL}/api/v1/contract/kline/{SYMBOL}?interval=Min5"
            res = session.get(url, timeout=6).json()
            if not res or not res.get("success"):
                return None
            data = res.get("data", {})
            n_bars = 1200
            df = pd.DataFrame({
                "time": [int(x) for x in data.get("time", [])[-n_bars:]],
                "open": [float(x) for x in data.get("open", [])[-n_bars:]],
                "high": [float(x) for x in data.get("high", [])[-n_bars:]],
                "low": [float(x) for x in data.get("low", [])[-n_bars:]],
                "close": [float(x) for x in data.get("close", [])[-n_bars:]],
                "vol": [float(x) for x in data.get("vol", [])[-n_bars:]],
            })
            if df.empty or len(df) < 100:
                return None
            return enrich_argon_indicators(df)
        except Exception:
            return None

    def trading_loop(self, loop_gen=None):
        if loop_gen is None:
            loop_gen = self._loop_generation
        last_kline_fetch = 0
        last_balance_sync = 0
        last_intel_sync = 0
        df5 = None

        while self.is_running and loop_gen == self._loop_generation:
            try:
                now_ts = time.time()

                if now_ts - last_balance_sync >= 25:
                    self.sync_account_balance(log_it=False)
                    self.reconcile_exchange_position()
                    last_balance_sync = now_ts

                live_p = self.fetch_live_price()
                if not live_p:
                    time.sleep(2)
                    continue

                current_price = live_p
                self.lbl_price.config(text=f"${current_price:,.2f} USDT")

                if now_ts - last_intel_sync >= 30:
                    self._refresh_intel_panel(current_price, df5=df5)
                    last_intel_sync = now_ts

                if self.position:
                    self.check_exit(current_price)
                    time.sleep(2)
                    continue

                if now_ts < self.cooldown_until:
                    secs_left = int(self.cooldown_until - now_ts)
                    mins, secs = divmod(secs_left, 60)
                    self.lbl_signal_state.config(
                        text=f"Cooldown Pós-Trade: Aguardando {mins}m {secs:02d}s para nova oportunidade limpa...",
                        fg="#fbbf24"
                    )
                    time.sleep(2)
                    continue

                if now_ts - last_kline_fetch >= 6 or df5 is None:
                    df5 = self.fetch_quant_klines_5m()
                    last_kline_fetch = now_ts

                if df5 is None or len(df5) < 60:
                    time.sleep(2)
                    continue

                closed_bar = df5.iloc[-2]
                prev_bar = df5.iloc[-3]
                candle_ts = int(closed_bar["time"])

                ema9 = float(closed_bar["ema9"])
                ema21 = float(closed_bar["ema21"])
                ema50 = float(closed_bar["ema50"])
                ema200 = float(closed_bar["ema200"])
                slope1h = float(closed_bar["ema200_slope_1h"])
                vs200 = float(closed_bar["close"] - ema200)
                rsi = float(closed_bar["rsi14"])
                z20 = float(closed_bar["z20"])
                pos50 = float(closed_bar["pos50"])
                dist50 = float(closed_bar["dist50"])
                adx14 = float(closed_bar["adx14"])
                var95 = float(closed_bar["var95_bps"])

                z20_min3 = float(closed_bar["z20_min3"])
                z20_max3 = float(closed_bar["z20_max3"])
                rsi_min3 = float(closed_bar["rsi_min3"])
                rsi_max3 = float(closed_bar["rsi_max3"])
                pos50_min3 = float(closed_bar["pos50_min3"])
                pos50_max3 = float(closed_bar["pos50_max3"])

                bull_stack = (ema21 > ema50 > ema200) and (slope1h >= 35.0) and (20.0 <= adx14 <= 38.0) and (var95 <= 28.0)
                bear_stack = (ema21 < ema50 < ema200) and (slope1h <= -35.0) and (20.0 <= adx14 <= 38.0) and (var95 <= 28.0)
                oversold_armed = (z20_min3 <= -1.85) and (rsi_min3 <= 36.0) and (pos50_min3 <= 0.20) and (adx14 <= 32.0) and (var95 <= 27.0)
                overbought_armed = (z20_max3 >= 1.85) and (rsi_max3 >= 64.0) and (pos50_max3 >= 0.80) and (adx14 <= 32.0) and (var95 <= 27.0)

                if bull_stack or bear_stack:
                    dir_txt = "ALTA (LONG Pullback EMA21)" if bull_stack else "BAIXA (SHORT Pullback EMA21)"
                    self.lbl_regime_info.config(
                        text=f"🔥 MODO TENDÊNCIA ATIVO: {dir_txt} | Slope 1h: {slope1h:+.0f} | ADX: {adx14:.1f}",
                        fg="#38bdf8"
                    )
                elif oversold_armed:
                    self.lbl_regime_info.config(
                        text=f"🟢 EXAUSTÃO PROFUNDA ARMADA! (Z: {z20_min3:.2f} | RSI: {rsi_min3:.1f} | ADX: {adx14:.1f}) -> Virada > EMA9 (${ema9:,.0f})",
                        fg="#4ade80"
                    )
                elif overbought_armed:
                    self.lbl_regime_info.config(
                        text=f"🔴 EXAUSTÃO DE TOPO ARMADA! (Z: +{z20_max3:.2f} | RSI: {rsi_max3:.1f} | ADX: {adx14:.1f}) -> Perda < EMA9 (${ema9:,.0f})",
                        fg="#f87171"
                    )
                else:
                    self.lbl_regime_info.config(
                        text=f"⚪ AGUARDANDO SETUP LIMPO (EMA200: ${ema200:,.0f} | EMA50: ${ema50:,.0f} | ADX: {adx14:.1f} | VaR95: {var95:.1f}bps)",
                        fg="#cbd5e1"
                    )

                self.lbl_channel_info.config(
                    text=f"Z(3v): [{z20_min3:+.2f}..{z20_max3:+.2f}] | RSI: {rsi:.1f} | ADX14: {adx14:.1f} | VaR95: {var95:.1f}bps | vsEMA200: {vs200:+.0f} pts"
                )

                if candle_ts != self.last_signal_candle_ts:
                    # Cruzamentos limpos (sem exigir close > prev_high que atrasava a entrada em +250 pts!)
                    cu21 = (float(prev_bar["close"]) <= float(prev_bar["ema21"])) and (float(closed_bar["close"]) > ema21) and (float(closed_bar["close"]) > float(closed_bar["open"]))
                    cd21 = (float(prev_bar["close"]) >= float(prev_bar["ema21"])) and (float(closed_bar["close"]) < ema21) and (float(closed_bar["close"]) < float(closed_bar["open"]))
                    cu9 = (float(prev_bar["close"]) <= float(prev_bar["ema9"])) and (float(closed_bar["close"]) > ema9) and (float(closed_bar["close"]) > float(closed_bar["open"]))
                    cd9 = (float(prev_bar["close"]) >= float(prev_bar["ema9"])) and (float(closed_bar["close"]) < ema9) and (float(closed_bar["close"]) < float(closed_bar["open"]))

                    sig_side = None
                    sig_mode = "REV"
                    motivo = ""

                    # 1. Motor TREND (Pullback EMA21 a favor da tendência macro empilhada)
                    if bull_stack and rsi_min3 <= 42.0 and cu21:
                        sig_side = "LONG"
                        sig_mode = "TREND"
                        motivo = f"Pullback Tendência Alta EMA21 (Slope1h=+{slope1h:.0f}, RSI_min3={rsi_min3:.0f}, ADX={adx14:.0f})"
                    elif bear_stack and rsi_max3 >= 58.0 and cd21:
                        sig_side = "SHORT"
                        sig_mode = "TREND"
                        motivo = f"Pullback Tendência Baixa EMA21 (Slope1h={slope1h:.0f}, RSI_max3={rsi_max3:.0f}, ADX={adx14:.0f})"
                    # 2. Motor REV (Reversão Elástica Calibrada com espaço real até a média e sem lutar contra tendência forte)
                    elif oversold_armed and cu9 and (-360.0 <= dist50 <= -80.0):
                        if not ((vs200 < -50.0 or slope1h < -10.0) and rsi_min3 > 26.0):
                            sig_side = "LONG"
                            sig_mode = "REV"
                            motivo = f"Reversão Calibrada v5.0 (Z={z20_min3:.2f}, RSI={rsi_min3:.0f}, dist50={dist50:.0f})"
                    elif overbought_armed and cd9 and (80.0 <= dist50 <= 360.0):
                        if not ((vs200 > 50.0 or slope1h > 10.0) and rsi_max3 < 74.0):
                            sig_side = "SHORT"
                            sig_mode = "REV"
                            motivo = f"Reversão Calibrada v5.0 (Z=+{z20_max3:.2f}, RSI={rsi_max3:.0f}, dist50=+{dist50:.0f})"

                    if sig_side is not None:
                        self.last_signal_candle_ts = candle_ts
                        strat_label = "ArgonTrend_v5.0" if sig_mode == "TREND" else "ArgonRev_v5.0"
                        z_ext = z20_min3 if sig_side == "LONG" else z20_max3
                        r_ext = rsi_min3 if sig_side == "LONG" else rsi_max3

                        allow_trade = True
                        try:
                            verdict = self.advisor.evaluate_entry(
                                side=sig_side,
                                price=float(closed_bar["close"]),
                                rsi14=rsi,
                                z20=z20,
                                dist50=dist50,
                                df_5m=df5,
                                record_shadow=True,
                                persist_audit=True,
                                z20_ext3=z_ext,
                                rsi_ext3=r_ext,
                                strategy_name=strat_label,
                            )
                            tag = "PASS ✅" if verdict.approved else "VETO 🛑"
                            self.log(f"🐻 [BEAR ADVOCATE | {strat_label}] {sig_side} -> {tag} | Score: {verdict.confidence_score:.2f} | Regime: {verdict.regime}")
                            for obj in verdict.bear_objections:
                                self.log(f"   ⛔ VETO: {obj}")
                            for warn in verdict.warnings:
                                self.log(f"   ⚠️ AVISO: {warn}")
                            for sup in verdict.supporting_factors:
                                self.log(f"   ✅ A FAVOR: {sup}")
                            if self.bear_blocking_enabled and not verdict.approved:
                                allow_trade = False
                                self.log("🛡️ Ordem bloqueada pelo Bear Advocate (registrada no ShadowLedger).")
                        except Exception as adv_err:
                            self.log(f"⚠️ Aviso Bear Advocate: {adv_err}")

                        if allow_trade:
                            fresh_price = self.fetch_live_price() or float(closed_bar["close"])
                            self.execute_real_trade(sig_side, fresh_price, rsi, motivo, ema_diff=dist50, mode=sig_mode)
                    else:
                        if bull_stack or bear_stack:
                            self.lbl_signal_state.config(
                                text=f"Radar v5.0 [TREND]: Tendência alinhada! Aguardando pullback no RSI e retomada da EMA21 (${ema21:,.0f})...",
                                fg="#38bdf8"
                            )
                        elif oversold_armed or overbought_armed:
                            self.lbl_signal_state.config(
                                text=f"Radar v5.0 [REV]: Exaustão |Z|>=1.85 armada! Aguardando fechamento cruzando EMA9 (${ema9:,.0f})...",
                                fg="#4ade80" if oversold_armed else "#f87171"
                            )
                        else:
                            self.lbl_signal_state.config(
                                text="Radar Argon v5.0: Vigiando Tendência EMA200 (TREND +$1200) ou Exaustão |Z|>=1.85 com ADX<=32 (REV +$800)...",
                                fg="#38bdf8"
                            )

            except Exception as e:
                self.log(f"Erro no ciclo: {e}")

            time.sleep(2)

    def execute_real_trade(self, side, price, rsi, motivo="Sinal Argon v5.0", ema_diff=0.0, mode="REV"):
        side_code = 1 if side == "LONG" else 3
        if mode == "TREND":
            tp_dist, sl_dist = self.trend_tp_distance, self.trend_sl_distance
            s1_t, s1_l = self.trend_s1_trigger, self.trend_s1_lock
            s2_t, s2_l = self.trend_s2_trigger, self.trend_s2_lock
        else:
            tp_dist, sl_dist = self.tp_distance, self.sl_distance
            s1_t, s1_l = self.stage1_trigger, self.stage1_lock
            s2_t, s2_l = self.stage2_trigger, self.stage2_lock

        bid1, ask1 = self.fetch_best_bid_ask()
        maker_price = round(bid1 if (side == "LONG" and bid1) else (ask1 if (side == "SHORT" and ask1) else price), 1)
        init_sl = round((maker_price - sl_dist) if side == "LONG" else (maker_price + sl_dist), 1)
        init_tp = round((maker_price + tp_dist) if side == "LONG" else (maker_price - tp_dist), 1)

        filled = False
        entry_fee_rate = MAKER_FEE_RATE

        # 1. Tenta Ordem Post-Only Maker (type=2, Taxa 0.00% na MEXC!) já com stopLossPrice e takeProfitPrice nativos
        res_maker = mexc_api("/api/v1/private/order/create", method="POST", json_body={
            "symbol": SYMBOL,
            "price": maker_price,
            "vol": CONTRACT_VOL,
            "leverage": 10,
            "side": side_code,
            "type": 2,      # Post-Only Maker (0.00% fee!)
            "openType": 1,  # Isolada
            "stopLossPrice": init_sl,
            "takeProfitPrice": init_tp,
        })

        if res_maker and res_maker.get("success"):
            self.log(f"📌 Ordem Post-Only MAKER (0% taxa) apregoada @ ${maker_price:,.1f} com SL=${init_sl:,.1f} / TP=${init_tp:,.1f} nativos...")
            for _ in range(10):
                time.sleep(1.0)
                ex_pos, ok = self._fetch_exchange_open_position()
                if ok and ex_pos and ex_pos["type"] == side:
                    filled = True
                    price = ex_pos["entry"]
                    break
            if not filled:
                mexc_api("/api/v1/private/order/cancel_all", method="POST", json_body={"symbol": SYMBOL})
                self.log("⏱️ Post-Only não preencheu em 10s; verificando preço para fallback seguro...")
        elif res_maker and res_maker.get("code") == 406:
            ip_detected = res_maker.get("_extend", {}).get("ip", "desconhecido")
            self.log(f"❌ BLOQUEIO DE IP: IP {ip_detected} não autorizado na MEXC.")
            self.cooldown_until = time.time() + 30
            return

        # 2. Fallback para Mercado (sem stopLossPrice no body para evitar erro 5003 da MEXC!)
        if not filled:
            now_p = self.fetch_live_price() or price
            slippage = (now_p - maker_price) if side == "LONG" else (maker_price - now_p)
            if slippage > 70.0:
                self.log(f"🛡️ Entrada abortada: preço esticou +{slippage:.1f} pts acima do gatilho (evitando comprar topo).")
                self.cooldown_until = time.time() + 300
                return

            res_mkt = mexc_api("/api/v1/private/order/create", method="POST", json_body={
                "symbol": SYMBOL,
                "price": 0,
                "vol": CONTRACT_VOL,
                "leverage": 10,
                "side": side_code,
                "type": 5,
                "openType": 1,
            })
            if not (res_mkt and res_mkt.get("success")):
                self.log(f"❌ Erro ao enviar ordem para a MEXC: {res_mkt}")
                self.cooldown_until = time.time() + 20
                return
            entry_fee_rate = REAL_TAKER_FEE_RATE
            time.sleep(0.8)
            ex_pos, ok = self._fetch_exchange_open_position()
            price = ex_pos["entry"] if (ok and ex_pos and ex_pos["entry"] > 0) else now_p
            filled = True

            # Anexa SL/TP nativos na posição recém-aberta pelo endpoint dedicado da MEXC
            if ok and ex_pos and ex_pos.get("position_id"):
                sl_attach = round((price - sl_dist) if side == "LONG" else (price + sl_dist), 1)
                tp_attach = round((price + tp_dist) if side == "LONG" else (price - tp_dist), 1)
                res_sl = mexc_api("/api/v1/private/stoporder/place", method="POST", json_body={
                    "positionId": ex_pos["position_id"],
                    "vol": CONTRACT_VOL,
                    "stopLossPrice": sl_attach,
                    "takeProfitPrice": tp_attach,
                    "lossTrend": 1,
                    "profitTrend": 1,
                })
                if res_sl and res_sl.get("success"):
                    self.log(f"🛡️ SL/TP nativos anexados na MEXC (SL=${sl_attach:,.1f} / TP=${tp_attach:,.1f}).")
                else:
                    self.log(f"⚠️ Aviso ao anexar SL/TP nativo (gerenciado via monitor local): {res_sl}")

        # Calcula SL e TP sobre o preço REAL executado (`openAvgPrice`)
        sl = round((price - sl_dist) if side == "LONG" else (price + sl_dist), 1)
        tp = round((price + tp_dist) if side == "LONG" else (price - tp_dist), 1)

        self.position = {
            "type": side,
            "mode": mode,
            "entry": price,
            "vol": CONTRACT_VOL,
            "sl": sl,
            "tp": tp,
            "s1_trig": s1_t,
            "s1_lock": s1_l,
            "s2_trig": s2_t,
            "s2_lock": s2_l,
            "stage": 0,
            "entry_fee_rate": entry_fee_rate,
            "rsi_at_entry": float(rsi),
            "ema_diff_at_entry": float(ema_diff),
            "open_ts": time.time(),
            "time": datetime.now().strftime("%H:%M:%S"),
        }
        self._save_position_state()

        notional = CONTRACT_VOL * 0.0001 * price
        fee_tag = "MAKER 0%" if entry_fee_rate == 0.0 else "TAKER"
        self.log(f"🎯 ORDEM ARGON v5.0 [{mode} | {fee_tag}]! {side} @ ${price:,.2f} ({motivo})")
        self.log(f"   -> Lote: {CONTRACT_VOL} Contratos (~${notional:.1f} notional) | SL/TP Nativos Ativos na MEXC")
        self.log(f"   -> Alvo: ${tp:,.2f} (+${tp_dist:.0f} pts) | Stop: ${sl:,.2f} (-${sl_dist:.0f} pts)")
        self.sync_account_balance(log_it=False)

    def manual_close_position(self):
        if not self.position:
            self.log("⚠️ Nenhuma operação aberta para fechar.")
            return

        live_p = self.fetch_live_price()
        price = live_p if live_p else self.position["entry"]
        self.close_real_position(price, "FECHAMENTO MANUAL", "Fechado pelo Usuário")

    def check_exit(self, current_price):
        pos = self.position
        if not pos:
            return
        side = pos["type"]
        entry = float(pos["entry"])
        tp = float(pos["tp"])
        stage = int(pos.get("stage", 0))
        s1_trig = float(pos.get("s1_trig", self.stage1_trigger))
        s1_lock = float(pos.get("s1_lock", self.stage1_lock))
        s2_trig = float(pos.get("s2_trig", self.stage2_trigger))
        s2_lock = float(pos.get("s2_lock", self.stage2_lock))
        in_fee = float(pos.get("entry_fee_rate", MAKER_FEE_RATE))
        open_ts = float(pos.get("open_ts", time.time()))
        vol_btc = int(pos["vol"]) * 0.0001
        fee_est = (entry * in_fee + current_price * MAKER_FEE_RATE) * vol_btc

        is_long = side == "LONG"
        move_pts = (current_price - entry) if is_long else (entry - current_price)
        gross_pnl = move_pts * vol_btc
        net_pnl = gross_pnl - fee_est

        if stage < 2 and move_pts >= s2_trig:
            pos["sl"] = round((entry + s2_lock) if is_long else (entry - s2_lock), 1)
            pos["stage"] = 2
            self._save_position_state()
            self.log(f"🔥 TRAILING ESTÁGIO 2: BTC andou +${move_pts:.0f} pts! Stop travado em +${s2_lock:.0f} (${pos['sl']:,.1f})!")
        elif stage < 1 and move_pts >= s1_trig:
            pos["sl"] = round((entry + s1_lock) if is_long else (entry - s1_lock), 1)
            pos["stage"] = 1
            self._save_position_state()
            self.log(f"🛡️ LUCRO PROTEGIDO ESTÁGIO 1: BTC andou +${move_pts:.0f} pts! Stop travado em +${s1_lock:.0f} (${pos['sl']:,.1f})!")

        hit_tp = (current_price >= tp) if is_long else (current_price <= tp)
        hit_sl = (current_price <= pos["sl"]) if is_long else (current_price >= pos["sl"])

        if hit_tp:
            self.close_real_position(current_price, "TAKE PROFIT", f"Alvo v5.0 ({pos.get('mode', 'REV')}) Atingido")
        elif hit_sl:
            reason = f"Lucro Garantido Estágio {pos['stage']}" if pos.get("stage", 0) > 0 else "Stop Loss Estrutural"
            self.close_real_position(current_price, "STOP", reason)
        elif (time.time() - open_ts > 10 * 3600):
            self.close_real_position(current_price, "TIME EXIT", "Saída por Tempo (10h)")
        else:
            self.update_running_position_ui(side, entry, net_pnl, pos["sl"], tp, current_price, pos.get("stage", 0), pos.get("mode", "REV"))

    def update_running_position_ui(self, side, entry, net_pnl, sl, tp, current_price, stage, mode="REV"):
        color = "#4ade80" if net_pnl >= 0 else "#f87171"
        dist_tp = abs(tp - current_price)
        dist_sl = abs(current_price - sl)
        stage_tag = f" [ESTÁGIO {stage}]" if stage > 0 else ""
        self.lbl_pos_info.config(
            text=f"[{mode}] {side} @ ${entry:,.2f} | PnL Est: {'+' if net_pnl >= 0 else ''}${net_pnl:.3f} USDT | Alvo a ${dist_tp:.0f} | Stop a ${dist_sl:.0f}{stage_tag}",
            fg=color
        )

    def _record_closed_trade_to_db(self, pos: dict, exit_price: float, net_pnl: float, reason: str):
        side = pos["type"]
        entry = float(pos["entry"])
        outcome = "WIN" if net_pnl >= 0 else "LOSS"
        if outcome == "WIN":
            self.wins += 1
            self.log(f"🎯 VITÓRIA REAL AUDITADA! (+${net_pnl:.4f} USDT LÍQUIDO) | {reason} @ ${exit_price:,.2f}")
        else:
            self.losses += 1
            self.log(f"🛑 SAÍDA (-${abs(net_pnl):.4f} USDT LÍQUIDO) | {reason} @ ${exit_price:,.2f}")

        try:
            conn = sqlite3.connect(DB_PATH)
            c = conn.cursor()
            c.execute("""
                INSERT INTO trades (timestamp, symbol, side, entry_price, exit_price, pnl, outcome, reason, rsi_at_entry, ema_diff_at_entry)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                SYMBOL,
                side,
                entry,
                exit_price,
                net_pnl,
                outcome,
                reason,
                float(pos.get("rsi_at_entry", 50.0)),
                float(pos.get("ema_diff_at_entry", 0.0)),
            ))
            conn.commit()
            conn.close()
        except Exception:
            pass

        self.total_trades += 1
        self.cooldown_until = time.time() + 1800
        self.sync_account_balance(log_it=True)
        self.load_history_from_db()
        self.lbl_pos_info.config(text="NENHUMA OPERAÇÃO ABERTA (Em Cooldown Anti-Reentrada de 30m)", fg="#94a3b8")

    def close_real_position(self, exit_price, outcome_type, reason):
        with self._close_lock:
            if not self.position:
                return
            pos = self.position
            self.position = None
            self._save_position_state()

        side = pos["type"]
        entry = float(pos["entry"])
        vol = int(pos["vol"])
        vol_btc = vol * 0.0001
        in_fee = float(pos.get("entry_fee_rate", MAKER_FEE_RATE))

        # Antes de enviar ordem a mercado, verifica se o SL/TP nativo da MEXC já zerou a posição!
        ex_pos, ok = self._fetch_exchange_open_position()
        out_fee = MAKER_FEE_RATE
        if not ok or ex_pos is not None:
            close_side = 4 if side == "LONG" else 2
            # Em TAKE PROFIT tenta Post-Only Maker rápido (3s) antes de Market para economizar a taxa de saída!
            closed_maker = False
            if outcome_type == "TAKE PROFIT":
                bid1, ask1 = self.fetch_best_bid_ask()
                lim_p = round(ask1 if (side == "LONG" and ask1) else (bid1 if (side == "SHORT" and bid1) else exit_price), 1)
                r_lim = mexc_api("/api/v1/private/order/create", method="POST", json_body={
                    "symbol": SYMBOL, "price": lim_p, "vol": vol, "leverage": 10,
                    "side": close_side, "type": 2, "openType": 1,
                })
                if r_lim and r_lim.get("success"):
                    for _ in range(3):
                        time.sleep(1.0)
                        ep_chk, ok_chk = self._fetch_exchange_open_position()
                        if ok_chk and ep_chk is None:
                            closed_maker = True
                            exit_price = lim_p
                            break
                    if not closed_maker:
                        mexc_api("/api/v1/private/order/cancel_all", method="POST", json_body={"symbol": SYMBOL})

            if not closed_maker:
                mexc_api("/api/v1/private/order/create", method="POST", json_body={
                    "symbol": SYMBOL, "price": 0, "vol": vol, "leverage": 10,
                    "side": close_side, "type": 5, "openType": 1,
                })
                out_fee = REAL_TAKER_FEE_RATE

        gross_pnl = ((exit_price - entry) if side == "LONG" else (entry - exit_price)) * vol_btc
        net_pnl = gross_pnl - ((entry * in_fee + exit_price * out_fee) * vol_btc)

        time.sleep(1.2)
        try:
            hist = mexc_api("/api/v1/private/position/list/history_positions", params={"symbol": SYMBOL, "page_num": 1, "page_size": 3})
            if hist and hist.get("success") and hist.get("data"):
                for p in hist["data"]:
                    if p.get("symbol") == SYMBOL and abs(float(p.get("openAvgPrice", 0.0)) - entry) <= 50.0:
                        net_pnl = float(p.get("realised", net_pnl))
                        exit_price = float(p.get("closeAvgPrice", exit_price))
                        break
        except Exception:
            pass

        self._record_closed_trade_to_db(pos, exit_price, net_pnl, reason)


if __name__ == "__main__":
    root = tk.Tk()
    app = MexcArgonQuantBotGUI(root)
    root.mainloop()
