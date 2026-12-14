---
title: KinVoice · 亲语
emoji: 🎙️
colorFrom: red
colorTo: yellow
sdk: docker
app_port: 7860
pinned: false
---

# KinVoice · 亲语

Bilingual (English + Mandarin) **Voice Memory, Personal Biographer & Relationship-Aware Virtual Twin** web app (PWA).

## Core Features

- **Asymmetric Relationship Graph & Hard DB ACLs**: Each user independently labels connections (`family`, `close_friend`, `friend`, `colleague`). Virtual Twin replies filter memories strictly at the database query layer (SQLite `json_each` or Firestore `array_contains`) based on how the **memory owner** classifies the caller.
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

Open `http://localhost:8000`. By default, KinVoice uses local SQLite (`data/voice_memory_twin.db`) and the Zero-Key Local Bilingual AI engine. Optionally set `GEMINI_API_KEY` for `gemini-2.5-flash` responses.

## Free Permanent Cloud Deployment (Hugging Face Spaces + Firebase Firestore)

This combination is **\$0/month (no credit card required)**, gives **16 GB RAM** for bilingual voice STT, and stores all memories permanently in **Firebase Cloud Firestore**:

1. **Create a Firebase Project (Free Spark Plan)**:
   - Go to [console.firebase.google.com](https://console.firebase.google.com) -> Create project -> **Build -> Firestore Database -> Create database** (Production or Test mode).
   - Go to **Project Settings -> Service Accounts -> Generate new private key** and copy the JSON contents.
2. **Create a Hugging Face Docker Space**:
   - Go to [huggingface.co/new-space](https://huggingface.co/new-space) -> choose **Docker** SDK (Blank) -> Create Space.
   - Push this repository to your Space (the included `Dockerfile` already exposes port `7860`).
3. **Add Space Secret**:
   - In your Space **Settings -> Variables and secrets**, add a **Secret** named `FIREBASE_SERVICE_ACCOUNT_JSON` with the Firebase Service Account JSON.
   - *(Optional)* Add `GEMINI_API_KEY` for Gemini Flash dialogue.
4. **Install on iPhone**:
   - Open `https://<your-hf-username>-kinvoice.hf.space` in **Safari** on your iPhone -> tap **Share (`↑`) -> Add to Home Screen** -> open from Home Screen -> tap **Enable Browser Push**.

## Run Tests

```bash
pytest -v tests/test_scenarios.py
```
