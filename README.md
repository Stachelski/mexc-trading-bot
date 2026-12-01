# Argon Quant — Quantitative Futures Trading Bot (MEXC)

Autonomous BTC/USDT perpetual futures trading engine built in Python with quantitative risk controls, dual-regime execution, and historical backtesting.

## Key Architecture
- **Dual-Engine Strategy (`Argon Quant v5.0`):** Combines trend pullback entries (`EMA21` / `EMA200`) with calibrated mean-reversion entries (`Z-score`, `RSI`, Bollinger Bands, `ADX14` via `fincept_indicators.py`).
- **Risk Guard & Profit Lock:** Native Exchange `SL/TP`, Maker Post-Only limit orders (`0.00%` fee), multi-stage profit locking, and `AutoHedgeRiskGuardPlugin` (`VaR 95%`, `CVaR`).
- **Regime & Audit Layer:** `VibeRegimePlugin` (Kaufman Efficiency Ratio + hysteresis) and `TimeMachine` replay auditing on `5,950+` 5-minute historical bars.

## Tech Stack
`Python` • `SQLite` • `MEXC Futures REST API` • `Quantitative Indicators`
