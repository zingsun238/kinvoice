# KinVoice · 亲语

Bilingual (English + Mandarin) **Voice Memory, Personal Biographer & Relationship-Aware Virtual Twin** web app (PWA).

## Core Features

- **Asymmetric Relationship Graph & Hard SQL ACLs**: Each user independently labels connections (`family`, `close_friend`, `friend`, `colleague`). Virtual Twin replies filter memories strictly at the SQLite query layer based on how the **memory owner** classifies the caller.
- **Personal Biographer Daily Check-In + Live Local News**: Weaves live city/regional/country headlines (English & Mandarin), memory follow-up probes, and life chapters into creative daily prompts—plus timezone-aware relative date resolution (`today`, `yesterday`, `Friday`, `昨天`, `周五`).
- **AI Auto-Categorization & "Tell / Don't Tell" Rules**: Automatically assigns relationship tiers and enforces user-written group rules in English and Mandarin.
- **24/7 Unanswered Question Loopback & Push Reminders**: When a peer asks a question not yet in memory, it queues into the owner's next Daily Check-In and dispatches a signed 1-tap magic deep-link notification (`/?magic=...`) via VAPID Web Push and live SSE.
- **Free Bilingual Voice Pipeline**: `faster-whisper` local STT, acoustic pitch/tempo profiling via `ffmpeg` + `numpy`, and `edge-tts` Multilingual Neural TTS (with browser Web Speech fallback).

## Run Locally

```bash
# Requires Python 3.11+ and ffmpeg
pip install -r requirements.txt
uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000`. Optionally set `GEMINI_API_KEY` for `gemini-2.5-flash` dialogue & extraction (runs in Zero-Key Local Bilingual mode by default).

## Deploy for iPhone & Multi-Device Access

Includes a ready-to-deploy `Dockerfile` (port `7860` by default, or `$PORT`) for **Hugging Face Spaces**, **Google Cloud Run**, or **Render**—providing an `https://` URL required by iOS Safari for microphone recording and Home-Screen PWA Web Push notifications.

## Run Tests

```bash
pytest -v tests/test_scenarios.py
```
