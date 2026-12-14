"""Free bilingual (English + Mandarin) Voice Engine:
1. Converts browser recordings to 16kHz mono WAV (ready for open-source zero-shot cloners).
2. Extracts acoustic pitch (F0) & speaking tempo via numpy autocorrelation.
3. Synthesizes bilingual EN+ZH speech via edge-tts Multilingual Neural voices tuned to user's pitch/rate
   (with an optional drop-in adapter for local Qwen3-TTS / CosyVoice2 zero-shot cloning on Mac/GPU).
4. Transcribes bilingual EN+ZH speech locally via faster-whisper (int8 CPU).
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import wave
from pathlib import Path
from typing import Any

import numpy as np

from . import db

VOICE_BACKEND = os.environ.get("VMT_VOICE_BACKEND", "edge_neural")
_EDGE_TTS_UNREACHABLE = False

# Bilingual neural voices capable of speaking both Mandarin and English naturally
BILINGUAL_VOICE_CATALOG = [
    {
        "id": "zh-CN-XiaoxiaoMultilingualNeural",
        "label": "Xiaoxiao Multilingual (Warm Female · ZH + EN)",
        "gender": "female",
        "base_pitch_hz": 215.0,
    },
    {
        "id": "en-US-AvaMultilingualNeural",
        "label": "Ava Multilingual (Clear Bilingual Female · EN + ZH)",
        "gender": "female",
        "base_pitch_hz": 195.0,
    },
    {
        "id": "en-US-EmmaMultilingualNeural",
        "label": "Emma Multilingual (Crisp Colleague Female · EN + ZH)",
        "gender": "female",
        "base_pitch_hz": 182.0,
    },
    {
        "id": "en-US-AndrewMultilingualNeural",
        "label": "Andrew Multilingual (Warm Adult Male · EN + ZH)",
        "gender": "male",
        "base_pitch_hz": 122.0,
    },
    {
        "id": "zh-CN-YunjianNeural",
        "label": "Yunjian Neural (Mature Fatherly Male · ZH + EN)",
        "gender": "male",
        "base_pitch_hz": 108.0,
    },
    {
        "id": "zh-CN-YunxiNeural",
        "label": "Yunxi Neural (Young Energetic Male · ZH + EN)",
        "gender": "male",
        "base_pitch_hz": 138.0,
    },
]

_WHISPER_MODEL: Any = None


def convert_to_16k_wav(input_bytes: bytes, input_ext: str, output_wav_path: Path) -> Path:
    """Convert arbitrary browser MediaRecorder audio (webm/ogg/mp4/wav) into 16kHz mono PCM WAV."""
    db.ensure_dirs()
    output_wav_path.parent.mkdir(parents=True, exist_ok=True)
    raw_tmp = output_wav_path.with_suffix(f".raw{input_ext if input_ext.startswith('.') else '.' + input_ext}")
    raw_tmp.write_bytes(input_bytes)
    try:
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(raw_tmp),
            "-ac",
            "1",
            "-ar",
            "16000",
            "-sample_fmt",
            "s16",
            str(output_wav_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg conversion failed: {proc.stderr[-300:]}")
        return output_wav_path
    finally:
        if raw_tmp.exists():
            raw_tmp.unlink(missing_ok=True)


def analyze_wav_acoustics(wav_path: Path, gender_hint: str = "auto") -> dict[str, Any]:
    """Estimate speaker fundamental pitch (F0 in Hz) and speaking tempo from 16kHz mono WAV."""
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        n_frames = wf.getnframes()
        pcm = wf.readframes(n_frames)

    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    duration_sec = max(len(samples) / float(sr), 0.1)

    frame_len = int(0.032 * sr)  # 32 ms
    hop_len = int(0.016 * sr)
    min_lag = int(sr / 320.0)  # 320 Hz upper F0 bound
    max_lag = int(sr / 75.0)   # 75 Hz lower F0 bound

    f0_estimates: list[float] = []
    voiced_frames = 0
    total_frames = 0

    for start in range(0, max(len(samples) - frame_len, 1), hop_len):
        frame = samples[start : start + frame_len]
        if len(frame) < frame_len:
            break
        total_frames += 1
        rms = float(np.sqrt(np.mean(frame * frame)))
        if rms < 0.018:
            continue
        voiced_frames += 1
        centered = frame - float(np.mean(frame))
        corr = np.correlate(centered, centered, mode="full")[frame_len - 1 :]
        if corr[0] <= 1e-7 or len(corr) <= max_lag:
            continue
        window = corr[min_lag:max_lag]
        peak_idx = int(np.argmax(window)) + min_lag
        clarity = float(corr[peak_idx] / corr[0])
        if clarity > 0.32:
            f0_estimates.append(float(sr / peak_idx))

    if f0_estimates:
        median_pitch = float(np.median(f0_estimates))
    else:
        median_pitch = 195.0 if gender_hint == "female" else 125.0

    voiced_ratio = voiced_frames / float(max(total_frames, 1))
    speaking_rate = round(float(np.clip(0.90 + voiced_ratio * 0.25, 0.88, 1.12)), 2)

    inferred_gender = gender_hint if gender_hint in ("female", "male") else (
        "female" if median_pitch >= 162.0 else "male"
    )
    matched = match_bilingual_voice(median_pitch, inferred_gender)
    return {
        "duration_sec": round(duration_sec, 2),
        "pitch_hz": round(median_pitch, 1),
        "speaking_rate": speaking_rate,
        "gender_hint": inferred_gender,
        **matched,
    }


def match_bilingual_voice(
    pitch_hz: float,
    gender_hint: str,
    preferred_voice_id: str | None = None,
) -> dict[str, str]:
    candidates = [v for v in BILINGUAL_VOICE_CATALOG if v["gender"] == gender_hint] or BILINGUAL_VOICE_CATALOG
    if preferred_voice_id:
        chosen = next((v for v in BILINGUAL_VOICE_CATALOG if v["id"] == preferred_voice_id), None)
    else:
        chosen = None
    if chosen is None:
        chosen = min(candidates, key=lambda v: abs(v["base_pitch_hz"] - pitch_hz))

    delta_hz = int(np.clip(round((pitch_hz - chosen["base_pitch_hz"]) * 0.35), -18, 18))
    pitch_adjust = f"{delta_hz:+d}Hz"
    return {
        "matched_neural_voice": chosen["id"],
        "pitch_adjust": pitch_adjust,
    }


def enroll_user_voice_bytes(
    user_id: str,
    audio_bytes: bytes,
    ext: str = ".webm",
    gender_hint: str = "auto",
    preferred_voice_id: str | None = None,
) -> dict[str, Any]:
    db.ensure_dirs()
    out_wav = db.VOICE_SAMPLES_DIR / f"{user_id}.wav"
    convert_to_16k_wav(audio_bytes, ext, out_wav)
    profile = analyze_wav_acoustics(out_wav, gender_hint=gender_hint)
    if preferred_voice_id:
        override = match_bilingual_voice(profile["pitch_hz"], profile["gender_hint"], preferred_voice_id)
        profile.update(override)
    rate_pct = int(np.clip(round((profile["speaking_rate"] - 1.0) * 100), -15, 15))
    profile["rate_adjust"] = f"{rate_pct:+d}%"
    profile["sample_wav_path"] = str(out_wav)
    return profile


def transcribe_audio_bytes(audio_bytes: bytes, ext: str = ".webm", lang_hint: str | None = None) -> dict[str, Any]:
    """Transcribe English, Mandarin, or mixed speech locally on CPU via faster-whisper."""
    global _WHISPER_MODEL
    db.ensure_dirs()
    tmp_wav = db.TTS_CACHE_DIR / f"stt_tmp_{os.getpid()}.wav"
    try:
        convert_to_16k_wav(audio_bytes, ext, tmp_wav)
        if _WHISPER_MODEL is None:
            from faster_whisper import WhisperModel

            model_size = os.environ.get("VMT_WHISPER_SIZE", "base")
            _WHISPER_MODEL = WhisperModel(model_size, device="cpu", compute_type="int8")

        whisper_lang = lang_hint if lang_hint in ("en", "zh") else None
        segments, info = _WHISPER_MODEL.transcribe(
            str(tmp_wav),
            language=whisper_lang,
            beam_size=3,
            vad_filter=True,
            initial_prompt="Casual conversation in English and简体中文 Mandarin.",
        )
        text = " ".join(seg.text.strip() for seg in segments).strip()
        return {
            "text": text,
            "detected_language": getattr(info, "language", "bilingual"),
        }
    finally:
        tmp_wav.unlink(missing_ok=True)


async def synthesize_twin_speech(
    text: str,
    user_profile: dict[str, Any],
) -> str | None:
    """Synthesize bilingual EN+ZH speech in the owner's enrolled voice profile.
    Returns `/api/audio/tts/<filename>` or None (triggering tuned Web Speech synthesis in browser)."""
    global _EDGE_TTS_UNREACHABLE
    clean_text = text.strip()
    if not clean_text:
        return None
    db.ensure_dirs()

    voice_id = user_profile.get("matched_neural_voice") or "zh-CN-XiaoxiaoMultilingualNeural"
    pitch_adj = user_profile.get("pitch_adjust") or "+0Hz"
    rate_adj = user_profile.get("rate_adjust") or "+0%"

    cache_key = hashlib.sha256(f"{VOICE_BACKEND}|{voice_id}|{pitch_adj}|{rate_adj}|{clean_text}".encode("utf-8")).hexdigest()[:20]

    if VOICE_BACKEND in ("qwen_tts", "cosyvoice") and user_profile.get("sample_wav_path"):
        cloned = await _try_local_zero_shot_clone(clean_text, user_profile, cache_key)
        if cloned:
            return cloned

    out_mp3 = db.TTS_CACHE_DIR / f"{cache_key}.mp3"
    if out_mp3.exists() and out_mp3.stat().st_size > 256:
        return f"/api/audio/tts/{out_mp3.name}"

    if _EDGE_TTS_UNREACHABLE:
        return None

    try:
        import asyncio
        import edge_tts

        communicate = edge_tts.Communicate(
            text=clean_text,
            voice=voice_id,
            pitch=pitch_adj,
            rate=rate_adj,
        )
        await asyncio.wait_for(communicate.save(str(out_mp3)), timeout=2.2)
        if out_mp3.exists() and out_mp3.stat().st_size > 256:
            return f"/api/audio/tts/{out_mp3.name}"
    except Exception:
        _EDGE_TTS_UNREACHABLE = True
        out_mp3.unlink(missing_ok=True)
    return None


async def _try_local_zero_shot_clone(
    text: str,
    user_profile: dict[str, Any],
    cache_key: str,
) -> str | None:
    """Drop-in local zero-shot voice cloning adapter when running on a host with `qwen_tts` installed."""
    out_wav = db.TTS_CACHE_DIR / f"{cache_key}.wav"
    if out_wav.exists() and out_wav.stat().st_size > 256:
        return f"/api/audio/tts/{out_wav.name}"
    try:
        import qwen_tts  # type: ignore[import-not-found]

        cloner = qwen_tts.QwenTTS.from_pretrained("Qwen/Qwen3-TTS-0.6B-Base")
        cloner.synthesize_to_file(
            text=text,
            prompt_speech=user_profile["sample_wav_path"],
            prompt_text=user_profile.get("enrollment_phrase", ""),
            output_path=str(out_wav),
        )
        if out_wav.exists():
            return f"/api/audio/tts/{out_wav.name}"
    except Exception:
        return None
    return None
