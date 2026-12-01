"""Coletor desacoplado de inteligência de mercado (MEXC + Notícias + Sentimento).

Este módulo opera apenas em modo leitura para alimentar filtros de contexto,
o módulo "Bear / Advogado do Diabo" e futuras skills sem interferir no
processo principal do robô de execução.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import requests

BASE_CONTRACT_URL = "https://contract.mexc.com"
BASE_SPOT_URL = "https://api.mexc.com"
FEAR_GREED_URL = "https://api.alternative.me/fng/?limit=2"

RSS_FEEDS: tuple[tuple[str, str], ...] = (
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("CoinTelegraph", "https://cointelegraph.com/rss"),
)

# Palavras-chave para classificar risco de manchete e acionar escudo anti-evento
# HARD_SHOCK / HARD_MACRO disparam VETO automático do News Shield; SOFT_MACRO vira alerta no snapshot.
MACRO_CRITICAL_KEYWORDS: tuple[str, ...] = (
    "fomc", "powell", "cpi", "ppi", "interest rate",
    "rate cut", "rate hike", "payroll", "nfp", "gdp",
    "emergency", "fed decision", "fed holds", "fed cuts", "fed hikes",
)

SHOCK_RISK_KEYWORDS: tuple[str, ...] = (
    "hacked", "exploit", "drained", "insolvency", "bankrupt", "bankruptcy",
    "flash crash", "trading halt", "suspended", "outage", "depeg",
    "liquidation wave", "crypto crash",
)

SOFT_NEWS_KEYWORDS: tuple[str, ...] = (
    "fed", "sec", "cftc", "tariff", "inflation", "hack", "hackers",
    "lawsuit", "etf", "liquidation",
)

MEXC_RELEVANT_KEYWORDS: tuple[str, ...] = (
    "btc", "bitcoin", "usdt", "futures", "perpetual", "tick size",
    "maintenance", "upgrade", "suspend", "delist",
)

DEFAULT_DATA_DIR = Path(__file__).resolve().parent
DEFAULT_STATE_PATH = DEFAULT_DATA_DIR / "intel_state.json"
DEFAULT_DB_PATH = DEFAULT_DATA_DIR / "intel_memory.db"


@dataclass
class NewsItem:
    source: str
    title: str
    url: str
    published_ts: float
    age_minutes: float
    category: str  # "MACRO", "SHOCK", "MEXC", "INFO"
    matched_keywords: list[str] = field(default_factory=list)


@dataclass
class MarketMicrostructure:
    symbol: str
    last_price: float
    index_price: float
    fair_price: float
    funding_rate: float
    hold_vol: float
    oi_change_15m_pct: float | None
    volume_24h: float
    amount_24h: float
    rise_fall_rate_24h: float
    basis_bps: float
    spread_usd: float
    spread_bps: float
    book_imbalance: float  # [-1.0, +1.0] positivo = mais liquidez no bid


@dataclass
class IntelSnapshot:
    collected_at_ts: float
    collected_at_iso: str
    microstructure: MarketMicrostructure | None
    fear_greed_value: int | None
    fear_greed_label: str | None
    fear_greed_delta: int | None
    news_shield_active: bool
    news_shield_reasons: list[str]
    news_items: list[NewsItem]
    mexc_announcements: list[NewsItem]
    errors: list[str] = field(default_factory=list)


def init_intel_db(db_path: Path = DEFAULT_DB_PATH) -> None:
    """Inicializa as tabelas locais de histórico de mercado e auditoria de sinais."""
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS market_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                last_price REAL,
                funding_rate REAL,
                hold_vol REAL,
                basis_bps REAL,
                book_imbalance REAL,
                fear_greed INTEGER,
                news_shield INTEGER NOT NULL DEFAULT 0,
                raw_json TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS signal_audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                price REAL NOT NULL,
                approved INTEGER NOT NULL,
                confidence_score REAL NOT NULL,
                regime TEXT NOT NULL,
                bear_objections TEXT,
                supporting_factors TEXT,
                snapshot_json TEXT
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def _create_http_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": "MexcIntelRadar/1.0"})
    return s


def _parse_rss_timestamp(raw_date: str | None, fallback_ts: float) -> float:
    if not raw_date:
        return fallback_ts
    try:
        dt = parsedate_to_datetime(raw_date.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return fallback_ts


def _match_keywords(text_lower: str, keywords: tuple[str, ...]) -> list[str]:
    hits: list[str] = []
    for kw in keywords:
        pattern = r"\b" + re.escape(kw.strip()) + r"\b"
        if re.search(pattern, text_lower):
            hits.append(kw.strip())
    return hits


def _classify_headline(title: str, keywords_override: str | None = None) -> tuple[str, list[str]]:
    low = title.lower()
    shock_hits = _match_keywords(low, SHOCK_RISK_KEYWORDS)
    if shock_hits:
        return "SHOCK", shock_hits

    macro_hits = _match_keywords(low, MACRO_CRITICAL_KEYWORDS)
    if macro_hits:
        return "MACRO", macro_hits

    soft_hits = _match_keywords(low, SOFT_NEWS_KEYWORDS)
    if soft_hits:
        return "SOFT", soft_hits

    if keywords_override == "MEXC":
        mexc_hits = _match_keywords(low, MEXC_RELEVANT_KEYWORDS)
        return ("MEXC" if mexc_hits else "INFO"), mexc_hits

    return "INFO", []


def fetch_mexc_microstructure(
    session: requests.Session,
    symbol: str = "BTC_USDT",
    db_path: Path = DEFAULT_DB_PATH,
    errors: list[str] | None = None,
) -> MarketMicrostructure | None:
    """Busca Ticker, Funding Rate, Open Interest (holdVol) e Depth Top-5 na MEXC."""
    try:
        ticker_res = session.get(
            f"{BASE_CONTRACT_URL}/api/v1/contract/ticker",
            params={"symbol": symbol},
            timeout=6,
        ).json()
        if not ticker_res.get("success"):
            if errors is not None:
                errors.append(f"MEXC ticker falhou: {ticker_res}")
            return None
        d = ticker_res["data"]
    except Exception as exc:
        if errors is not None:
            errors.append(f"Erro HTTP MEXC ticker: {exc}")
        return None

    last_price = float(d.get("lastPrice", 0.0))
    index_price = float(d.get("indexPrice", last_price) or last_price)
    fair_price = float(d.get("fairPrice", last_price) or last_price)
    funding_rate = float(d.get("fundingRate", 0.0))
    hold_vol = float(d.get("holdVol", 0.0))
    volume_24h = float(d.get("volume24", 0.0))
    amount_24h = float(d.get("amount24", 0.0))
    rise_fall_rate_24h = float(d.get("riseFallRate", 0.0))

    basis_bps = ((fair_price - index_price) / index_price * 10000.0) if index_price > 0 else 0.0

    spread_usd = 0.0
    spread_bps = 0.0
    book_imbalance = 0.0
    try:
        depth_res = session.get(
            f"{BASE_CONTRACT_URL}/api/v1/contract/depth/{symbol}",
            params={"limit": 5},
            timeout=5,
        ).json()
        if depth_res.get("success") and depth_res.get("data"):
            asks = depth_res["data"].get("asks", [])
            bids = depth_res["data"].get("bids", [])
            if asks and bids:
                best_ask = float(asks[0][0])
                best_bid = float(bids[0][0])
                spread_usd = max(0.0, best_ask - best_bid)
                mid = (best_ask + best_bid) / 2.0
                spread_bps = (spread_usd / mid * 10000.0) if mid > 0 else 0.0

                bid_vol = sum(float(lvl[1]) for lvl in bids[:5])
                ask_vol = sum(float(lvl[1]) for lvl in asks[:5])
                total_vol = bid_vol + ask_vol
                if total_vol > 0:
                    book_imbalance = (bid_vol - ask_vol) / total_vol
    except Exception as exc:
        if errors is not None:
            errors.append(f"Aviso depth MEXC: {exc}")

    oi_change_15m_pct = _compute_oi_change_pct(db_path, symbol, hold_vol, window_seconds=900)

    return MarketMicrostructure(
        symbol=symbol,
        last_price=last_price,
        index_price=index_price,
        fair_price=fair_price,
        funding_rate=funding_rate,
        hold_vol=hold_vol,
        oi_change_15m_pct=oi_change_15m_pct,
        volume_24h=volume_24h,
        amount_24h=amount_24h,
        rise_fall_rate_24h=rise_fall_rate_24h,
        basis_bps=round(basis_bps, 2),
        spread_usd=round(spread_usd, 2),
        spread_bps=round(spread_bps, 3),
        book_imbalance=round(book_imbalance, 4),
    )


def _compute_oi_change_pct(
    db_path: Path, symbol: str, current_oi: float, window_seconds: int = 900
) -> float | None:
    if current_oi <= 0 or not db_path.exists():
        return None
    target_ts = time.time() - window_seconds
    try:
        conn = sqlite3.connect(db_path)
        try:
            row = conn.execute(
                """
                SELECT hold_vol FROM market_snapshots
                WHERE symbol = ? AND ts <= ? AND hold_vol > 0
                ORDER BY ts DESC LIMIT 1
                """,
                (symbol, target_ts),
            ).fetchone()
            if not row or not row[0]:
                return None
            prev_oi = float(row[0])
            return round(((current_oi - prev_oi) / prev_oi) * 100.0, 3)
        finally:
            conn.close()
    except Exception:
        return None


def fetch_fear_and_greed(
    session: requests.Session, errors: list[str] | None = None
) -> tuple[int | None, str | None, int | None]:
    """Consulta o Crypto Fear & Greed Index (atual e variação vs dia anterior)."""
    try:
        res = session.get(FEAR_GREED_URL, timeout=6).json()
        entries = res.get("data", [])
        if not entries:
            return None, None, None
        today_val = int(entries[0]["value"])
        label = str(entries[0].get("value_classification", ""))
        delta = today_val - int(entries[1]["value"]) if len(entries) > 1 else None
        return today_val, label, delta
    except Exception as exc:
        if errors is not None:
            errors.append(f"Erro Fear & Greed: {exc}")
        return None, None, None


def fetch_mexc_announcements(
    session: requests.Session,
    limit: int = 5,
    now_ts: float | None = None,
    errors: list[str] | None = None,
) -> list[NewsItem]:
    """Lê os comunicados públicos oficiais da MEXC (/api/v3/announcements)."""
    now = now_ts or time.time()
    items: list[NewsItem] = []
    # A API pública da MEXC rejeita alguns valores de limit (ex.: 6 -> code 600); 5 ou 10 funcionam.
    safe_limit = 5 if limit <= 5 else 10
    try:
        res = session.get(
            f"{BASE_SPOT_URL}/api/v3/announcements",
            params={"language": "en-US", "page": 1, "limit": safe_limit},
            timeout=6,
        ).json()
        blocks = res.get("data", [])
        if not isinstance(blocks, list):
            if errors is not None:
                errors.append(f"MEXC Announcements formato inesperado: {res}")
            return []
        for block in blocks:
            for art in block.get("details", []):
                title = str(art.get("title", "")).strip()
                url = str(art.get("url", "")).strip()
                post_ms = float(art.get("postTime", now * 1000))
                pub_ts = post_ms / 1000.0
                age_min = max(0.0, (now - pub_ts) / 60.0)
                category, hits = _classify_headline(title, keywords_override="MEXC")
                items.append(
                    NewsItem(
                        source="MEXC Announcements",
                        title=title,
                        url=url,
                        published_ts=pub_ts,
                        age_minutes=round(age_min, 1),
                        category=category,
                        matched_keywords=hits,
                    )
                )
    except Exception as exc:
        if errors is not None:
            errors.append(f"Erro MEXC Announcements: {exc}")
    return items[:limit]


def fetch_crypto_rss_news(
    session: requests.Session,
    max_per_feed: int = 8,
    now_ts: float | None = None,
    errors: list[str] | None = None,
) -> list[NewsItem]:
    """Lê e classifica manchetes recentes dos feeds RSS configurados."""
    now = now_ts or time.time()
    collected: list[NewsItem] = []

    for source_name, feed_url in RSS_FEEDS:
        try:
            resp = session.get(feed_url, timeout=8)
            resp.raise_for_status()
            root = ET.fromstring(resp.content)
            channel_items = root.findall(".//item")[:max_per_feed]
            for node in channel_items:
                title = (node.findtext("title") or "").strip()
                link = (node.findtext("link") or "").strip()
                pub_raw = node.findtext("pubDate")
                pub_ts = _parse_rss_timestamp(pub_raw, now)
                age_min = max(0.0, (now - pub_ts) / 60.0)
                category, hits = _classify_headline(title)
                if title:
                    collected.append(
                        NewsItem(
                            source=source_name,
                            title=title,
                            url=link,
                            published_ts=pub_ts,
                            age_minutes=round(age_min, 1),
                            category=category,
                            matched_keywords=hits,
                        )
                    )
        except Exception as exc:
            if errors is not None:
                errors.append(f"Erro RSS {source_name}: {exc}")

    collected.sort(key=lambda x: x.published_ts, reverse=True)
    return collected


def evaluate_news_shield(
    news_items: list[NewsItem],
    mexc_items: list[NewsItem],
    shield_window_minutes: float = 35.0,
) -> tuple[bool, list[str]]:
    """Verifica se há notícia crítica recente capaz de quebrar estratégias contrarian."""
    reasons: list[str] = []

    for item in news_items:
        if item.age_minutes <= shield_window_minutes and item.category in ("MACRO", "SHOCK"):
            kws = ", ".join(item.matched_keywords[:3])
            reasons.append(
                f"[{item.category} · {item.age_minutes:.0f}m atrás] {item.source}: "
                f"{item.title} (tags: {kws})"
            )

    for item in mexc_items:
        if item.age_minutes <= shield_window_minutes and (
            item.category == "SHOCK" or ("btc" in item.title.lower() and item.category == "MEXC")
        ):
            reasons.append(
                f"[MEXC · {item.age_minutes:.0f}m atrás] {item.title}"
            )

    return (len(reasons) > 0), reasons


def collect_intel_snapshot(
    symbol: str = "BTC_USDT",
    state_path: Path = DEFAULT_STATE_PATH,
    db_path: Path = DEFAULT_DB_PATH,
    save_artifacts: bool = True,
) -> IntelSnapshot:
    """Executa uma coleta completa e grava snapshot JSON + histórico SQLite."""
    init_intel_db(db_path)
    now_ts = time.time()
    now_iso = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    errors: list[str] = []

    with _create_http_session() as session:
        micro = fetch_mexc_microstructure(session, symbol=symbol, db_path=db_path, errors=errors)
        fg_val, fg_label, fg_delta = fetch_fear_and_greed(session, errors=errors)
        mexc_items = fetch_mexc_announcements(session, limit=5, now_ts=now_ts, errors=errors)
        rss_items = fetch_crypto_rss_news(session, max_per_feed=8, now_ts=now_ts, errors=errors)

    shield_active, shield_reasons = evaluate_news_shield(rss_items, mexc_items)

    snapshot = IntelSnapshot(
        collected_at_ts=now_ts,
        collected_at_iso=now_iso,
        microstructure=micro,
        fear_greed_value=fg_val,
        fear_greed_label=fg_label,
        fear_greed_delta=fg_delta,
        news_shield_active=shield_active,
        news_shield_reasons=shield_reasons,
        news_items=rss_items[:12],
        mexc_announcements=mexc_items[:6],
        errors=errors,
    )

    if save_artifacts:
        payload = asdict(snapshot)
        state_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        _persist_snapshot_db(db_path, snapshot, symbol, payload)

    return snapshot


def _persist_snapshot_db(
    db_path: Path, snapshot: IntelSnapshot, symbol: str, payload: dict[str, Any]
) -> None:
    m = snapshot.microstructure
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO market_snapshots (
                ts, symbol, last_price, funding_rate, hold_vol,
                basis_bps, book_imbalance, fear_greed, news_shield, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                snapshot.collected_at_ts,
                symbol,
                m.last_price if m else None,
                m.funding_rate if m else None,
                m.hold_vol if m else None,
                m.basis_bps if m else None,
                m.book_imbalance if m else None,
                snapshot.fear_greed_value,
                1 if snapshot.news_shield_active else 0,
                json.dumps(payload, ensure_ascii=False),
            ),
        )
        conn.commit()
    finally:
        conn.close()
