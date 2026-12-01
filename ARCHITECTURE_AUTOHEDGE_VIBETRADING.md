# Especificação Arquitetural (R2): AutoHedge & Vibe-Trading para Argon Quant

## 1. Visão Geral e Escopo de Isolamento
Este documento especifica a arquitetura técnica de integração dos conceitos de **AutoHedge** (`The-Swarm-Corporation/AutoHedge` — dimensionamento dinâmico de risco e cobertura parcial) e **Vibe-Trading** (`HKUDS/Vibe-Trading` — classificação adaptativa de regime de mercado e reconciliação contínua de ledger) ao ecossistema **Argon Quant v4.2** (`C:\Users\Caio\mexc-trading-bot`).

### Garantia de Isolamento em Produção
- Todo o código executável desta arquitetura reside de forma estritamente isolada em [staging_risk_vibe.py](file:///C:/Users/Caio/mexc-trading-bot/staging_risk_vibe.py).
- As duas *feature flags* globais iniciam **desativadas por padrão**:
  - `ENABLE_VIBE_REGIME_STAGING = False`
  - `ENABLE_AUTOHEDGE_STAGING = False`
- O loop operacional principal em [mexc_gui_bot.py](file:///C:/Users/Caio/mexc-trading-bot/mexc_gui_bot.py) mantém seu tamanho fixo de `2 contratos (0.0002 BTC)` e alavancagem `5x Isolated` inalterados enquanto as flags permanecerem `False`.

---

## 2. Camada 1: Classificador Quantitativo de Regime (`VibeMarketRegimeDetectorStaging`)

### 2.1 Motivação Empírica (20,7 Dias / 5.950 Barras Min5)
O estudo de ablação nas `5.950` velas de 5 minutos da MEXC (`BTC_USDT`) demonstrou que o setup contrarian do Argon v4.0 sofre degradação severa de *Profit Factor* (`0.72`) quando opera sinais rasos (`1.65 <= |Z| < 1.85`) durante cascatas direcionais fortes contra a `EMA200`.

### 2.2 Formulação Matemática
A classe `VibeMarketRegimeDetectorStaging` calcula três métricas em tempo real sobre o `DataFrame` de 5 minutos:

1. **Kaufman Efficiency Ratio ($ER_{20}$):**
   $$ER_{20} = \frac{|C_t - C_{t-20}|}{\sum_{i=t-19}^{t} |C_i - C_{i-1}|}$$
   - $ER_{20} \to 0$: Ruído / reversão à média pura (ideal para setups contrarian).
   - $ER_{20} \ge 0.55$: Movimento direcional unidirecional / cascata institucional.

2. **Volatilidade Normalizada ($ATR_{14\text{ bps}}$):**
   $$ATR_{14\text{ bps}} = \frac{ATR_{14}}{C_t} \times 10\,000$$

3. **Inclinação Horária da EMA200 ($\Delta EMA_{200, 1\text{h}}$):**
   $$\Delta EMA_{200, 1\text{h}} = EMA_{200, t} - EMA_{200, t-12}$$

### 2.3 Matriz de Decisão de Regime

| Regime | Condição de Disparo | Cutoff Recomendado $\|Z\|$ | Gatilho `Stage1` | Entrada Contrarian |
| :--- | :--- | :---: | :---: | :---: |
| **`MEAN_REVERTING_RANGE`** | $ER_{20} < 0.55$ e $ATR_{14\text{ bps}} < 45\text{ bps}$ | `>= 1.85` | `+350 -> +200` | Permitida |
| **`HIGH_VOL_CHOP`** | $ATR_{14\text{ bps}} \ge 45\text{ bps}$ e $ER_{20} < 0.55$ | `>= 1.90` | `+300 -> +210` | Permitida (Trava rápida) |
| **`DIRECTIONAL_CASCADE`** | $ER_{20} \ge 0.55$ e $\|\Delta EMA_{200, 1\text{h}}\| \ge 40$ | `>= 2.05` | `+300 -> +210` | Bloqueada (salvo capitulação extrema) |

---

## 3. Camada 2: Diretor de Dimensionamento e Cobertura (`AutoHedgePositionSizerStaging`)

### 3.1 Dimensionamento Half-Kelly Ajustado por Volatilidade
No pipeline multi-agente do AutoHedge, o *Risk Director* define o orçamento de risco antes do *Execution Agent* enviar a ordem. Para futuros perpétuos de `BTC_USDT` na MEXC com taxa taker round-trip de `0.16%`:

1. **Risco Unitário Real por Contrato ($0.0001\text{ BTC}$):**
   $$R_{\text{unit}} = (SL_{\text{pts}} \times 0.0001) + (2 \times P_{\text{entry}} \times 0.0001 \times f_{\text{taker}})$$
   Para $P_{\text{entry}} = \$68\,000$, $SL_{\text{pts}} = 420$ e $f_{\text{taker}} = 0.0008$:
   $$R_{\text{unit}} \approx \$0.0420 + \$0.0109 = \$0.0529\text{ USDT/contrato}$$

2. **Fração de Kelly Líquida ($f^*$):**
   $$b = \frac{\overline{W}_{\text{net}}}{\overline{L}_{\text{net}}}, \quad f^* = p - \frac{1 - p}{b}, \quad f_{\text{Half-Kelly}} = \frac{f^*}{2}$$
   Com as métricas calibradas v4.2 ($p = 0.7619$, $\overline{W}_{\text{net}} = \$0.0445$, $\overline{L}_{\text{net}} = \$0.1160$, $b = 0.3836$):
   $$f^* = 0.7619 - \frac{0.2381}{0.3836} = +0.1412 \implies f_{\text{Half-Kelly}} = 7.06\%$$
   *(Nota: No baseline v4.0 sem filtro, $p = 0.6216$ e $b = 0.28$, resultando em $f^* = -0.227 < 0$, o que faz o `AutoHedgePositionSizerStaging` bloquear automaticamente a operação).*

3. **Escalonador de Volatilidade Inversa ($S_{\text{vol}}$):**
   $$S_{\text{vol}} = \text{clip}\left(\frac{ATR_{\text{alvo}}}{ATR_{\text{atual}}}, 0.50, 1.50\right)$$

### 3.2 Protocolo de Micro-Hedge (Modo Hedge MEXC)
Quando a conta opera com $\ge 2$ contratos em regime de alta volatilidade ($ATR_{14\text{ bps}} > 35\text{ bps}$):
- Em vez de absorver passivamente um Stop Loss cheio de `-420 pts`, o plano de cobertura define `hedge_trigger_pts = 260.0` e `hedge_contracts = recommended_contracts // 2`.
- Caso o preço caminhe `-260 pts` contra a posição com `book_imbalance` desfavorável, metade da exposição líquida de delta é congelada até a dissipação do fluxo agressor.

---

## 4. Camada 3: Reconciliação Determinística de Velas (`ShadowLedger.reconcile_open_with_klines`)
Inspirado no controle de portfólio do *Vibe-Trading*, o [shadow_ledger.py](file:///C:/Users/Caio/mexc-trading-bot/shadow_ledger.py) agora inclui `reconcile_open_with_klines(symbol, df_5m)`:
- Sempre que o bot ou auditoria é executado após um período offline, todas as barras de 5m desde `opened_ts` são varridas cronologicamente (`high`, `low`, `close`).
- Isso garante que travas intermediárias (`STAGE1 +350 -> +200`, `STAGE2 +430 -> +320`) ou `TAKE_PROFIT (+500)` atingidos intrabar nunca sejam perdidos ou confundidos com um movimento posterior.

---

## 5. Plano de Rollout Seguro (3 Fases)
1. **Fase 1 (Concluída — Staging Isolado):** `staging_risk_vibe.py` validado por testes automatizados em `test_intel_pipeline.py` com flags `False` por padrão.
2. **Fase 2 (Observação Sombra — 50 trades):** Ativar `ENABLE_VIBE_REGIME_STAGING = True` apenas para logar a classificação `VibeRegimeClassification` no `signal_audit_log` sem alterar o tamanho de mão.
3. **Fase 3 (Produção Gradual):** Ativar `ENABLE_AUTOHEDGE_STAGING = True` quando a banca atingir $\ge \$30\text{ USDT}$, permitindo variação dinâmica entre `1` e `4` contratos conforme o *Half-Kelly* e a volatilidade corrente.
