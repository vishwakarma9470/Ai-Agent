from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

from analytics_loop import format_hooks_for_prompt, sync_48h_analytics
from captions import CaptionStyle, add_hormozi_captions
from db import get_top_performing_hooks, init_db, save_topic
from media_engine import render_base_short
from qa_notify import run_automated_qa, send_telegram_preview
from research import find_viral_topic
from script_agent import generate_reviewed_script

WORK_DIR = Path("build_short")


def main() -> None:
    load_dotenv()  # Local .env load karega; GitHub Actions mein secrets apne aap milenge
    WORK_DIR.mkdir(exist_ok=True)

    niche = os.environ.get("NICHE", "AI tools and tech facts")
    language = os.environ.get("SHORT_LANGUAGE", "Hinglish")
    voice = os.environ.get("TTS_VOICE", "hi-IN-MadhurNeural")

    # 1. Database ready karein
    conn = init_db()

    # 2. Purane videos (48+ ghante purane) ka analytics sync karein
    try:
        sync_48h_analytics()
    except Exception as exc:
        # Analytics fail hone par bhi daily video banana band nahi hona chahiye
        print(f"[Warn] Analytics sync skip kiya gaya: {exc}")

    # 3. DB se ab tak ke top-performing hooks nikalein
    top_hooks_block = format_hooks_for_prompt(get_top_performing_hooks(conn, limit=5))

    # 4. Naya viral topic dhundhein
    viral = find_viral_topic(niche=niche, conn=conn)

    # 5. Purane winning hooks ke saath naya script likhwayein
    script = generate_reviewed_script(
        reference_topic=viral["title"],
        language=language,
        winning_hooks_context=top_hooks_block,
        research_brief=viral.get("research_brief", "")
    )

    # 6. Voiceover + Pexels Portrait clips + FFmpeg 9:16 video banayein
    raw_mp4 = render_base_short(script=script, work_dir=WORK_DIR, voice=voice)

    # 7. Word-by-word yellow highlighted captions burn karein
    captioned_mp4 = WORK_DIR / "final_short_captioned.mp4"
    fonts_dir = Path("assets/fonts") if Path("assets/fonts").exists() else None
    font_name = "Montserrat ExtraBold" if fonts_dir else "DejaVu Sans"

    add_hormozi_captions(
        input_video=raw_mp4,
        output_video=captioned_mp4,
        work_dir=WORK_DIR,
        model_size="small",
        language=None,  # Auto-detect (Hinglish/English ke liye sahi rehta hai)
        fonts_dir=fonts_dir,
        style=CaptionStyle(font_name=font_name),
    )

    # 8. Automated QA check (3 frames Gemini Vision se check honge)
    passed, qa_reason = run_automated_qa(captioned_mp4, script, work_dir=WORK_DIR)
    if not passed:
        raise RuntimeError(f"Automated QA ne video reject kiya: {qa_reason}")

    # 9. Metadata save + Telegram par preview bhejein
    (WORK_DIR / "metadata.json").write_text(script.model_dump_json(indent=2), encoding="utf-8")
    send_telegram_preview(captioned_mp4, script, qa_reason)

    # 10. Database mein topic aur pehla opening hook save karein
    opening_hook = script.scenes[0].narration if script.scenes else ""
    save_topic(
        conn=conn,
        source_video_id=viral["video_id"],
        source_title=viral["title"],
        generated_title=script.title,
        views=viral["views"],
        status="PENDING_APPROVAL",
        hook_text=opening_hook,
    )
    print("[Done] Short ban kar ready hai. Telegram par dekhein aur GitHub Actions mein Approve karein.")


if __name__ == "__main__":
    main()