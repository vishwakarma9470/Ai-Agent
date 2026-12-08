from __future__ import annotations

import csv
import io
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from db import (
    DB_PATH,
    get_top_performing_hooks,
    get_videos_due_for_analytics,
    init_db,
    update_video_analytics,
)

SCOPES = ["https://www.googleapis.com/auth/yt-analytics.readonly"]
TOKEN_URI = "https://oauth2.googleapis.com/token"
REACH_REPORT_TYPE_ID = "channel_reach_basic_a1"
REACH_JOB_NAME = "Shorts Automation Reach CTR Job"


def _require_env(name: str) -> str:
    val = os.environ.get(name, "").strip()
    if not val:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return val


def get_analytics_credentials() -> Credentials:
    creds = Credentials(
        token=None,
        refresh_token=_require_env("YT_REFRESH_TOKEN"),
        token_uri=TOKEN_URI,
        client_id=_require_env("YT_CLIENT_ID"),
        client_secret=_require_env("YT_CLIENT_SECRET"),
        scopes=SCOPES,
    )
    try:
        creds.refresh(Request())
    except RefreshError as exc:
        raise RuntimeError(
            "OAuth refresh failed. Re-run get_refresh_token.py with the "
            "'yt-analytics.readonly' scope included and update YT_REFRESH_TOKEN."
        ) from exc
    return creds


def fetch_video_core_analytics(
    yt_analytics: Any,
    video_id: str,
    start_date: str,
    end_date: str,
) -> dict[str, float | int]:
    """Pull views, engagedViews, AVD, and retention % via YouTube Analytics API v2."""
    metric_sets = [
        "views,engagedViews,averageViewDuration,averageViewPercentage,likes,shares,subscribersGained",
        "views,averageViewDuration,averageViewPercentage,likes,shares,subscribersGained",
    ]

    response: dict[str, Any] | None = None
    for metrics_csv in metric_sets:
        try:
            response = (
                yt_analytics.reports()
                .query(
                    ids="channel==MINE",
                    startDate=start_date,
                    endDate=end_date,
                    metrics=metrics_csv,
                    filters=f"video=={video_id}",
                )
                .execute()
            )
            break
        except HttpError as err:
            if err.resp.status == 400 and "engagedViews" in metrics_csv:
                continue
            raise

    result = {
        "views": 0,
        "engaged_views": 0,
        "avg_view_duration_sec": 0.0,
        "avg_view_percentage": 0.0,
    }
    if not response or not response.get("rows"):
        return result

    headers = [h["name"] for h in response.get("columnHeaders", [])]
    row = dict(zip(headers, response["rows"][0]))

    views = int(row.get("views", 0) or 0)
    engaged_views = int(row.get("engagedViews", views) or 0)

    return {
        "views": views,
        "engaged_views": engaged_views,
        "avg_view_duration_sec": round(float(row.get("averageViewDuration", 0.0) or 0.0), 2),
        "avg_view_percentage": round(float(row.get("averageViewPercentage", 0.0) or 0.0), 2),
    }


def _ensure_reach_reporting_job(yt_reporting: Any) -> str | None:
    """Find or create the channel_reach_basic_a1 Reporting API job for thumbnail CTR."""
    jobs_resp = yt_reporting.jobs().list().execute()
    for job in jobs_resp.get("jobs", []):
        if job.get("reportTypeId") == REACH_REPORT_TYPE_ID:
            return str(job["id"])

    created = (
        yt_reporting.jobs()
        .create(
            body={
                "reportTypeId": REACH_REPORT_TYPE_ID,
                "name": REACH_JOB_NAME,
            }
        )
        .execute()
    )
    job_id = str(created["id"])
    print(
        f"[Analytics] Created Reporting API job '{REACH_REPORT_TYPE_ID}' (id={job_id}). "
        "First daily CTR CSV will appear within ~24-48 hours."
    )
    return job_id


def fetch_reach_ctr_map(
    creds: Credentials,
    target_video_ids: set[str],
    lookback_days: int = 14,
) -> dict[str, dict[str, float | int]]:
    """
    Download recent channel_reach_basic_a1 CSVs and compute impression-weighted CTR
    for each target video_id. Fails softly if Reporting API is not enabled yet.
    """
    if not target_video_ids:
        return {}

    try:
        yt_reporting = build("youtubereporting", "v1", credentials=creds, cache_discovery=False)
        job_id = _ensure_reach_reporting_job(yt_reporting)
        if not job_id:
            return {}

        created_after = (
            datetime.now(timezone.utc) - timedelta(days=lookback_days)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")

        reports_resp = (
            yt_reporting.jobs()
            .reports()
            .list(jobId=job_id, createdAfter=created_after)
            .execute()
        )
        reports = reports_resp.get("reports", [])
        if not reports:
            print("[Analytics] No Reach CSV reports generated yet; skipping thumbnail CTR for now.")
            return {}

        session = AuthorizedSession(creds)
        totals: dict[str, dict[str, float]] = {}

        for report in reports:
            dl_url = report.get("downloadUrl")
            if not dl_url:
                continue
            resp = session.get(dl_url, timeout=30)
            resp.raise_for_status()

            reader = csv.DictReader(io.StringIO(resp.text))
            for row in reader:
                vid = (row.get("video_id") or "").strip()
                if vid not in target_video_ids:
                    continue
                impressions = float(row.get("video_thumbnail_impressions") or 0.0)
                raw_ctr = float(row.get("video_thumbnail_impressions_ctr") or 0.0)
                if impressions <= 0:
                    continue

                bucket = totals.setdefault(vid, {"impressions": 0.0, "weighted_clicks": 0.0})
                bucket["impressions"] += impressions
                bucket["weighted_clicks"] += impressions * raw_ctr

        reach_map: dict[str, dict[str, float | int]] = {}
        for vid, agg in totals.items():
            impr = agg["impressions"]
            if impr <= 0:
                continue
            weighted_ctr = agg["weighted_clicks"] / impr
            # Reporting API returns CTR as clicks/impressions ratio (e.g., 0.065 -> 6.5%)
            ctr_pct = weighted_ctr * 100.0 if weighted_ctr <= 1.0 else weighted_ctr
            reach_map[vid] = {
                "impressions": int(round(impr)),
                "ctr_pct": round(ctr_pct, 2),
            }
        return reach_map

    except HttpError as exc:
        print(
            f"[Analytics Warn] Reporting API unavailable ({exc.resp.status}). "
            "Enable 'YouTube Reporting API' in Google Cloud Console for thumbnail CTR."
        )
        return {}
    except Exception as exc:
        print(f"[Analytics Warn] Skipping Reach CTR pull due to error: {exc}")
        return {}


def compute_performance_score(
    avg_view_pct: float,
    avg_view_duration_sec: float,
    engaged_view_rate_pct: float,
    ctr_pct: float | None,
) -> float:
    """
    Composite Shorts score weighting retention %, Shorts-feed engagement rate,
    thumbnail CTR (when available), and watch duration.
    """
    # Scale typical 2%-15% thumbnail CTR onto a comparable 10-75 range
    packaging_signal = min(ctr_pct * 5.0, 100.0) if ctr_pct is not None else engaged_view_rate_pct
    duration_component = min(avg_view_duration_sec, 60.0)

    score = (
        0.45 * min(avg_view_pct, 150.0)
        + 0.25 * min(engaged_view_rate_pct, 100.0)
        + 0.20 * packaging_signal
        + 0.10 * duration_component
    )
    return round(score, 2)


def sync_48h_analytics(
    db_path: Path = DB_PATH,
    min_age_hours: int = 48,
    max_retry_age_hours: int = 96,
) -> int:
    """Pull 48-hour YouTube Analytics + Reach CTR for eligible videos into pipeline.db."""
    conn = init_db(db_path)
    due_videos = get_videos_due_for_analytics(conn, min_age_hours=min_age_hours)
    if not due_videos:
        print(f"[Analytics] No published videos older than {min_age_hours}h pending sync.")
        return 0

    creds = get_analytics_credentials()
    yt_analytics = build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)

    target_ids = {v["youtube_video_id"] for v in due_videos}
    reach_map = fetch_reach_ctr_map(creds, target_video_ids=target_ids)

    now_utc = datetime.now(timezone.utc)
    end_date = now_utc.strftime("%Y-%m-%d")
    synced_count = 0

    for video in due_videos:
        vid = video["youtube_video_id"]
        pub_dt = datetime.fromisoformat(video["published_at"].replace("Z", "+00:00"))
        start_date = (pub_dt - timedelta(days=1)).strftime("%Y-%m-%d")
        age_hours = (now_utc - pub_dt).total_seconds() / 3600.0

        core = fetch_video_core_analytics(yt_analytics, vid, start_date=start_date, end_date=end_date)
        reach = reach_map.get(vid, {})

        views = int(core["views"])
        engaged_views = int(core["engaged_views"])
        engaged_rate_pct = round((engaged_views / views) * 100.0, 2) if views > 0 else 0.0
        impressions = reach.get("impressions")
        ctr_pct = reach.get("ctr_pct")

        score = compute_performance_score(
            avg_view_pct=float(core["avg_view_percentage"]),
            avg_view_duration_sec=float(core["avg_view_duration_sec"]),
            engaged_view_rate_pct=engaged_rate_pct,
            ctr_pct=float(ctr_pct) if ctr_pct is not None else None,
        )

        # Wait for YouTube's reporting lag if views are still 0 before 96 hours
        should_finalize = views > 0 or age_hours >= max_retry_age_hours

        update_video_analytics(
            conn=conn,
            youtube_video_id=vid,
            metrics={
                "views": views,
                "engaged_views": engaged_views,
                "engaged_view_rate": engaged_rate_pct,
                "impressions": impressions,
                "ctr_pct": ctr_pct,
                "avg_view_duration_sec": core["avg_view_duration_sec"],
                "avg_view_percentage": core["avg_view_percentage"],
                "performance_score": score if views > 0 else None,
            },
            mark_synced=should_finalize,
        )
        if should_finalize:
            synced_count += 1

        print(
            f"[Analytics] {vid} | views={views} | engaged={engaged_rate_pct}% | "
            f"AVD={core['avg_view_duration_sec']}s ({core['avg_view_percentage']}%) | "
            f"CTR={f'{ctr_pct}%' if ctr_pct is not None else 'n/a'} | score={score}"
        )

    return synced_count


def format_hooks_for_prompt(top_hooks: list[dict[str, Any]]) -> str:
    """Convert top historical hooks into a concise prompt block for script_agent.py."""
    if not top_hooks:
        return ""

    lines = [
        "Winning opening hooks from this channel's past Shorts (mimic the pacing, curiosity structure, and rhythm—never copy topics):"
    ]
    for idx, row in enumerate(top_hooks, start=1):
        ctr_str = f", CTR {row['ctr_48h']}%" if row.get("ctr_48h") is not None else ""
        lines.append(
            f"{idx}. Hook: \"{row['hook_text']}\" "
            f"(AVD {row['avg_view_duration_sec']}s, Retention {row['avg_view_percentage']}%, "
            f"Engaged {row['engaged_view_rate']}%{ctr_str}, Views {row['views_48h']})"
        )
    return "\n".join(lines)


if __name__ == "__main__":
    load_dotenv()
    synced = sync_48h_analytics()
    conn = init_db()
    hooks_preview = format_hooks_for_prompt(get_top_performing_hooks(conn, limit=5))
    print(f"\nSynced {synced} video(s).")
    if hooks_preview:
        print("\n" + hooks_preview)