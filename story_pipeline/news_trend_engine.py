"""
story_pipeline/news_trend_engine.py
─────────────────────────────────────
Stage 0/1: Real-Time Trending News -> Viral Topic Generator.

Scrapes clean RSS feeds (Google News Science/Tech/Health, Hacker News, NASA,
TechCrunch, Science Daily) and uses the Multi-LLM Router + Self-Training memory
to craft an original, non-duplicate, news-grounded "What if..." viral topic.
"""

from __future__ import annotations

import json
import random
import ssl
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

from prompts.script_prompts import CINEMATIC_SCRIPT_SYSTEM, TOPIC_FROM_NEWS_PROMPT
from story_pipeline.llm_router import route_json_completion
from story_pipeline.self_trainer import get_prompt_training_context
from story_pipeline.structured_log import log_print, log_recoverable_error

try:
    import certifi
    _SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except ImportError as exc:
    log_recoverable_error("news_trend_engine.certifi", exc)
    _SSL_CONTEXT = ssl.create_default_context()

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError as exc:
    log_recoverable_error("news_trend_engine.dotenv", exc)

BASE_DIR = Path(__file__).resolve().parent.parent
HISTORY_FILE = BASE_DIR / "story_pipeline" / "story_history.json"

# Clean reliable RSS feeds (Reddit omitted due to unauthenticated 429 rate limits)
RSS_FEEDS = [
    ("Google News - Science",    "https://news.google.com/rss/headlines/section/topic/SCIENCE?hl=en-US&gl=US&ceid=US:en"),
    ("Google News - Technology", "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-US&gl=US&ceid=US:en"),
    ("Google News - Health",     "https://news.google.com/rss/headlines/section/topic/HEALTH?hl=en-US&gl=US&ceid=US:en"),
    ("Hacker News",              "https://news.ycombinator.com/rss"),
    ("TechCrunch",               "https://techcrunch.com/feed/"),
    ("NASA News",                "https://www.nasa.gov/feed/"),
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; ShortsPipelineBot/2.0; +https://github.com/Chiru9030/Automation)",
    "Accept": "application/rss+xml, application/xml, text/xml, */*",
}


def _fetch_rss(url: str, timeout: int = 5) -> list[str]:
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        root = ET.fromstring(raw)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        titles = [
            item.findtext("title", "").strip()
            for item in root.iter("item")
            if item.findtext("title")
        ]
        if not titles:
            titles = [
                e.get("term", e.text or "").strip()
                for e in root.findall(".//atom:title", ns)
            ]
        return [t for t in titles if len(t) > 15][:10]
    except Exception as exc:
        log_print(f"  ⚠️ [NewsEngine] RSS fetch note ({url[:50]}): {exc}")
        return []


def scrape_trending_headlines(max_sources: int = 5) -> list[str]:
    all_headlines: list[str] = []
    sampled = random.sample(RSS_FEEDS, min(max_sources, len(RSS_FEEDS)))

    for source_name, url in sampled:
        log_print(f"  📡 [NewsEngine] Fetching {source_name}...")
        headlines = _fetch_rss(url)
        all_headlines.extend(headlines)
        if len(all_headlines) >= 30:
            break

    seen: set[str] = set()
    unique: list[str] = []
    for h in all_headlines:
        h_low = h.lower()
        if h_low not in seen and len(h) > 15:
            seen.add(h_low)
            unique.append(h)
    log_print(f"  ✅ [NewsEngine] Collected {len(unique)} unique headlines from RSS feeds.")
    return unique[:25]


def _load_history_state() -> tuple[int, list[str]]:
    if not HISTORY_FILE.exists():
        return 1, []
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        ep = int(data.get("episode_count", 0)) + 1
        used = list(dict.fromkeys(data.get("used_topics", []) + data.get("generated_topics", [])))
        return ep, used
    except Exception as exc:
        log_recoverable_error("news_trend_engine.load_history", exc)
        return 1, []


_DEDUP_STOPWORDS = {
    "what", "when", "where", "which", "while", "with", "that", "this", "from", "into",
    "just", "most", "more", "about", "after", "before", "away", "near", "over", "under",
    "earth", "secret", "hidden", "scientists", "engineers", "researchers", "inside",
    "shocking", "happens", "nasa", "tiny", "giant", "modern", "how", "why", "the", "and",
    "for", "our", "your", "new", "real", "truth", "story", "behind", "found", "turning",
}


def _normalize_topic_tokens(text: str) -> tuple[list[str], set[str], set[str]]:
    """Extracts ordered stemmed tokens, unique token set, and distinctive 2-word entity phrases."""
    import re

    raw_words = re.findall(r"[a-z0-9]+", (text or "").lower())
    stemmed_all: list[str] = []
    for w in raw_words:
        if len(w) <= 1 and not w.isdigit():
            continue
        if len(w) >= 5 and w.endswith("ing") and not w.endswith(("ring", "king", "thing")):
            w = w[:-3]
        elif len(w) >= 5 and w.endswith("ed") and not w.endswith("eed"):
            w = w[:-2]
        elif len(w) >= 4 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) >= 4 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
            w = w[:-1]
        stemmed_all.append(w)

    content = [w for w in stemmed_all if (len(w) >= 3 or w.isdigit()) and w not in _DEDUP_STOPWORDS]
    phrases = {f"{content[i]} {content[i + 1]}" for i in range(len(content) - 1)}
    # Also capture numeric+unit or proper-name pairs like "voyager 1" / "15 billion"
    for i in range(len(stemmed_all) - 1):
        a, b = stemmed_all[i], stemmed_all[i + 1]
        if (a.isdigit() or b.isdigit()) and a not in _DEDUP_STOPWORDS and b not in _DEDUP_STOPWORDS:
            phrases.add(f"{a} {b}")
    return content, set(content), phrases


def _is_topic_duplicate(candidate: str, used_topics: list[str]) -> bool:
    cand_low = (candidate or "").lower().strip()
    if not cand_low:
        return True
    _, cand_tokens, cand_phrases = _normalize_topic_tokens(cand_low)
    for u in used_topics or []:
        u_low = (u or "").lower().strip()
        if not u_low:
            continue
        if cand_low == u_low or (len(cand_low) >= 12 and (cand_low in u_low or u_low in cand_low)):
            return True
        _, u_tokens, u_phrases = _normalize_topic_tokens(u_low)
        if cand_phrases and u_phrases and (cand_phrases & u_phrases):
            return True
        if cand_tokens and u_tokens:
            overlap = len(cand_tokens & u_tokens)
            min_len = min(len(cand_tokens), len(u_tokens))
            union = len(cand_tokens | u_tokens)
            if (min_len > 0 and overlap >= 2 and (overlap / min_len) >= 0.50) or (
                union > 0 and overlap >= 3 and (overlap / union) >= 0.45
            ):
                return True
    return False


def generate_news_grounded_topic(
    used_topics: Optional[list[str]] = None,
    fallback_pool: Optional[list[dict]] = None,
) -> dict:
    """
    Scrapes real-time science/tech headlines, applies self-training memory, and
    generates a unique viral topic via the Multi-LLM Router.
    """
    ep_num, history_used = _load_history_state()
    if used_topics is None:
        used_topics = history_used
    else:
        used_topics = list(dict.fromkeys(list(used_topics) + list(history_used)))

    log_print("🔍 [NewsEngine] Scraping live trending science & tech headlines...")
    headlines = scrape_trending_headlines(max_sources=5)

    if not headlines:
        log_print("⚠️ [NewsEngine] No RSS headlines reachable; checking viral topic engine...")
        return _fallback_topic(ep_num, used_topics, fallback_pool)

    headlines_text = "\n".join(f"• {h}" for h in headlines[:18])
    used_text = "\n".join(f"• {t}" for t in (used_topics or [])[-35:])
    learned_ctx = get_prompt_training_context()

    prompt = (
        TOPIC_FROM_NEWS_PROMPT.format(
            headlines=headlines_text,
            used_topics=used_text or "(none yet)",
        )
        + f"\n\n═══ SELF-TRAINING GUIDANCE ═══\n{learned_ctx}\n"
    )

    def _validate_topic(d: dict) -> None:
        t = (d.get("topic") or "").strip()
        if len(t) < 12:
            raise ValueError("Topic too short or missing")
        if _is_topic_duplicate(t, used_topics or []):
            raise ValueError(f"Topic already used or near-duplicate: {t}")

    try:
        data, provider = route_json_completion(
            system_prompt=CINEMATIC_SCRIPT_SYSTEM,
            user_prompt=prompt,
            role="topic",
            temperature=0.55,
            max_tokens=800,
            validator=_validate_topic,
        )
        data["episode"] = ep_num
        if not data.get("top_hook_banner"):
            data["top_hook_banner"] = data["topic"][:55]
        log_print(f"  ✅ [NewsEngine] ({provider}) Topic #{ep_num}: '{data['topic']}'")
        if data.get("news_source_headline"):
            log_print(f"  📰 [NewsEngine] Grounded in headline: '{data['news_source_headline']}'")
        try:
            from story_pipeline.telegram_notifier import RUN_TRACKER
            is_bk = bool(RUN_TRACKER.stage_meta.get("Topic", {}).get("is_backup", False))
            RUN_TRACKER.record_stage_model("Topic", f"News + {provider}", is_backup=is_bk)
        except Exception as exc:
            log_recoverable_error("news_trend_engine.run_tracker", exc)
        return data
    except Exception as exc:
        log_print(f"⚠️ [NewsEngine] Router failed ({exc}); using curated fallback.")
        return _fallback_topic(ep_num, used_topics, fallback_pool)


def _fallback_topic(ep_num: int, used_topics: list[str], fallback_pool: Optional[list[dict]]) -> dict:
    if fallback_pool is None:
        try:
            from story_pipeline.viral_topic_engine import VIRAL_TOPIC_POOL
            fallback_pool = VIRAL_TOPIC_POOL
        except ImportError as exc:
            log_recoverable_error("news_trend_engine.import_pool", exc)
            fallback_pool = []

    unused = [t for t in (fallback_pool or []) if t.get("topic") and not _is_topic_duplicate(t["topic"], used_topics or [])]
    pool = unused if unused else (fallback_pool or [])
    chosen = dict(random.choice(pool)) if pool else {
        "topic": "What happens if Earth loses its magnetic field for 60 seconds?",
        "top_hook_banner": "IF EARTH LOST ITS MAGNETIC SHIELD...",
        "hook_premise": "Deadly solar radiation would strip ozone within moments while auroras ignite across the equator.",
        "category": "Dark Sci-Fi / Science Paradox",
        "style": "Hyper-realistic CGI dark sci-fi Unreal Engine 5 render, 8k",
    }
    chosen["episode"] = ep_num
    chosen["news_source_headline"] = "Curated viral pool fallback"
    chosen["viral_angle"] = "High curiosity gap + science impact"
    try:
        from story_pipeline.telegram_notifier import RUN_TRACKER
        RUN_TRACKER.record_stage_model("Topic", "Curated Pool (Fallback)", is_backup=True, retries=1)
    except Exception as exc:
        log_recoverable_error("news_trend_engine.fallback_tracker", exc)
    return chosen
