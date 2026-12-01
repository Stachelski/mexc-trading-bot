import os
import time
import hmac
import hashlib
import json
import requests
from dotenv import load_dotenv

load_dotenv("C:/Users/Caio/mexc-trading-bot/.env")

API_KEY = os.getenv("MEXC_API_KEY", "").strip()
API_SECRET = os.getenv("MEXC_API_SECRET", "").strip()

print(f"API Key: {API_KEY[:6]}... (Length: {len(API_KEY)})")
print(f"Secret: {API_SECRET[:6]}... (Length: {len(API_SECRET)})")

# Test 1: Futures Contract API Assets
# MEXC Contract v1 signature: ApiKey + Request-Time + queryString (or body)
contract_url = "https://contract.mexc.com/api/v1/private/account/assets"
req_time = str(int(time.time() * 1000))
sign_payload = f"{API_KEY}{req_time}"
sig = hmac.new(API_SECRET.encode("utf-8"), sign_payload.encode("utf-8"), hashlib.sha256).hexdigest()

headers = {
    "ApiKey": API_KEY,
    "Request-Time": req_time,
    "Signature": sig,
    "Content-Type": "application/json"
}

try:
    r = requests.get(contract_url, headers=headers, timeout=5)
    print("\n--- Futures Contract Assets ---")
    print("Status:", r.status_code)
    print("Response:", r.text)
except Exception as e:
    print("Error:", e)

# Test 2: Spot Account API
# MEXC Spot v3 signature: queryString signed with sha256 HMAC
spot_url = "https://api.mexc.com/api/v3/account"
ts = int(time.time() * 1000)
query = f"timestamp={ts}"
spot_sig = hmac.new(API_SECRET.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()
spot_headers = {
    "X-MEXC-APIKEY": API_KEY
}
try:
    r2 = requests.get(f"{spot_url}?{query}&signature={spot_sig}", headers=spot_headers, timeout=5)
    print("\n--- Spot Account Balances ---")
    print("Status:", r2.status_code)
    if r2.status_code == 200:
        data = r2.json()
        balances = [b for b in data.get("balances", []) if float(b.get("free", 0)) > 0 or float(b.get("locked", 0)) > 0]
        print("Non-zero balances:", balances)
    else:
        print("Response:", r2.text)
except Exception as e:
    print("Error:", e)
