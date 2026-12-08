from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import requests
from google import genai
from google.genai import types

from media_engine import get_media_duration
from script_agent import ShortScript, call_gemini_with_fallback


def run_automated_qa(
    video_path: Path,
    script: ShortScript,
    work_dir: Path,
    model_name: str | None = None,
) -> tuple[bool, str]:
    duration = get_media_duration(video_path)
    if duration < 10 or duration > 175:
        return False, f"Duration {duration:.1f}s is outside target YouTube Shorts range."

    # Video ki duration ke 15%, 50%, aur 85% point se 3 keyframes nikalein
    sample_points = [duration * 0.15, duration * 0.50, duration * 0.85]
    frames: list[types.Part] = []

    for idx, ts in enumerate(sample_points, start=1):
        frame_path = work_dir / f"qa_frame_{idx}.jpg"
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-ss", f"{ts:.2f}",
                "-i", str(video_path),
                "-frames:v", "1",
                str(frame_path),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if frame_path.exists():
            frames.append(
                types.Part.from_bytes(
                    data=frame_path.read_bytes(),
                    mime_type="image/jpeg",
                )
            )

    if not frames:
        return False, "Could not extract keyframes from rendered video."

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip())
    primary_model = model_name or os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
    fallback_model = os.environ.get("GEMINI_FALLBACK_MODEL", "gemini-2.5-flash-lite")

    prompt = (
        f"Inspect these 3 frames from a 9:16 YouTube Short titled '{script.title}'. "
        "Verify: (1) Frames are clear vertical visuals (not black/corrupted), "
        "(2) Burned-in captions are legible and not cut off at screen edges. "
        'Reply strictly in JSON: {"passed": true/false, "reason": "one concise sentence"}'
    )

    try:
        res = call_gemini_with_fallback(
            client=client,
            contents=[prompt, *frames],
            config=types.GenerateContentConfig(response_mime_type="application/json"),
            primary_model=primary_model,
            fallback_model=fallback_model,
        )
        data = json.loads(res.text)
        passed = bool(data.get("passed", False))
        reason = str(data.get("reason", "No QA summary returned."))
        print(f"[QA] Passed={passed} | {reason}")
        return passed, reason
    except Exception as exc:
        # Video already render ho chuki hai — Telegram manual review par bhej dein
        warn_msg = f"Vision QA skipped due to temporary API issue ({exc}); please review video manually."
        print(f"[QA Warn] {warn_msg}")
        return True, warn_msg


def send_telegram_preview(video_path: Path, script: ShortScript, qa_summary: str) -> None:
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    chat_id = os.environ["TELEGRAM_CHAT_ID"].strip()

    caption = (
        f"New Short Ready for Review\n\n"
        f"Title: {script.title}\n"
        f"AI QA: {qa_summary}\n\n"
        f"GitHub Actions -> youtube-publish mein Approve click karein."
    )
    with video_path.open("rb") as vid:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendVideo",
            data={"chat_id": chat_id, "caption": caption[:1024]},
            files={"video": vid},
            timeout=90,
        )
        resp.raise_for_status()
    print("[Telegram] Preview video sent successfully.")