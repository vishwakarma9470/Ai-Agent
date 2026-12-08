from __future__ import annotations

import asyncio
import base64
import math
import os
import subprocess
import time
from pathlib import Path

import edge_tts
import requests

from script_agent import ShortScript

WIKIMEDIA_HEADERS = {
    "User-Agent": "YTShortsAutomationBot/1.0 (https://github.com/local-shorts-agent; Python requests)"
}
CF_FLUX_MODEL = "@cf/black-forest-labs/flux-1-schnell"
SCENE_PAD_SEC = 0.18  # Har scene ke baad natural breathing gap taaki aawaz kabhi na kate


async def _synthesize_voice(text: str, out_mp3: Path, voice: str, rate: str) -> None:
    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
    await communicate.save(str(out_mp3))


def get_media_duration(media_path: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(media_path),
    ]
    return float(subprocess.check_output(cmd).decode().strip())


def _download_image_file(url: str, out_img: Path, headers: dict[str, str] | None = None) -> bool:
    try:
        resp = requests.get(url, headers=headers or WIKIMEDIA_HEADERS, timeout=30)
        resp.raise_for_status()
        content_type = resp.headers.get("Content-Type", "").lower()
        if not content_type.startswith("image/") or len(resp.content) < 5000:
            return False
        out_img.write_bytes(resp.content)
        return True
    except Exception:
        return False


def _generate_with_cloudflare_flux(
    visual_cue: str,
    out_img: Path,
    steps: int = 6,
) -> bool:
    """Bright commercial MKBHD/Apple editorial look — zero dark silhouettes, zero fake text."""
    account_id = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    api_token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    if not account_id or not api_token or account_id.startswith("your_") or api_token.startswith("your_"):
        return False

    prompt = (
        f"High-end commercial editorial photograph of {visual_cue}. "
        "Well-lit clean studio lighting, vibrant realistic colors, crisp focus, "
        "shallow depth of field, vertical center composition, shot on 50mm f/1.8 lens, "
        "bright balanced exposure, ultra-sharp 8k tech magazine aesthetic. "
        "Strictly no text, no letters, no numbers, no UI menus, no logos, no watermarks, no dark silhouette."
    )

    url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{CF_FLUX_MODEL}"
    headers = {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
    }
    payload = {"prompt": prompt[:2000], "steps": max(4, min(steps, 8))}

    for attempt in range(1, 3):
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=60)
            if resp.status_code != 200:
                print(f"[Media Warn] Cloudflare FLUX HTTP {resp.status_code}: {resp.text[:180]}")
                time.sleep(2 * attempt)
                continue

            b64_img = (resp.json().get("result") or {}).get("image")
            if not b64_img:
                return False

            img_bytes = base64.b64decode(b64_img)
            if len(img_bytes) < 5000:
                return False

            out_img.write_bytes(img_bytes)
            return True
        except Exception as exc:
            print(f"[Media Warn] Cloudflare FLUX attempt {attempt} fail: {exc}")
            time.sleep(2 * attempt)

    return False


def _fetch_from_unsplash(query: str, out_img: Path, used_urls: set[str]) -> bool:
    access_key = os.environ.get("UNSPLASH_ACCESS_KEY", "").strip()
    if not access_key or access_key.startswith("your_"):
        return False

    short_query = " ".join(query.split()[:4])
    try:
        resp = requests.get(
            "https://api.unsplash.com/search/photos",
            headers={"Authorization": f"Client-ID {access_key}"},
            params={"query": short_query, "orientation": "portrait", "per_page": 8},
            timeout=20,
        )
        resp.raise_for_status()
        for item in resp.json().get("results", []):
            url = (item.get("urls", {}).get("regular") or "").strip()
            if not url or url in used_urls:
                continue
            if _download_image_file(url, out_img, headers={"User-Agent": WIKIMEDIA_HEADERS["User-Agent"]}):
                used_urls.add(url)
                return True
    except Exception as exc:
        print(f"[Media Warn] Unsplash skip hua: {exc}")
    return False


def _fetch_from_wikimedia(query: str, out_img: Path, used_urls: set[str]) -> bool:
    short_query = " ".join(query.split()[:3])
    for q in (short_query, "modern technology office", "microchip macro"):
        try:
            resp = requests.get(
                "https://commons.wikimedia.org/w/api.php",
                headers=WIKIMEDIA_HEADERS,
                params={
                    "action": "query",
                    "format": "json",
                    "generator": "search",
                    "gsrnamespace": "6",
                    "gsrsearch": f"filetype:bitmap {q}",
                    "gsrlimit": "10",
                    "prop": "imageinfo",
                    "iiprop": "url|size|mime",
                    "iiurlwidth": "1400",
                },
                timeout=20,
            )
            resp.raise_for_status()
            pages = resp.json().get("query", {}).get("pages", {})
            for page in pages.values():
                info_list = page.get("imageinfo") or []
                if not info_list:
                    continue
                info = info_list[0]
                if (info.get("mime") or "").lower() not in ("image/jpeg", "image/png"):
                    continue
                if int(info.get("width") or 0) < 800 or int(info.get("height") or 0) < 800:
                    continue
                url = (info.get("thumburl") or info.get("url") or "").strip()
                if url and url not in used_urls and _download_image_file(url, out_img):
                    used_urls.add(url)
                    time.sleep(0.3)
                    return True
        except Exception:
            time.sleep(0.3)
    return False


def _render_ken_burns_clip(
    image_path: Path,
    audio_path: Path,
    out_mp4: Path,
    audio_duration: float,
    scene_index: int,
) -> None:
    """Clean bright Ken Burns motion + padded audio so NO word ever gets cut."""
    fps = 30
    clip_dur = audio_duration + SCENE_PAD_SEC
    total_frames = max(1, int(math.ceil(clip_dur * fps)))

    # Energetic zoom-in / zoom-out alternating across fast scenes
    if scene_index % 2 == 1:
        zoom_expr = "min(zoom+0.0014,1.22)"
    else:
        zoom_expr = "if(eq(on,1),1.22,max(1.0,zoom-0.0014))"

    vf = (
        "scale=1296:2304:force_original_aspect_ratio=increase,"
        "crop=1296:2304,"
        f"zoompan=z='{zoom_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"d={total_frames}:s=1080x1920:fps={fps},"
        "eq=contrast=1.04:brightness=0.02:saturation=1.08,"
        "format=yuv420p"
    )
    af = (
        f"loudnorm=I=-14:TP=-1.5:LRA=11,"
        f"apad=pad_dur={SCENE_PAD_SEC:.2f},"
        f"atrim=0:{clip_dur:.3f},"
        f"asetpts=PTS-STARTPTS"
    )

    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", str(image_path),
        "-i", str(audio_path),
        "-t", f"{clip_dur:.3f}",
        "-vf", vf,
        "-af", af,
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-preset", "fast", "-crf", "19",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True)


def _render_fallback_bg_clip(audio_path: Path, out_mp4: Path, audio_duration: float) -> None:
    clip_dur = audio_duration + SCENE_PAD_SEC
    af = (
        f"loudnorm=I=-14:TP=-1.5:LRA=11,"
        f"apad=pad_dur={SCENE_PAD_SEC:.2f},"
        f"atrim=0:{clip_dur:.3f},"
        f"asetpts=PTS-STARTPTS"
    )
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c=#1e293b:s=1080x1920:r=30:d={clip_dur:.3f}",
        "-i", str(audio_path),
        "-t", f"{clip_dur:.3f}",
        "-af", af,
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True)


def _concat_clips_cleanly(scene_clips: list[Path], out_mp4: Path) -> None:
    """Filter-complex concat: eliminates Non-monotonic DTS & audio pops/cuts completely."""
    inputs: list[str] = []
    concat_parts: list[str] = []
    for idx, clip in enumerate(scene_clips):
        inputs.extend(["-i", str(clip)])
        concat_parts.append(f"[{idx}:v:0][{idx}:a:0]")

    n = len(scene_clips)
    bg_music = Path("assets/music/bg.mp3")

    if bg_music.exists():
        # Optional subtle background music mixed smoothly under voiceover
        inputs.extend(["-stream_loop", "-1", "-i", str(bg_music)])
        fc = (
            f"{''.join(concat_parts)}concat=n={n}:v=1:a=1[v][voice];"
            f"[{n}:a:0]volume=0.10,aresample=44100[bgm];"
            f"[voice][bgm]amix=inputs=2:duration=first:dropout_transition=2[aout]"
        )
        audio_map = "[aout]"
    else:
        fc = f"{''.join(concat_parts)}concat=n={n}:v=1:a=1[v][aout]"
        audio_map = "[aout]"

    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        *inputs,
        "-filter_complex", fc,
        "-map", "[v]", "-map", audio_map,
        "-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
        "-movflags", "+faststart",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True)


def render_base_short(
    script: ShortScript,
    work_dir: Path,
    voice: str = "hi-IN-MadhurNeural",
    rate: str = "+6%",
) -> Path:
    work_dir.mkdir(parents=True, exist_ok=True)
    scene_clips: list[Path] = []
    used_urls: set[str] = set()

    for idx, scene in enumerate(script.scenes, start=1):
        audio_path = work_dir / f"scene_{idx}.mp3"
        img_path = work_dir / f"raw_{idx}.jpg"
        rendered_clip = work_dir / f"clip_{idx}.mp4"

        print(f"[Media] Scene {idx}/{len(script.scenes)}: TTS + Pro Visual ('{scene.pexels_query[:48]}...')")
        asyncio.run(_synthesize_voice(scene.narration, audio_path, voice=voice, rate=rate))
        duration = get_media_duration(audio_path)

        got_image = (
            _generate_with_cloudflare_flux(scene.pexels_query, img_path)
            or _fetch_from_unsplash(scene.pexels_query, img_path, used_urls)
            or _fetch_from_wikimedia(scene.pexels_query, img_path, used_urls)
        )

        if got_image:
            _render_ken_burns_clip(img_path, audio_path, rendered_clip, duration, scene_index=idx)
        else:
            _render_fallback_bg_clip(audio_path, rendered_clip, duration)

        scene_clips.append(rendered_clip)

    merged_mp4 = work_dir / "final_short.mp4"
    _concat_clips_cleanly(scene_clips, merged_mp4)
    return merged_mp4