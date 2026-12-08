# Autonomous YouTube Shorts AI Agent (`yt-shorts-agent`)

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Gemini](https://img.shields.io/badge/LLM-Google%20Gemini-4285F4?logo=google&logoColor=white)
![Cloudflare AI](https://img.shields.io/badge/Visuals-Cloudflare%20FLUX.1-F38020?logo=cloudflare&logoColor=white)
![FFmpeg](https://img.shields.io/badge/Rendering-FFmpeg%20%2B%20libass-007808?logo=ffmpeg&logoColor=white)
![GitHub Actions](https://img.shields.io/badge/CI%2FCD-GitHub%20Actions-2088FF?logo=githubactions&logoColor=white)
![Budget](https://img.shields.io/badge/Infra%20Cost-Zero--Budget%20Free%20Tier-16A34A)

An end-to-end, production-oriented AI agent pipeline that researches trending tech topics, writes and critiques high-retention Hinglish/English scripts, generates commercial visuals and voiceovers, burns word-level animated captions, runs automated vision QA, and publishes YouTube Shorts on a daily schedule with a **human-in-the-loop Telegram + GitHub approval gate**.

Designed to run entirely on free-tier APIs and GitHub Actions compute.

---

## System Architecture

```mermaid
flowchart TD
    A[GitHub Actions Cron / Manual Trigger] --> B[48h Analytics Feedback Sync<br/>YouTube Analytics + SQLite]
    B --> C[Hybrid Research Engine<br/>YouTube Data API v3 + Google News RSS]
    C --> D[Writer-Critic Agent Loop<br/>Gemini 2.5 Flash + Fallback Retry]
    D -->|Score < 8 / Revise| D
    D -->|Approved Script JSON| E[Media Synthesis Engine<br/>edge-tts + Cloudflare FLUX / Unsplash / Wikimedia]
    E --> F[FFmpeg 9:16 Video Assembly<br/>Ken Burns Motion + Loudnorm + Clean Concat]
    F --> G[Word-Level Captioning<br/>faster-whisper + ASS Subtitle Burn-in]
    G --> H[Automated Vision QA<br/>Duration Check + 3-Keyframe Gemini Inspection]
    H --> I[Telegram Bot Preview<br/>Video + Title + QA Summary]
    I --> J{Human Approval Gate<br/>GitHub Environment: youtube-publish}
    J -->|Approved| K[YouTube Data API v3 Upload<br/>Scheduled / Private / Public + SQLite Log]
    J -->|Rejected| L[Discard Build]
```

---

## Key Engineering Highlights

- **Hybrid Grounded Research (`research.py`)**: Ranks trending Shorts by views-per-hour (VPH) via YouTube Data API v3, filters out engagement-bait and non-target regional languages, deduplicates against SQLite (`pipeline.db`), and enriches the topic with live 3-day tech headlines from Google News RSS.
- **Multi-Agent Writer–Critic Loop (`script_agent.py`)**: Enforces structured Pydantic outputs, iterative quality scoring (threshold `>= 8/10`), exponential backoff with automatic model fallback (`gemini-2.5-flash` -> `gemini-3.5-flash-lite`), and Devanagari-script Hindi narration for accurate neural TTS pronunciation.
- **Resilient Tiered Visual Pipeline (`media_engine.py`)**: Generates bright, text-free editorial visuals via Cloudflare Workers AI (`@cf/black-forest-labs/flux-1-schnell`), with automatic fallback to Unsplash API and Wikimedia Commons.
- **Broadcast-Clean FFmpeg Assembly (`media_engine.py`)**: Applies alternating Ken Burns zoom motion (`1080x1920 @ 30fps`), `-14 LUFS` loudness normalization, per-scene audio padding (`180ms`), and `filter_complex` concatenation to prevent end-of-scene audio truncation and DTS drift. Supports optional background music mixing (`assets/music/bg.mp3`).
- **Hormozi-Style Animated Captions (`captions.py`)**: Extracts word-level timestamps locally using `faster-whisper` and burns high-contrast ASS subtitles via FFmpeg (`libass`).
- **Automated Vision QA + Human-in-the-Loop Gate (`qa_notify.py`, `daily_shorts.yml`)**: Samples 3 keyframes (15%, 50%, 85%) for automated Gemini Vision validation, delivers the rendered Short to Telegram for human preview, and pauses deployment until manually approved in GitHub Environments.
- **Closed-Loop Retention Optimization (`analytics_loop.py`, `db.py`)**: Syncs post-publish metrics after 48 hours and injects top-performing hooks back into future scriptwriter prompts.

---

## Tech Stack

| Layer | Technology | Purpose | Tier |
| :--- | :--- | :--- | :--- |
| **Orchestration** | Python 3.11+ | Modular pipeline execution & state management | Open Source |
| **Reasoning & QA** | Google Gemini API (`google-genai`) | Writer–Critic scripting & 3-frame Vision QA | Free Tier |
| **Topic Discovery** | YouTube Data API v3 + Google News RSS | Viral VPH discovery + live tech news context | Free Tier |
| **Voiceover (TTS)** | `edge-tts` (`hi-IN-MadhurNeural`) | Natural Indian Hindi/Hinglish neural voice | Free |
| **Visuals** | Cloudflare Workers AI (`FLUX.1 Schnell`) | Custom per-scene visuals (fallback: Unsplash / Wikimedia) | Free Tier (10k neurons/day) |
| **Video Engine** | FFmpeg (`libx264`, `libass`) | 9:16 framing, Ken Burns motion, audio mastering, ASS burn-in | Open Source |
| **Transcription** | `faster-whisper` (`av<19`) | Local word-level timestamp alignment | Open Source |
| **Persistence** | SQLite (`pipeline.db`) | Deduplication, upload logs, analytics history | Built-in |
| **Review & Ops** | Telegram Bot API + GitHub Actions | Preview delivery, scheduling, manual approval gate | Free Tier |

---

## Project Structure

```text
yt-shorts-agent/
├── .github/
│   └── workflows/
│       └── daily_shorts.yml      # Scheduled build, QA, manual approval & upload workflow
├── assets/
│   ├── fonts/                    # Optional custom TTF fonts for ASS captions
│   └── music/
│       └── bg.mp3                # Optional royalty-free background track (auto-mixed)
├── main.py                       # Master pipeline entrypoint
├── research.py                   # YouTube VPH + Google News RSS research module
├── script_agent.py               # Gemini Writer-Critic loop with retry & fallback
├── media_engine.py               # edge-tts, FLUX/Unsplash/Wikimedia, FFmpeg assembly
├── captions.py                   # faster-whisper transcription + ASS subtitle renderer
├── qa_notify.py                  # Vision QA & Telegram Bot preview delivery
├── upload_short.py               # YouTube Data API v3 OAuth uploader & scheduler
├── analytics_loop.py             # 48-hour YouTube Analytics feedback sync
├── db.py                         # SQLite schema & state helpers
├── get_refresh_token.py          # One-time local OAuth 2.0 refresh token generator
├── requirements.txt              # Pinned Python dependencies
├── .env                          # Local secrets (gitignored)
└── .gitignore
```

---

## Local Setup

### 1. Prerequisites

- **Python 3.11+**
- **FFmpeg with `libass` support** (required for burning `.ass` captions)

**macOS (Homebrew):**

```bash
brew install ffmpeg-full
echo 'export PATH="/opt/homebrew/opt/ffmpeg-full/bin:$PATH"' >> ~/.zshrc
export PATH="/opt/homebrew/opt/ffmpeg-full/bin:$PATH"

# Verify FFmpeg and libass support
ffmpeg -version | head -n 1 && ffmpeg -filters 2>/dev/null | grep " ass "
```

**Ubuntu / Debian:**

```bash
sudo apt-get update && sudo apt-get install -y ffmpeg
```

### 2. Clone & Install Dependencies

```bash
git clone https://github.com/vishwakarma9470/yt-shorts-agent.git
cd yt-shorts-agent

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

> **Note:** Keep `av>=11,<19` pinned in `requirements.txt` for compatibility with `faster-whisper`.

### 3. Configure Environment Variables

Create a `.env` file in the project root (never commit this file):

```env
# Required APIs
GEMINI_API_KEY=your_gemini_api_key
YOUTUBE_API_KEY=your_youtube_data_api_key
TELEGRAM_BOT_TOKEN=your_telegram_bot_token
TELEGRAM_CHAT_ID=your_numeric_telegram_chat_id

# YouTube OAuth 2.0 (generated via get_refresh_token.py)
YT_CLIENT_ID=your_oauth_client_id
YT_CLIENT_SECRET=your_oauth_client_secret
YT_REFRESH_TOKEN=your_oauth_refresh_token

# Recommended: Cinematic AI Visuals (Cloudflare Workers AI Free Tier)
CLOUDFLARE_ACCOUNT_ID=your_cloudflare_account_id
CLOUDFLARE_API_TOKEN=your_cloudflare_workers_ai_token

# Optional Configuration
UNSPLASH_ACCESS_KEY=
GEMINI_MODEL=gemini-2.5-flash
GEMINI_FALLBACK_MODEL=gemini-3.5-flash-lite
NICHE=AI tools and tech facts
SHORT_LANGUAGE=Hinglish
YT_SYNTHETIC_MEDIA=true
```

### 4. Generate YouTube OAuth Refresh Token (One-Time)

1. In Google Cloud Console, enable **YouTube Data API v3**, **YouTube Analytics API**, and **YouTube Reporting API**.
2. Under **Google Auth Platform**, configure the consent screen (External), publish the app to **In production** (to avoid 7-day token expiration), and create a **Desktop app** OAuth client.
3. Download the credentials JSON, save it as `client_secret.json` in the project root (gitignored), and run:

```bash
python get_refresh_token.py
```

Copy the printed `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, and `YT_REFRESH_TOKEN` into `.env`.

### 5. Run & Verify Locally

```bash
# Generate a complete Short, run QA, and send Telegram preview
python main.py

# Review the final captioned output locally (macOS)
open build_short/final_short_captioned.mp4

# Test upload safely in private mode
python upload_short.py --privacy private --delay-hours 0
```

---

## Automated Cloud Deployment (GitHub Actions)

1. Push the repository to a **Private** GitHub repository (verify `.env`, `client_secret.json`, `build_short/`, and `pipeline.db` are ignored).
2. Add repository secrets under **Settings -> Secrets and variables -> Actions**:
   - `GEMINI_API_KEY`
   - `YOUTUBE_API_KEY`
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
   - `YT_CLIENT_ID`
   - `YT_CLIENT_SECRET`
   - `YT_REFRESH_TOKEN`
   - `CLOUDFLARE_ACCOUNT_ID`
   - `CLOUDFLARE_API_TOKEN`
3. Create the human-in-the-loop gate under **Settings -> Environments -> New environment**:
   - Name the environment **`youtube-publish`**.
   - Enable **Required reviewers** and add your GitHub username.
4. Trigger a manual test from **Actions -> Daily Free YouTube Shorts Agent -> Run workflow**. Review the video delivered to your Telegram bot, then click **Approve and deploy** in GitHub Actions to publish.

---

## Troubleshooting

| Issue | Likely Cause | Fix |
| :--- | :--- | :--- |
| `TypeError: open() got an unexpected keyword argument 'metadata_errors'` | PyAV `>=19` incompatibility with `faster-whisper` | Run `pip install "av<19"` and pin `av>=11,<19` in `requirements.txt`. |
| `No such filter: 'ass'` on macOS | Default Homebrew `ffmpeg` lacks `libass` | Install `brew install ffmpeg-full` and prepend `/opt/homebrew/opt/ffmpeg-full/bin` to `PATH`. |
| `Error 403: access_denied` during OAuth | App is in Testing mode without your Gmail listed | Add your Gmail under **Test users** or publish the OAuth app to **In production**. |
| `YT_REFRESH_TOKEN` expires after 7 days | OAuth app remains in Google Testing mode | Complete Branding URLs in Google Auth Platform, click **Publish app**, and regenerate the token. |
| `503 UNAVAILABLE` from Gemini | Temporary traffic spike on primary model | Handled automatically via exponential backoff and fallback to `GEMINI_FALLBACK_MODEL`. |

---

## Customization

- **Background Music**: Drop any royalty-free track at `assets/music/bg.mp3`. `media_engine.py` automatically detects and mixes it softly beneath the voiceover.
- **Voice Persona**: Switch `voice` in `media_engine.py` / `main.py` between `hi-IN-MadhurNeural` (male) and `hi-IN-SwaraNeural` (female), or any supported `edge-tts` voice.
- **Niche & Language**: Update `NICHE` and `SHORT_LANGUAGE` in `.env` or `.github/workflows/daily_shorts.yml`.

---

## Compliance & Responsible Automation

- Uses YouTube's official Data & Analytics APIs with explicit human review before public publishing.
- Supports YouTube's altered/synthetic media disclosure flag (`YT_SYNTHETIC_MEDIA=true`) when AI-generated visuals are used.

---

## Author

Built by **Manish Vishwakarma** ([meurix.ai](https://meurix.ai) | [@vishwakarma9470](https://github.com/vishwakarma9470))

## License

This project is licensed under the MIT License.
