from __future__ import annotations

import os
import re
import sqlite3
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import requests
from googleapiclient.discovery import build

# Regional spam ya engagement-bait Shorts filter karne ke liye
BLOCKED_TITLE_TERMS = (
    "comment ai", "comment link", "dm me", "link in bio",
    "telugu", "tamil", "malayalam", "kannada",
    "anukuntunnara", "chesinavi", "chudandi", "telusa",
)


def _fetch_live_tech_news(query: str, max_items: int = 5) -> list[str]:
    """Free Google News RSS se pichle 3 din ki real tech/AI news headlines nikalta hai."""
    q_encoded = urllib.parse.quote(f"{query} when:3d")
    rss_url = f"https://news.google.com/rss/search?q={q_encoded}&hl=en-IN&gl=IN&ceid=IN:en"
    try:
        resp = requests.get(
            rss_url,
            headers={"User-Agent": "Mozilla/5.0 (YTShortsResearchBot/1.0)"},
            timeout=15,
        )
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
        headlines: list[str] = []
        for item in root.findall("./channel/item")[:max_items]:
            title = (item.findtext("title") or "").strip()
            pub_date = (item.findtext("pubDate") or "").strip()
            if title:
                headlines.append(f"- {title} ({pub_date[:16]})")
        return headlines
    except Exception as exc:
        print(f"[Research Warn] Google News RSS skip hua: {exc}")
        return []


def _get_used_ids(conn: sqlite3.Connection) -> set[str]:
    """Existing pipeline.db se already used video IDs safely nikalta hai."""
    used: set[str] = set()
    try:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        ]
        for table in tables:
            cols = [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]
            for col in ("source_video_id", "video_id", "topic_hash"):
                if col in cols:
                    for (val,) in conn.execute(f"SELECT {col} FROM {table} WHERE {col} IS NOT NULL"):
                        used.add(str(val))
    except Exception:
        pass
    return used


def _is_clean_english_or_hindi(title: str) -> bool:
    low = title.lower()
    if any(term in low for term in BLOCKED_TITLE_TERMS):
        return False
    # Non-Latin / non-Devanagari scripts (Telugu, Tamil, Arabic, etc.) skip karein
    if re.search(r"[\u0B80-\u0DFF\u0600-\u06FF\u4E00-\u9FFF]", title):
        return False
    return True


def find_viral_topic(niche: str, conn: sqlite3.Connection) -> dict:
    api_key = os.environ["YOUTUBE_API_KEY"].strip()
    youtube = build("youtube", "v3", developerKey=api_key)
    used_ids = _get_used_ids(conn)

    published_after = (datetime.now(timezone.utc) - timedelta(days=14)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )

    search_resp = (
        youtube.search()
        .list(
            q=f"{niche} #shorts",
            part="snippet",
            type="video",
            videoDuration="short",
            order="viewCount",
            publishedAfter=published_after,
            relevanceLanguage="en",
            maxResults=25,
        )
        .execute()
    )

    video_ids = [
        item["id"]["videoId"]
        for item in search_resp.get("items", [])
        if item.get("id", {}).get("videoId") not in used_ids
    ]

    if not video_ids:
        raise RuntimeError("No fresh YouTube Shorts found for this niche.")

    details_resp = (
        youtube.videos()
        .list(part="snippet,statistics", id=",".join(video_ids))
        .execute()
    )

    now = datetime.now(timezone.utc)
    candidates: list[dict] = []

    for item in details_resp.get("items", []):
        snippet = item.get("snippet", {})
        stats = item.get("statistics", {})
        title = (snippet.get("title") or "").strip()

        if not title or not _is_clean_english_or_hindi(title):
            continue

        views = int(stats.get("viewCount") or 0)
        pub_str = snippet.get("publishedAt", "")
        pub_dt = datetime.fromisoformat(pub_str.replace("Z", "+00:00"))
        age_hours = max(1.0, (now - pub_dt).total_seconds() / 3600.0)
        vph = round(views / age_hours, 2)

        desc = re.sub(r"\s+", " ", (snippet.get("description") or "")).strip()[:450]
        candidates.append(
            {
                "video_id": item["id"],
                "title": title,
                "description": desc,
                "channel": snippet.get("channelTitle", ""),
                "views": views,
                "vph": vph,
            }
        )

    if not candidates:
        raise RuntimeError("All candidate YouTube videos were filtered out.")

    candidates.sort(key=lambda x: x["vph"], reverse=True)
    best = candidates[0]

    # Ab isi topic aur niche par live Google News RSS se real context jodein
    topic_keywords = " ".join(re.findall(r"[A-Za-z0-9]+", best["title"])[:5])
    topic_news = _fetch_live_tech_news(topic_keywords, max_items=3)
    niche_news = _fetch_live_tech_news("AI tools technology breakthrough", max_items=3)

    research_brief = (
        f"TRENDING YOUTUBE SHORT:\n"
        f"- Title: {best['title']}\n"
        f"- Channel: {best['channel']} | {best['views']} views ({best['vph']} VPH)\n"
        f"- Description Context: {best['description'] or 'Not provided'}\n\n"
        f"LIVE TECH NEWS CONTEXT (Last 3 Days):\n"
        + ("\n".join(topic_news or niche_news) if (topic_news or niche_news) else "- Use verified, concrete technical facts only.")
    )

    best["research_brief"] = research_brief
    print(f"[Research] Picked '{best['title']}' | {best['views']} views ({best['vph']} VPH)")
    return best