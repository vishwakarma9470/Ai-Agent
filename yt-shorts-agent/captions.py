from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from faster_whisper import WhisperModel


@dataclass(frozen=True)
class WordTiming:
    text: str
    start: float
    end: float


@dataclass(frozen=True)
class CaptionStyle:
    # Video resolution (9:16 YouTube Shorts)
    play_res_x: int = 1080
    play_res_y: int = 1920

    # Typography (use a bold sans-serif installed locally or in fonts_dir)
    font_name: str = "Montserrat ExtraBold"
    font_size: int = 84
    uppercase: bool = True

    # ASS color format is &HAABBGGRR (Alpha, Blue, Green, Red)
    base_color: str = "&H00FFFFFF"       # Crisp white
    highlight_color: str = "&H0000EAFF"  # Hormozi yellow (RGB #FFEA00 -> BGR 00EAFF)
    outline_color: str = "&H00000000"    # Solid black stroke
    shadow_color: str = "&H80000000"     # 50% opaque black drop shadow

    outline_width: int = 9
    shadow_depth: int = 4

    # YouTube Shorts safe zone (Alignment 2 = bottom-center)
    alignment: int = 2
    margin_l: int = 100
    margin_r: int = 180   # Extra right padding to clear Shorts action icons
    margin_v: int = 560   # Lifts captions above title/handle/progress bar

    # Phrase grouping limits
    max_words_per_chunk: int = 3
    max_chars_per_chunk: int = 16
    max_pause_gap_sec: float = 0.45
    pop_in_animation: bool = True


def _format_ass_time(seconds: float) -> str:
    """Format seconds as H:MM:SS.cc with safe centisecond carry-over."""
    total_cs = max(0, round(seconds * 100))
    cs = total_cs % 100
    total_sec = total_cs // 100
    sec = total_sec % 60
    total_min = total_sec // 60
    minutes = total_min % 60
    hours = total_min // 60
    return f"{hours}:{minutes:02d}:{sec:02d}.{cs:02d}"


def _escape_ass_text(text: str) -> str:
    """Escape characters that libass interprets as override tags."""
    return (
        text.replace("\\", r"\\")
        .replace("{", r"\{")
        .replace("}", r"\}")
        .strip()
    )


def _escape_ffmpeg_filter_path(path: Path) -> str:
    """Escape file paths for FFmpeg's libass filter across Linux, macOS, and Windows."""
    posix_path = path.resolve().as_posix()
    for char in (":", "'", "[", "]", ",", ";", " "):
        posix_path = posix_path.replace(char, f"\\{char}")
    return posix_path


def transcribe_words(
    media_path: Path,
    model_size: str = "small",
    language: str | None = None,
    device: str = "cpu",
    compute_type: str = "int8",
) -> list[WordTiming]:
    """
    Run faster-whisper with VAD filtering to extract clean word-level timestamps.
    Set language="en" for English, "hi" for Hindi, or None for auto-detection.
    """
    model = WhisperModel(model_size, device=device, compute_type=compute_type)
    segments, _info = model.transcribe(
        str(media_path),
        language=language,
        word_timestamps=True,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 250},
    )

    words: list[WordTiming] = []
    for segment in segments:
        if not segment.words:
            continue
        for w in segment.words:
            token = w.word.strip()
            if not token:
                continue
            start = max(0.0, float(w.start))
            end = max(start + 0.04, float(w.end))
            words.append(WordTiming(text=token, start=start, end=end))

    return words


def group_words_into_chunks(
    words: Iterable[WordTiming],
    style: CaptionStyle,
) -> list[list[WordTiming]]:
    """Split words into punchy 2-4 word phrases based on length, pauses, and punctuation."""
    chunks: list[list[WordTiming]] = []
    current: list[WordTiming] = []
    sentence_enders = (".", "!", "?", "।")

    for word in words:
        if not current:
            current.append(word)
            continue

        prev = current[-1]
        gap = word.start - prev.end
        candidate_len = sum(len(w.text) for w in current) + len(current) + len(word.text)

        should_split = (
            len(current) >= style.max_words_per_chunk
            or candidate_len > style.max_chars_per_chunk
            or gap > style.max_pause_gap_sec
            or prev.text.endswith(sentence_enders)
        )

        if should_split:
            chunks.append(current)
            current = [word]
        else:
            current.append(word)

    if current:
        chunks.append(current)

    return chunks


def build_hormozi_ass(
    words: list[WordTiming],
    out_ass_path: Path,
    style: CaptionStyle = CaptionStyle(),
) -> Path:
    """
    Generate an ASS subtitle file with phrase pop-in and zero-jitter word-by-word highlighting.
    Uses one Dialogue event per active word to avoid horizontal text jumping during highlight.
    """
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {style.play_res_x}
PlayResY: {style.play_res_y}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Hormozi,{style.font_name},{style.font_size},{style.base_color},{style.highlight_color},{style.outline_color},{style.shadow_color},-1,0,0,0,100,100,0,0,1,{style.outline_width},{style.shadow_depth},{style.alignment},{style.margin_l},{style.margin_r},{style.margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    chunks = group_words_into_chunks(words, style)
    dialogue_lines: list[str] = []

    for chunk in chunks:
        formatted_tokens = [
            _escape_ass_text(w.text.upper() if style.uppercase else w.text)
            for w in chunk
        ]

        for active_idx, active_word in enumerate(chunk):
            start_t = active_word.start
            # Hold active highlight cleanly until the next word starts (prevents frame flicker)
            if active_idx < len(chunk) - 1:
                next_start = chunk[active_idx + 1].start
                end_t = next_start if (next_start - active_word.end) <= 0.35 else active_word.end
            else:
                end_t = active_word.end

            if end_t <= start_t:
                end_t = start_t + 0.05

            # Apply a subtle 110ms pop-in only when the new phrase first appears
            chunk_prefix = (
                r"{\fscx92\fscy92\t(0,65,\fscx106\fscy106)\t(65,120,\fscx100\fscy100)}"
                if (style.pop_in_animation and active_idx == 0)
                else ""
            )

            rendered_words = []
            for idx, token in enumerate(formatted_tokens):
                if idx == active_idx:
                    rendered_words.append(f"{{\\c{style.highlight_color}&}}{token}{{\\r}}")
                else:
                    rendered_words.append(token)

            line_text = f"{chunk_prefix}{' '.join(rendered_words)}"
            dialogue_lines.append(
                f"Dialogue: 0,{_format_ass_time(start_t)},{_format_ass_time(end_t)},"
                f"Hormozi,,0,0,0,,{line_text}"
            )

    out_ass_path.write_text(header + "\n".join(dialogue_lines) + "\n", encoding="utf-8")
    return out_ass_path


def burn_ass_subtitles(
    input_video: Path,
    ass_path: Path,
    output_video: Path,
    fonts_dir: Path | None = None,
    crf: int = 20,
) -> Path:
    """Burn ASS subtitles into a 1080x1920 video while stream-copying the normalized audio."""
    ass_escaped = _escape_ffmpeg_filter_path(ass_path)
    vf_filter = f"ass={ass_escaped}"
    if fonts_dir is not None:
        fonts_escaped = _escape_ffmpeg_filter_path(fonts_dir)
        vf_filter += f":fontsdir={fonts_escaped}"

    cmd = [
        "ffmpeg", "-y",
        "-i", str(input_video),
        "-vf", vf_filter,
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", str(crf),
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        "-movflags", "+faststart",
        str(output_video),
    ]
    subprocess.run(cmd, check=True)
    return output_video


def add_hormozi_captions(
    input_video: Path,
    output_video: Path,
    work_dir: Path | None = None,
    model_size: str = "small",
    language: str | None = None,
    style: CaptionStyle = CaptionStyle(),
    fonts_dir: Path | None = None,
) -> Path:
    """End-to-end helper: transcribe -> build ASS -> burn into 1080x1920 video."""
    target_dir = work_dir or output_video.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    ass_path = target_dir / f"{input_video.stem}_hormozi.ass"

    words = transcribe_words(
        media_path=input_video,
        model_size=model_size,
        language=language,
    )
    if not words:
        raise RuntimeError(f"No speech detected in {input_video}; skipping caption burn-in.")

    build_hormozi_ass(words=words, out_ass_path=ass_path, style=style)
    return burn_ass_subtitles(
        input_video=input_video,
        ass_path=ass_path,
        output_video=output_video,
        fonts_dir=fonts_dir,
    )


if __name__ == "__main__":
    # Standalone quick test
    add_hormozi_captions(
        input_video=Path("build_short/final_short.mp4"),
        output_video=Path("build_short/final_short_captioned.mp4"),
        model_size="small",
        language=None,  # Auto-detect; set "en" or "hi" to lock language
        fonts_dir=Path("assets/fonts") if Path("assets/fonts").exists() else None,
    )