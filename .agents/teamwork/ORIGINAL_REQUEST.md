# Original User Request

## Initial Request — 2026-11-13T22:55:52Z

Bateria de Backtest e Otimização Quant do Bot de Trade MEXC (Argon Quant v4.1 / ArgonAdvisor) para calibração de parâmetros da TimeMachine, pesquisa e desenho de arquitetura de risco (AutoHedge & Vibe-Trading), e validação com suíte de testes e relatório analítico de métricas.

Working directory: C:\Users\Caio\mexc-trading-bot
Integrity mode: development

Contexto do Projeto:
- Diretório de código do bot: C:\Users\Caio\mexc-trading-bot
- Banco de dados de inteligência: C:\Users\Caio\mexc-trading-bot\intel_memory.db
- Banco de dados histórico de trades: C:\Users\Caio\binance-trading-bot\trading_memory.db
- Arquivos centrais:
  - mexc_gui_bot.py (processo principal do bot ao vivo)
  - mexc_skills.py (regras operacionais, RiskGate, cooldowns)
  - argon_advisor.py (ArgonAdvisor / Devil's Advocate com News Shield + Microestrutura + TimeMachine)
  - argon_timemachine_audit.py (módulo de replay e auditoria histórica)
  - shadow_ledger.py (registro de operações sombra para medir a economia real de cada veto)

## Requirements

### R1. Backtest e Calibração da TimeMachine / ArgonAdvisor
Executar bateria exaustiva de backtests e calibração de parâmetros com base no histórico de klines de BTC_USDT (selecionando a fonte e janela histórica ideal a partir dos bancos de dados locais e/ou API da MEXC) para otimizar os limiares de corte do ArgonAdvisor, minimizando vetos falso-positivos em trades lucrativos e garantindo proteção contra sequências de perdas.

### R2. Arquitetura de Risco e Cobertura (AutoHedge & Vibe-Trading)
Pesquisar e desenhar melhorias inspiradas em AutoHedge (cobertura dinâmica de risco / hedging) e Vibe-Trading (análise de regime de mercado) integráveis com segurança ao pipeline atual sem interromper o bot em produção, definindo a arquitetura técnica e o escopo de implementação mais seguro para o bot ao vivo.

### R3. Suíte de Testes e Validação Automatizada
Implementar suíte de testes automatizada que valide os novos limiares e a integridade da lógica de tomada de decisão do ArgonAdvisor, assegurando que o bot em produção não sofra regressões ou falhas operacionais.

### R4. Relatório Analítico de Métricas Quantitativas
Gerar relatório analítico comparativo detalhando as métricas de performance (Win Rate, Profit Factor, Max Drawdown e Expectativa Matemática segregadas por operações LONG e SHORT) antes e após a calibração de limiares, demonstrando a melhoria matemática e propondo os limiares aceitáveis com base na análise do baseline histórico.

## Acceptance Criteria

### Calibração e Métricas Quantitativas
- [ ] O relatório analítico apresenta métricas comparativas (Win Rate, Profit Factor, Max Drawdown, Expectativa Matemática por lado LONG e SHORT) entre a configuração baseline anterior e a configuração calibrada.
- [ ] Os novos limiares do ArgonAdvisor demonstram redução mensurável de vetos falsos-positivos em trades lucrativos sem degradar a proteção contra sequências de perdas no período de teste.
- [ ] O relatório estabelece e fundamenta os limiares quantitativos recomendados a partir dos dados do baseline histórico.

### Arquitetura de Risco (AutoHedge & Vibe-Trading)
- [ ] É entregue um documento técnico de especificação arquitetural para AutoHedge e Vibe-Trading que detalha modelos matemáticos, detecção de regimes e plano de integração sem downtime para o bot em produção.
- [ ] Qualquer código ou prototipagem desenvolvido para AutoHedge ou Vibe-Trading é mantido em modo inativo ou isolado (feature flag / staging), garantindo zero impacto operacional no processo principal do bot (`mexc_gui_bot.py`).

### Validação e Testes Automatizados
- [ ] A suíte de testes automatizada executa e passa com sucesso (100% de aprovação), cobrindo a lógica de corte e veto do ArgonAdvisor e o replay da TimeMachine com os novos parâmetros calibrados.
- [ ] A integridade das interfaces existentes dos arquivos centrais (`mexc_gui_bot.py`, `mexc_skills.py`, `argon_advisor.py`, `argon_timemachine_audit.py`, `shadow_ledger.py`) é preservada.
