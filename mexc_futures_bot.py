import os
import sys
import time
import math
import sqlite3
import hmac
import hashlib
import json
from datetime import datetime
from pathlib import Path
import requests
from dotenv import load_dotenv

# Forçar saída UTF-8 no Windows e unbuffered
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
load_dotenv(ENV_PATH)

API_KEY = os.getenv("MEXC_API_KEY", "").strip()
API_SECRET = os.getenv("MEXC_API_SECRET", "").strip()
SYMBOL = os.getenv("SYMBOL", "BTC_USDT")
CONTRACT_VOL = int(os.getenv("CONTRACT_VOL", "2"))  # 2 contratos = 0.0002 BTC (~$15.20 valor nocional)
TP_PERCENT = float(os.getenv("TP_PERCENT", "0.010"))  # +1.0% Alvo
SL_PERCENT = float(os.getenv("SL_PERCENT", "0.007"))  # -0.7% Stop

BASE_URL = "https://api.mexc.com"
DB_PATH = BASE_DIR / "mexc_trades.db"

def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT,
            symbol TEXT,
            side TEXT,
            entry_price REAL,
            exit_price REAL,
            vol INTEGER,
            pnl_usdt REAL,
            pnl_pct REAL,
            outcome TEXT,
            reason TEXT
        )
    """)
    conn.commit()
    conn.close()

init_db()

def log_trade(side, entry_p, exit_p, vol, pnl_usdt, pnl_pct, outcome, reason):
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("""
            INSERT INTO trades (timestamp, symbol, side, entry_price, exit_price, vol, pnl_usdt, pnl_pct, outcome, reason)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), SYMBOL, side, entry_p, exit_p, vol, pnl_usdt, pnl_pct, outcome, reason))
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"⚠️ Erro ao registrar SQLite: {e}")

session = requests.Session()

def mexc_api(endpoint, method="GET", params=None, json_body=None, retries=3):
    if not API_KEY or not API_SECRET:
        return None

    for attempt in range(retries):
        req_time = str(int(time.time() * 1000))
        url = f"{BASE_URL}{endpoint}"

        query_str = ""
        if params:
            query_str = "&".join([f"{k}={v}" for k, v in sorted(params.items())])
            url = f"{url}?{query_str}"

        body_str = json.dumps(json_body, separators=(',', ':')) if json_body else ""
        sign_payload = f"{API_KEY}{req_time}{query_str if method == 'GET' else body_str}"
        signature = hmac.new(API_SECRET.encode("utf-8"), sign_payload.encode("utf-8"), hashlib.sha256).hexdigest()

        headers = {
            "ApiKey": API_KEY,
            "Request-Time": req_time,
            "Signature": signature,
            "Content-Type": "application/json"
        }

        try:
            if method == "GET":
                resp = session.get(url, headers=headers, timeout=5)
            else:
                resp = session.post(url, headers=headers, data=body_str, timeout=5)
            return resp.json()
        except Exception as e:
            if attempt == retries - 1:
                print(f"❌ [ERRO API]: {e}")
            time.sleep(0.5)
    return None

def get_usdt_balance():
    res = mexc_api("/api/v1/private/account/assets")
    if res and res.get("success"):
        for asset in res.get("data", []):
            if asset.get("currency") == "USDT":
                equity = float(asset.get("equity", 0.0))
                available = float(asset.get("availableBalance", 0.0))
                return equity, available
    return 0.0, 0.0

def get_klines():
    try:
        url = f"{BASE_URL}/api/v1/contract/kline/{SYMBOL}?interval=Min1"
        res = session.get(url, timeout=5).json()
        if res.get("success"):
            data = res.get("data", {})
            closes = [float(x) for x in data.get("close", [])[-35:]]
            highs = [float(x) for x in data.get("high", [])[-35:]]
            lows = [float(x) for x in data.get("low", [])[-35:]]
            return closes, highs, lows
        return [], [], []
    except Exception as e:
        print(f"❌ Erro ao buscar klines: {e}")
        return [], [], []

def calculate_ema(prices, period):
    if len(prices) < period:
        return prices[-1]
    multiplier = 2 / (period + 1)
    ema = sum(prices[:period]) / period
    for p in prices[period:]:
        ema = (p - ema) * multiplier + ema
    return ema

def calculate_rsi(prices, period=14):
    if len(prices) < period + 1:
        return 50.0
    deltas = [prices[i+1] - prices[i] for i in range(len(prices)-1)]
    gains = [d if d > 0 else 0 for d in deltas[-period:]]
    losses = [-d if d < 0 else 0 for d in deltas[-period:]]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))

def get_open_position():
    res = mexc_api("/api/v1/private/position/open_positions", params={"symbol": SYMBOL})
    if res and res.get("success"):
        positions = res.get("data", [])
        for p in positions:
            hold_vol = int(p.get("holdVol", 0))
            if hold_vol > 0:
                pos_type = "LONG" if p.get("positionType") == 1 else "SHORT"
                return ({
                    "type": pos_type,
                    "hold_vol": hold_vol,
                    "entry_price": float(p.get("openAvgPrice", 0.0)),
                    "unrealized_pnl": float(p.get("unRealizedPnl") or p.get("unrealisedPnl") or 0.0),
                    "leverage": int(p.get("leverage", 10))
                }, True)
        return (None, True)
    return (None, False)

def main():
    print("=" * 65)
    print("🚀 ROBÔ ADAPTATIVO MEXC FUTURES (USDT CONTRACTS)")
    print("   Modo Bidirecional: 🟢 LONG (Alta) + 🔴 SHORT (Baixa)")
    print(f"   Par: {SYMBOL} | Lote: {CONTRACT_VOL} Contratos (0.0001 BTC/un)")
    print(f"   Alvo (TP): +{TP_PERCENT*100:.1f}% | Stop Loss (SL): -{SL_PERCENT*100:.1f}%")
    print("=" * 65)

    if not API_KEY or not API_SECRET:
        print("\n❌ ERRO: Chaves da MEXC não encontradas no arquivo .env!")
        print("Adicione em C:\\Users\\Caio\\mexc-trading-bot\\.env:")
        print("MEXC_API_KEY=sua_chave")
        print("MEXC_API_SECRET=seu_secret\n")
        return

    equity, avail = get_usdt_balance()
    print(f"💰 Saldo MEXC: ${equity:.2f} USDT (Livre: ${avail:.2f} USDT)\n")

    consecutive_stops = 0
    cooldown_until = 0

    while True:
        try:
            now = time.time()
            if now < cooldown_until:
                rem = int(cooldown_until - now)
                print(f"🛡️ Circuito anti-sequência: Pausa de segurança por mais {rem}s...", end="\r")
                time.sleep(3)
                continue

            pos, ok = get_open_position()
            if not ok:
                time.sleep(1)
                continue
            t_str = datetime.now().strftime("%H:%M:%S")

            closes, highs, lows = get_klines()
            if not closes or len(closes) < 21:
                time.sleep(2)
                continue

            current_price = closes[-1]

            # SE JÁ EXISTE UMA POSIÇÃO ABERTA
            if pos:
                side = pos["type"]
                entry_p = pos["entry_price"]
                pnl = pos["unrealized_pnl"]
                vol = pos["hold_vol"]

                pct = ((current_price - entry_p) / entry_p * 100) if side == "LONG" else ((entry_p - current_price) / entry_p * 100)
                tag = "🟢 LONG" if side == "LONG" else "🔴 SHORT"

                print(f"[{t_str}] {tag} ATIVO | Entrada: ${entry_p:,.1f} | Atual: ${current_price:,.1f} | PnL: ${pnl:+.2f} ({pct:+.2f}%)", end="\r", flush=True)

                is_tp = pct >= (TP_PERCENT * 100)
                is_sl = pct <= -(SL_PERCENT * 100)

                if is_tp or is_sl:
                    reason = "Meta Atingida (Take Profit)" if is_tp else "Stop Loss Proteção"
                    outcome = "WIN" if pnl > 0 else "LOSS"
                    print(f"\n📢 [SAÍDA DETECTADA]: {reason} a ${current_price:,.1f} | PnL: ${pnl:+.2f} USDT!")

                    # Fechamento a mercado na MEXC (side=4 fecha Long, side=2 fecha Short)
                    close_side = 4 if side == "LONG" else 2
                    res = mexc_api("/api/v1/private/order/create", method="POST", json_body={
                        "symbol": SYMBOL,
                        "price": 0,
                        "vol": vol,
                        "leverage": 10,
                        "side": close_side,
                        "type": 5,      # Mercado
                        "openType": 1   # Margem Isolada
                    })

                    if res and res.get("success"):
                        print(f"✅ Posição fechada com sucesso! Resultado: ${pnl:+.2f} USDT")
                        log_trade(side, entry_p, current_price, vol, pnl, pct, outcome, reason)

                        if outcome == "LOSS":
                            consecutive_stops += 1
                            if consecutive_stops >= 2:
                                print("⚠️ 2 stops seguidos detectados. Pausando robô por 5 minutos.")
                                cooldown_until = time.time() + 300
                                consecutive_stops = 0
                        else:
                            consecutive_stops = 0
                    else:
                        print(f"⚠️ Erro ao fechar ordem: {res}")

            # SE ESTIVER FORA DO MERCADO (AGUARDANDO SINAL)
            else:
                ema9 = calculate_ema(closes, 9)
                ema21 = calculate_ema(closes, 21)
                ema9_prev = calculate_ema(closes[:-1], 9)
                ema21_prev = calculate_ema(closes[:-1], 21)
                rsi = calculate_rsi(closes, 14)
                recent_high = max(highs[-6:-1])
                recent_low = min(lows[-6:-1])

                diff = ema9 - ema21
                sign = "+" if diff >= 0 else ""
                print(f"[{t_str}] BTC: ${current_price:,.1f} | EMA9: ${ema9:,.1f} | EMA21: ${ema21:,.1f} ({sign}${diff:.1f}) | RSI: {rsi:.1f} | Topo 5m: ${recent_high:,.1f} | Fundo 5m: ${recent_low:,.1f}", end="\r", flush=True)

                # SINAL DE COMPRA (LONG)
                cross_up = (ema9_prev <= ema21_prev) and (ema9 > ema21) and (42 <= rsi <= 68)
                breakout_up = (current_price > recent_high) and (diff > 0) and (rsi > 52)

                # SINAL DE VENDA (SHORT)
                cross_down = (ema9_prev >= ema21_prev) and (ema9 < ema21) and (32 <= rsi <= 58)
                breakdown_down = (current_price < recent_low) and (diff < 0) and (rsi < 48)

                if cross_up or breakout_up:
                    motivo = "Cruzamento de Alta (EMA9 > EMA21)" if cross_up else "Rompimento Topo 5m"
                    print(f"\n🚀 [SINAL DE COMPRA - LONG]: {motivo}! Preço: ${current_price:,.1f} | RSI: {rsi:.1f}")

                    res = mexc_api("/api/v1/private/order/create", method="POST", json_body={
                        "symbol": SYMBOL,
                        "price": 0,
                        "vol": CONTRACT_VOL,
                        "leverage": 10,
                        "side": 1,      # 1 = Open Long
                        "type": 5,      # 5 = Market
                        "openType": 1   # 1 = Isolated Margin
                    })

                    if res and res.get("success"):
                        print(f"✅ LONG EXECUTADO: {CONTRACT_VOL} Contratos @ ~${current_price:,.1f}")
                    else:
                        print(f"❌ Erro ao abrir LONG: {res}")

                elif cross_down or breakdown_down:
                    motivo = "Cruzamento de Baixa (EMA9 < EMA21)" if cross_down else "Rompimento Fundo 5m"
                    print(f"\n🔻 [SINAL DE VENDA - SHORT]: {motivo}! Preço: ${current_price:,.1f} | RSI: {rsi:.1f}")

                    res = mexc_api("/api/v1/private/order/create", method="POST", json_body={
                        "symbol": SYMBOL,
                        "price": 0,
                        "vol": CONTRACT_VOL,
                        "leverage": 10,
                        "side": 3,      # 3 = Open Short
                        "type": 5,      # 5 = Market
                        "openType": 1   # 1 = Isolated Margin
                    })

                    if res and res.get("success"):
                        print(f"✅ SHORT EXECUTADO: {CONTRACT_VOL} Contratos @ ~${current_price:,.1f}")
                    else:
                        print(f"❌ Erro ao abrir SHORT: {res}")

            time.sleep(2)

        except KeyboardInterrupt:
            print("\nRobô MEXC encerrado pelo usuário.")
            break
        except Exception as e:
            print(f"\n❌ Erro no ciclo: {e}")
            time.sleep(3)

if __name__ == "__main__":
    main()
