from __future__ import annotations

import os
import time
from typing import Any

from google import genai
from google.genai import types
from google.genai.errors import APIError
from pydantic import BaseModel, Field

RETRIABLE_CODES = {429, 500, 502, 503, 504}


class Scene(BaseModel):
    narration: str = Field(
        description=(
            "Short punchy spoken line (10-14 words, ~3.5-5 seconds). "
            "For Hinglish/Hindi TTS accuracy, write Hindi words in native Devanagari script "
            "and keep modern English tech terms clearly spelled."
        )
    )
    pexels_query: str = Field(
        description=(
            "Detailed 12-18 word English commercial photography prompt describing a bright, "
            "clean, visually striking subject matching the narration. "
            "MUST avoid screens with readable text, UI menus, logos, or dark silhouettes."
        )
    )
    on_screen_text: str = Field(description="Short 2-3 word English punchline.")


class ShortScript(BaseModel):
    title: str = Field(description="Curiosity-driven YouTube Shorts title under 70 characters in Hinglish/English.")
    description: str = Field(description="Crisp 2-line value summary with 3-5 relevant hashtags.")
    tags: list[str] = Field(description="8 to 12 searchable YouTube tags.")
    scenes: list[Scene] = Field(description="7 to 8 fast-paced scenes totaling 32-42 seconds.")


class CriticReview(BaseModel):
    score: int = Field(ge=1, le=10)
    passed: bool
    feedback: str


def call_gemini_with_fallback(
    client: genai.Client,
    contents: Any,
    config: types.GenerateContentConfig,
    primary_model: str,
    fallback_model: str = "gemini-3.5-flash-lite",
    retries_per_model: int = 3,
) -> Any:
    models_to_try = [primary_model]
    if fallback_model and fallback_model != primary_model:
        models_to_try.append(fallback_model)

    last_error: Exception | None = None

    for model_name in models_to_try:
        for attempt in range(1, retries_per_model + 1):
            try:
                return client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=config,
                )
            except APIError as exc:
                last_error = exc
                code = getattr(exc, "code", None)
                if code in RETRIABLE_CODES:
                    wait_sec = 5 * (2 ** (attempt - 1))
                    print(
                        f"[Gemini Retry] {model_name} returned {code} "
                        f"(attempt {attempt}/{retries_per_model}). Waiting {wait_sec}s..."
                    )
                    time.sleep(wait_sec)
                    continue
                if code == 404:
                    print(f"[Gemini Warn] Model '{model_name}' unavailable (404). Trying fallback...")
                    break
                raise
            except Exception as exc:
                last_error = exc
                wait_sec = 5 * attempt
                print(f"[Gemini Retry] Network error on {model_name}: {exc}. Waiting {wait_sec}s...")
                time.sleep(wait_sec)

        print(f"[Gemini Fallback] Switching from '{model_name}' to next model...")

    raise RuntimeError(f"All Gemini models failed after retries. Last error: {last_error}")


def generate_reviewed_script(
    reference_topic: str,
    language: str = "Hinglish",
    model_name: str | None = None,
    max_tries: int = 3,
    winning_hooks_context: str = "",
    research_brief: str = "",
) -> ShortScript:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip())
    primary_model = model_name or os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
    fallback_model = os.environ.get("GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite")

    feedback = ""
    best_script: ShortScript | None = None
    hooks_block = f"\n{winning_hooks_context}\n" if winning_hooks_context else ""
    brief_block = f"\nRESEARCH BRIEF (Ground your script in these real details):\n{research_brief}\n" if research_brief else ""

    for attempt in range(1, max_tries + 1):
        writer_prompt = (
            "You are the head scriptwriter for a top 1M+ subscriber Indian tech YouTube Shorts channel "
            "(clean, sharp, high-trust style like MKBHD + top Indian tech explainers).\n"
            f"Create an original 35-42 second Short based on this topic: '{reference_topic}'.\n"
            f"{brief_block}"
            f"{hooks_block}"
            "STRICT SCRIPTWRITING RULES:\n"
            "1. HOOK (Scene 1, max 12 words): Open with a bold, concrete fact, surprising number, or sharp insight. "
            "NEVER use clichés like 'Ruko zara', 'Hello friends', 'Kya aap jaante hain', or 'Comment mein batao'.\n"
            "2. NO FAKE VISUAL REFERENCES: NEVER say 'Ye photo dekho', 'Before and after dekho', or 'Screen par dekho' "
            "because the video uses generated B-roll visuals, not a live screen recording.\n"
            "3. REAL VALUE & DEPTH: Explain HOW it works or WHY it matters with concrete numbers, real names, or a real-world use case. Zero generic filler.\n"
            "4. TTS PRONUNCIATION RULE (CRITICAL): Because an Indian Hindi neural voice reads `narration`, "
            "write ALL Hindi words in proper Devanagari script and spell English tech terms naturally "
            "(avoid awkward acronyms with spaces; write natural conversational Indian Hindi+English). "
            "Do NOT use Telugu, Tamil, or any non-Hindi regional words.\n"
            "5. FAST PACING: Write 7 to 8 crisp scenes (each 10-14 words so every visual changes every 3.5-5 seconds). "
            "End with one smart thought-provoking line instead of begging 'Subscribe karna mat bhulna'.\n"
            "6. BRIGHT PRO VISUAL PROMPTS (`pexels_query`): Write a vivid 12-18 word English scene description per scene "
            "using bright, clean commercial studio or daylight photography (e.g., Apple product ad / MKBHD studio desk). "
            "NEVER ask for camera screens, phone displays with UI, text, numbers, or pitch-black silhouettes.\n"
            f"{'APPLY EDITOR FEEDBACK STRICTLY: ' + feedback if feedback else ''}"
        )

        try:
            writer_res = call_gemini_with_fallback(
                client=client,
                contents=writer_prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=ShortScript,
                ),
                primary_model=primary_model,
                fallback_model=fallback_model,
            )
            script = ShortScript.model_validate_json(writer_res.text)
            best_script = script
        except Exception as exc:
            if best_script is not None:
                print(f"[Script Warn] Writer attempt {attempt} failed ({exc}); using previous best script.")
                return best_script
            raise

        time.sleep(2)

        critic_prompt = (
            "You are a ruthless viral Shorts director reviewing this script.\n"
            f"{hooks_block}"
            "Reject (score < 8) if ANY of these happen:\n"
            "- Weak/cliché hook or begging 'subscribe/comment'.\n"
            "- Script says 'ye photo dekho' or refers to a before/after visual that won't exist.\n"
            "- Any scene narration is too long (>16 words) or lacks concrete technical substance.\n"
            "- Hindi words are written in Roman letters instead of Devanagari (causes bad TTS pronunciation).\n"
            "- Visual prompts ask for dark silhouettes, screens with text/UI, or generic 2-word phrases.\n"
            "Set passed=true ONLY if score >= 8.\n"
            f"Script JSON:\n{script.model_dump_json()}"
        )

        try:
            critic_res = call_gemini_with_fallback(
                client=client,
                contents=critic_prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=CriticReview,
                ),
                primary_model=primary_model,
                fallback_model=fallback_model,
            )
            review = CriticReview.model_validate_json(critic_res.text)
            print(f"[Script Critic {attempt}/{max_tries}] Score: {review.score}/10 | {review.feedback}")

            if review.passed:
                return script
            feedback = review.feedback
            time.sleep(2)
        except Exception as exc:
            print(f"[Script Warn] Critic call failed ({exc}); proceeding with latest script.")
            return best_script

    if best_script is None:
        raise RuntimeError("Script generation failed unexpectedly.")
    return best_script