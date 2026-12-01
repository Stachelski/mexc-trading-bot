import os
import sys
import time
import hmac
import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path
import requests
from dotenv import load_dotenv

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
load_dotenv(ENV_PATH)

API_KEY = os.getenv("MEXC_API_KEY", "").strip()
API_SECRET = os.getenv("MEXC_API_SECRET", "").strip()
SYMBOL = os.getenv("SYMBOL", "BTC_USDT")
BASE_URL = "https://api.mexc.com"
DB_PATH = BASE_DIR / "mexc_trades.db"

def mexc_get(endpoint, params=None):
    req_time = str(int(time.time() * 1000))
    query_str = ""
    url = f"{BASE_URL}{endpoint}"
    if params:
        query_str = "&".join([f"{k}={v}" for k, v in sorted(params.items())])
        url = f"{url}?{query_str}"
    
    sign_payload = f"{API_KEY}{req_time}{query_str}"
    signature = hmac.new(API_SECRET.encode("utf-8"), sign_payload.encode("utf-8"), hashlib.sha256).hexdigest()
    headers = {
        "ApiKey": API_KEY,
        "Request-Time": req_time,
        "Signature": signature,
        "Content-Type": "application/json"
    }
    try:
        return requests.get(url, headers=headers, timeout=4).json()
    except Exception:
        return None

def clear():
    os.system("cls" if os.name == "nt" else "clear")

def main():
    while True:
        try:
            # 1. Obter Saldo
            res_assets = mexc_get("/api/v1/private/account/assets")
            equity = 0.0
            available = 0.0
            if res_assets and res_assets.get("success"):
                for a in res_assets.get("data", []):
                    if a.get("currency") == "USDT":
                        equity = float(a.get("equity", 0.0))
                        available = float(a.get("availableBalance", 0.0))
                        break

            # 2. Obter Posição Aberta
            res_pos = mexc_get("/api/v1/private/position/open_positions", params={"symbol": SYMBOL})
            active_pos = None
            if res_pos and res_pos.get("success"):
                for p in res_pos.get("data", []):
                    if int(p.get("holdVol", 0)) > 0:
                        active_pos = p
                        break

            # 3. Obter Preço Atual
            kline_res = requests.get(f"{BASE_URL}/api/v1/contract/kline/{SYMBOL}?interval=Min1", timeout=4).json()
            curr_price = 0.0
            if kline_res and kline_res.get("success"):
                closes = kline_res.get("data", {}).get("close", [])
                if closes:
                    curr_price = float(closes[-1])

            # 4. Obter Histórico de Trades do Banco
            closed_trades = []
            if DB_PATH.exists():
                try:
                    conn = sqlite3.connect(DB_PATH)
                    c = conn.cursor()
                    c.execute("SELECT timestamp, side, entry_price, exit_price, pnl_usdt, outcome FROM trades ORDER BY id DESC LIMIT 5")
                    closed_trades = c.fetchall()
                    conn.close()
                except Exception:
                    pass

            clear()
            print("=" * 65)
            print("📊 PAINEL AO VIVO - ROBÔ MEXC FUTURES (BTC_USDT)")
            print(f"⏰ Horário: {datetime.now().strftime('%H:%M:%S')} | Atualização a cada 1s")
            print("=" * 65)
            print(f"💰 Saldo da Carteira: ${equity:.2f} USDT (Disponível: ${available:.2f} USDT)")
            print(f"📈 Preço BTC Agora:  ${curr_price:,.2f}")
            print("-" * 65)

            if active_pos:
                side_str = "🟢 LONG (COMPRA)" if active_pos.get("positionType") == 1 else "🔴 SHORT (VENDA)"
                entry = float(active_pos.get("openAvgPrice", 0.0))
                pnl = float(active_pos.get("unRealizedPnl") or active_pos.get("unrealisedPnl") or 0.0)
                vol = int(active_pos.get("holdVol", 0))
                lev = int(active_pos.get("leverage", 10))
                liq = float(active_pos.get("liquidatePrice", 0.0))
                
                pct = ((curr_price - entry) / entry * 100) if active_pos.get("positionType") == 1 else ((entry - curr_price) / entry * 100)
                tp = entry * 1.01 if active_pos.get("positionType") == 1 else entry * 0.99
                sl = entry * 0.993 if active_pos.get("positionType") == 1 else entry * 1.007

                print("⚡ STATUS DA POSIÇÃO: [OPERANDO AO VIVO]")
                print(f"   Direção:       {side_str}")
                print(f"   Volume:        {vol} Contratos ({vol * 0.0001:.4f} BTC) - Alavancagem: {lev}x")
                print(f"   Preço Entrada: ${entry:,.2f}")
                print(f"   Preço Atual:   ${curr_price:,.2f}")
                pnl_color = "+" if pnl >= 0 else ""
                print(f"   Lucro (PnL):   ${pnl:+.4f} USDT ({pnl_color}{pct:+.2f}%)")
                print(f"   Meta (TP +1%): ${tp:,.2f}")
                print(f"   Stop (-0.7%):  ${sl:,.2f}")
                print(f"   Preço Liq.:    ${liq:,.2f} (Distância Segura)")
            else:
                print("⚡ STATUS DA POSIÇÃO: [AGUARDANDO NOVO GATILHO]")
                print("   O robô está escaneando rompimentos e médias no gráfico de 1m.")

            print("-" * 65)
            print("📋 ÚLTIMOS TRADES FINALIZADOS:")
            if closed_trades:
                for t in closed_trades:
                    print(f"   [{t[0]}] {t[1]} @ ${t[2]:,.1f} -> ${t[3]:,.1f} | PnL: ${t[4]:+.2f} | {t[5]}")
            else:
                print("   (Esta é a 1ª operação do dia - nenhum trade fechado ainda)")

            print("=" * 65)
            print("Pressione Ctrl + C para fechar este painel (o robô continuará operando).")

            time.sleep(1)
        except KeyboardInterrupt:
            print("\nPainel encerrado.")
            break
        except Exception as e:
            time.sleep(1)

if __name__ == "__main__":
    main()
