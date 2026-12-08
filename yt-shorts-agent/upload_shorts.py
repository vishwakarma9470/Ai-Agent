from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib import request as urllib_request

import httplib2
from dotenv import load_dotenv
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from db import init_db, mark_video_published

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
TOKEN_URI = "https://oauth2.googleapis.com/token"

CHUNK_SIZE_BYTES = 4 * 1024 * 1024  # 4 MB chunk upload
MAX_RETRIES = 6
RETRIABLE_STATUS_CODES = {500, 502, 503, 504}
RETRIABLE_EXCEPTIONS = (httplib2.HttpLib2Error, TimeoutError, ConnectionError, OSError)
FATAL_ERROR_REASONS = {"quotaExceeded", "uploadLimitExceeded", "forbidden", "unauthorized"}


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable / GitHub Secret: {name}")
    return value


def get_youtube_service() -> Any:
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
            "YouTube OAuth token refresh fail hua. Check karein ki YT_REFRESH_TOKEN sahi hai "
            "aur Google Cloud OAuth Consent Screen 'In Production' mode par hai."
        ) from exc

    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def sanitize_title(raw_title: str, append_shorts_tag: bool = False) -> str:
    title = raw_title.replace("<", "").replace(">", "").strip()
    if append_shorts_tag and "#shorts" not in title.lower():
        suffix = " #Shorts"
        title = f"{title[: 100 - len(suffix)].rstrip()}{suffix}"
    return title[:100]


def sanitize_tags(tags: list[str], max_total_chars: int = 480) -> list[str]:
    cleaned: list[str] = []
    total_len = 0
    for tag in tags:
        item = tag.replace("<", "").replace(">", "").strip()
        if not item:
            continue
        projected = total_len + len(item) + (3 if " " in item else 1)
        if projected > max_total_chars:
            break
        cleaned.append(item)
        total_len = projected
    return cleaned


def resolve_publish_at(publish_at_iso: str | None, delay_hours: float | None) -> str | None:
    now_utc = datetime.now(timezone.utc)

    if publish_at_iso:
        parsed = datetime.fromisoformat(publish_at_iso.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        target_utc = parsed.astimezone(timezone.utc)
    elif delay_hours is not None and delay_hours > 0:
        target_utc = now_utc + timedelta(hours=delay_hours)
    else:
        return None

    if target_utc <= now_utc + timedelta(minutes=5):
        target_utc = now_utc + timedelta(minutes=10)

    return target_utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def extract_http_error_reason(err: HttpError) -> str:
    try:
        payload = json.loads(err.content.decode("utf-8"))
        errors = payload.get("error", {}).get("errors", [])
        if errors:
            return str(errors[0].get("reason", "unknown"))
    except Exception:
        pass
    return "unknown"


def upload_video_resumable(
    youtube: Any,
    video_path: Path,
    metadata: dict[str, Any],
    privacy_status: str = "public",
    publish_at_iso: str | None = None,
    category_id: str = "28",
    made_for_kids: bool = False,
    contains_synthetic_media: bool = False,
    notify_subscribers: bool = True,
) -> dict[str, Any]:
    if not video_path.exists() or video_path.stat().st_size == 0:
        raise FileNotFoundError(f"Video file missing or empty: {video_path}")

    effective_privacy = "private" if publish_at_iso else privacy_status

    status_body: dict[str, Any] = {
        "privacyStatus": effective_privacy,
        "selfDeclaredMadeForKids": made_for_kids,
        "containsSyntheticMedia": contains_synthetic_media,
    }
    if publish_at_iso:
        status_body["publishAt"] = publish_at_iso

    body = {
        "snippet": {
            "title": sanitize_title(metadata.get("title", "New Short")),
            "description": str(metadata.get("description", ""))[:5000],
            "tags": sanitize_tags(metadata.get("tags", [])),
            "categoryId": str(category_id),
        },
        "status": status_body,
    }

    media = MediaFileUpload(
        str(video_path),
        mimetype="video/mp4",
        chunksize=CHUNK_SIZE_BYTES,
        resumable=True,
    )

    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media,
        notifySubscribers=notify_subscribers,
    )

    response: dict[str, Any] | None = None
    retries = 0

    print(
        f"[Upload] Shuru ho raha hai: {video_path.name} "
        f"({video_path.stat().st_size / (1024 * 1024):.2f} MB) | "
        f"privacy={effective_privacy} | publishAt={publish_at_iso or 'immediate'}"
    )

    while response is None:
        try:
            status, response = request.next_chunk()
            if status is not None:
                print(f"[Upload] Progress: {int(status.progress() * 100)}%")
            retries = 0
        except HttpError as err:
            reason = extract_http_error_reason(err)
            status_code = err.resp.status

            if reason in FATAL_ERROR_REASONS or status_code not in RETRIABLE_STATUS_CODES:
                raise RuntimeError(
                    f"Fatal YouTube API error (HTTP {status_code}, reason={reason}): "
                    f"{err.content.decode('utf-8', errors='replace')}"
                ) from err

            retries += 1
            if retries > MAX_RETRIES:
                raise RuntimeError(f"Exceeded {MAX_RETRIES} retries on HTTP {status_code}.") from err

            sleep_sec = (2 ** retries) + random.uniform(0.0, 1.5)
            print(f"[Retry {retries}/{MAX_RETRIES}] HTTP {status_code}. Waiting {sleep_sec:.1f}s...")
            time.sleep(sleep_sec)
        except RETRIABLE_EXCEPTIONS as err:
            retries += 1
            if retries > MAX_RETRIES:
                raise RuntimeError(f"Exceeded {MAX_RETRIES} retries after network error: {err}") from err

            sleep_sec = (2 ** retries) + random.uniform(0.0, 1.5)
            print(f"[Retry {retries}/{MAX_RETRIES}] Network error: {err}. Waiting {sleep_sec:.1f}s...")
            time.sleep(sleep_sec)

    video_id = response["id"]
    print(f"[Upload] Complete! Video ID: {video_id} | https://youtube.com/shorts/{video_id}")
    return response


def notify_telegram_published(video_id: str, title: str, publish_at_iso: str | None) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return

    schedule_line = f"Scheduled (UTC): {publish_at_iso}" if publish_at_iso else "Status: Uploaded"
    text = (
        f"YouTube Short Upload Ho Gaya!\n\n"
        f"Title: {title}\n"
        f"{schedule_line}\n"
        f"Link: https://youtube.com/shorts/{video_id}"
    )
    payload = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
    req = urllib_request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib_request.urlopen(req, timeout=15):
            pass
    except Exception as exc:
        print(f"[Warn] Telegram alert nahi gaya (par video upload ho chuka hai): {exc}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Upload a YouTube Short using OAuth refresh token.")
    parser.add_argument("--video", type=Path, default=None)
    parser.add_argument("--metadata", type=Path, default=Path("build_short/metadata.json"))
    parser.add_argument(
        "--privacy",
        choices=["public", "unlisted", "private"],
        default=os.environ.get("YT_PRIVACY_STATUS", "public"),
    )
    parser.add_argument("--publish-at", default=os.environ.get("YT_PUBLISH_AT") or None)
    parser.add_argument(
        "--delay-hours",
        type=float,
        default=float(os.environ["YT_DELAY_HOURS"]) if os.environ.get("YT_DELAY_HOURS") else None,
    )
    parser.add_argument("--category-id", default=os.environ.get("YT_CATEGORY_ID", "28"))
    parser.add_argument(
        "--synthetic-media",
        action=argparse.BooleanOptionalAction,
        default=os.environ.get("YT_SYNTHETIC_MEDIA", "false").lower() == "true",
    )
    return parser.parse_args()


def main() -> None:
    load_dotenv()
    args = parse_args()

    if args.video is not None:
        video_path = args.video
    elif Path("build_short/final_short_captioned.mp4").exists():
        video_path = Path("build_short/final_short_captioned.mp4")
    else:
        video_path = Path("build_short/final_short.mp4")

    if not args.metadata.exists():
        raise FileNotFoundError(f"Metadata file not found: {args.metadata}")
    metadata = json.loads(args.metadata.read_text(encoding="utf-8"))

    publish_at_iso = resolve_publish_at(args.publish_at, args.delay_hours)
    youtube = get_youtube_service()

    response = upload_video_resumable(
        youtube=youtube,
        video_path=video_path,
        metadata=metadata,
        privacy_status=args.privacy,
        publish_at_iso=publish_at_iso,
        category_id=args.category_id,
        contains_synthetic_media=args.synthetic_media,
    )

    # NAYA STEP: Live video_id aur publish time pipeline.db mein save karein
    # taaki 48 ghante baad analytics_loop.py iska data pull kar sake
    live_time_iso = publish_at_iso or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    scenes = metadata.get("scenes") or []
    opening_hook = scenes[0].get("narration", "") if scenes else ""

    conn = init_db()
    mark_video_published(
        conn=conn,
        generated_title=metadata.get("title", "New Short"),
        youtube_video_id=response["id"],
        published_at_iso=live_time_iso,
        hook_text=opening_hook,
    )

    result_path = args.metadata.parent / "upload_result.json"
    result_path.write_text(
        json.dumps(
            {
                "video_id": response["id"],
                "url": f"https://youtube.com/shorts/{response['id']}",
                "privacy_status": response.get("status", {}).get("privacyStatus"),
                "publish_at": publish_at_iso,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    notify_telegram_published(response["id"], metadata.get("title", "New Short"), publish_at_iso)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[FATAL] {exc}", file=sys.stderr)
        sys.exit(1)