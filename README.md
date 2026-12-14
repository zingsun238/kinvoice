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

## Free Permanent Cloud Deployment (Google Cloud Run + Firebase Firestore)

Runs in the **Always-Free** tier (\$0/month within Google Cloud's 2M requests + 360k GB-sec/month quota, billing card required on file) with **2 GB RAM** for `faster-whisper` bilingual STT and permanent **Firebase Cloud Firestore** storage:

1. **Enable Billing & Firestore in Your Firebase / Google Cloud Project**:
   - In [console.firebase.google.com](https://console.firebase.google.com), create your project and **Build -> Firestore Database -> Create database** (Production mode).
   - Ensure a billing account is linked to the same Google Cloud project at [console.cloud.google.com/run](https://console.cloud.google.com/run).
2. **Deploy Directly from GitHub (`zingsun238/kinvoice`)**:
   - Open [console.cloud.google.com/run](https://console.cloud.google.com/run) -> **Create Service** (or **Deploy container -> Service**).
   - Choose **Continuously deploy from a repository (Source)** -> click **Set up with Cloud Build** -> connect **`zingsun238/kinvoice`** (`main` branch, Build Type: **Dockerfile**).
   - Under **Container(s), Volumes, Networking, Security**:
     - **Container port**: `7860`
     - **Memory**: `2 GiB` (supports `faster-whisper` EN+ZH speech-to-text)
     - **Environment variables**: set `USE_FIRESTORE=1` (uses Cloud Run's built-in Application Default Credentials to talk to Firestore in the same project—no JSON key needed!), and optionally `GEMINI_API_KEY`.
   - Under **Authentication**: select **Allow unauthenticated invocations** (so your iPhone & family can open the URL).
   - Click **Create**.
3. **Install on iPhone**:
   - Open the generated `https://kinvoice-xxxx.run.app` URL in **Safari** on your iPhone -> tap **Share (`↑`) -> Add to Home Screen** -> open **KinVoice 亲语** from Home Screen -> tap **Enable Browser Push**.

## Run Tests

```bash
pytest -v tests/test_scenarios.py
```
