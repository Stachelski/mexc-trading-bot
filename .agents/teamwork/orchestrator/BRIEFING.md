# BRIEFING — 2026-11-13T22:57:30Z

## Mission
Bateria de backtest e otimização quantitativa do bot MEXC (Argon Quant v4.1 / ArgonAdvisor) para calibração de parâmetros da TimeMachine, especificação e desenho arquitetural de AutoHedge e Vibe-Trading, criação de suíte de testes automatizados e geração de relatório analítico quantitativo comparativo.

## 🔒 My Identity
- Archetype: orchestrator
- Roles: orchestrator, user_liaison, human_reporter, successor
- Working directory: C:\Users\Caio\mexc-trading-bot
- State folder: C:\Users\Caio\mexc-trading-bot\.agents\teamwork\orchestrator
- Original parent: 421daa1e-5caa-453d-959c-0f2b8c1ddfb3
- Original parent conversation ID: 421daa1e-5caa-453d-959c-0f2b8c1ddfb3

## 🔒 My Workflow
- **Pattern**: Project
- **Scope document**: C:\Users\Caio\mexc-trading-bot\PROJECT.md
1. **Decompose**: Survey codebase via 3 parallel explorers to map features, databases, interfaces, backtest harness, and risk mechanisms into PROJECT.md. Decompose into focused milestones (Backtest & Calibration, AutoHedge & Vibe Architecture, Test Suite & Validation, Quantitative Performance Report).
2. **Dispatch & Execute**:
   - **Direct (iteration loop)**: For each milestone, execute Explorer (3) -> Worker (1) -> Reviewer (2) -> Challenger (2) -> Forensic Auditor (1) -> Gate check.
   - Dual track: Implementation & E2E/Testing Track in parallel.
3. **On failure** (in this order):
   - Retry: nudge stuck agent or re-send task
   - Replace: spawn fresh agent with partial progress
   - Skip: proceed without (only if non-critical)
   - Redistribute: split stuck agent's remaining work
   - Redesign: re-partition decomposition
   - Escalate: report to parent (sub-orchestrators only, last resort)
4. **Succession**: At 16 subagent spawns, write handoff.md, spawn successor gen1.
- **Work items**:
  1. Survey & Codebase Mapping [in-progress]
  2. M1: Backtest Engine & TimeMachine Calibration [pending]
  3. M2: AutoHedge & Vibe-Trading Architecture Specification [pending]
  4. M3: Automated Test Suite & Regression Verification [pending]
  5. M4: Quantitative Analytics Report & Metric Synthesis [pending]
- **Current phase**: 0 (Survey)
- **Current focus**: Survey codebase and data sources via 3 parallel Explorers

## 🔒 Key Constraints
- NEVER write, modify, or create source code files directly (DISPATCH-ONLY).
- NEVER run build/test commands directly.
- NEVER investigate at code level directly — dispatch Explorers.
- Any AutoHedge or Vibe-Trading code must be strictly isolated/inactive (feature flag/staging), zero production downtime or risk.
- Maintain existing interfaces of mexc_gui_bot.py, mexc_skills.py, argon_advisor.py, argon_timemachine_audit.py, shadow_ledger.py.
- Binary veto on integrity violations from teamwork_auditor.

## Current Parent
- Conversation ID: 421daa1e-5caa-453d-959c-0f2b8c1ddfb3
- Updated: 2026-11-13T22:56:00Z

## Key Decisions Made
- Initiated Project Orchestration pattern with Step 0: Survey codebase via 3 parallel Explorers.
- Assigned dedicated state folders under .agents/teamwork/ for all subagents.
- Dispatched Explorer 1 (TimeMachine/DBs), Explorer 2 (Live Pipeline/RiskGate/Safety), Explorer 3 (Quant Analytics/AutoHedge/Vibe-Trading).

## Team Roster
| Agent | Type | Work Item | Status | Conv ID |
|-------|------|-----------|--------|---------|
| explorer_survey_1 | teamwork_explorer | Survey TimeMachine, ArgonAdvisor, databases & replay engine | in-progress | 580cebf5-e15f-4a4e-a1d5-2ead1660a3dd |
| explorer_survey_2 | teamwork_explorer | Survey Live Pipeline, RiskGate, Shadow Ledger, and isolation | in-progress | be2e021c-3e4c-4d51-bc2c-ed89800863ed |
| explorer_survey_3 | teamwork_explorer | Survey Quant Analytics, AutoHedge, Vibe-Trading architectures | in-progress | edd0876a-d32a-4539-ac16-948fc810955e |

## Succession Status
- Succession required: no
- Spawn count: 3 / 16
- Pending subagents: 580cebf5-e15f-4a4e-a1d5-2ead1660a3dd, be2e021c-3e4c-4d51-bc2c-ed89800863ed, edd0876a-d32a-4539-ac16-948fc810955e
- Predecessor: none
- Successor spawned: not yet spawned
- Successor generation: none
- Successor state folder: none

## Active Timers
- Heartbeat cron: a979f94d-581a-4733-8d17-ee206ec9c393/task-22
- Safety timer: none
- On succession: kill all timers before spawning successor
- On context truncation: handle timers as step 4 of State Recovery

## Artifact Index
- C:\Users\Caio\mexc-trading-bot\.agents\teamwork\ORIGINAL_REQUEST.md — Immutable user request
- C:\Users\Caio\mexc-trading-bot\.agents\teamwork\orchestrator\DISPATCH.md — Dispatch log
- C:\Users\Caio\mexc-trading-bot\.agents\teamwork\orchestrator\BRIEFING.md — Working memory and status
- C:\Users\Caio\mexc-trading-bot\.agents\teamwork\orchestrator\progress.md — Liveness and phase progress
