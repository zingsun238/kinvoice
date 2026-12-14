"""FastAPI application serving the Bilingual Voice Memory & Asymmetric Virtual Twin prototype."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import ai_engine, biographer, db, reminders, seed, voice_engine

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    db.ensure_dirs()
    seed.seed_if_empty()
    reminders.get_or_create_vapid_and_secret()
    scheduler_task = asyncio.create_task(reminders.reminder_scheduler_loop())
    try:
        yield
    finally:
        reminders.close_all_live_streams()
        scheduler_task.cancel()
        try:
            await scheduler_task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="KinVoice — Voice Memory & Virtual Twin",
    version="0.3.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------- Request Schemas ----------


class CreateUserPayload(BaseModel):
    display_name: str = Field(..., min_length=1, max_length=60)
    handle: str = Field(..., min_length=1, max_length=32)
    role_subtitle: str = "Local Timezone"
    location_area: str = "San Francisco, California, USA"
    timezone_str: str = "America/Los_Angeles"
    preferred_lang: str = "bilingual"
    gender_hint: str = "female"
    avatar_color: str = "#B85D3B"


class UpdateLocationPayload(BaseModel):
    location_area: str = Field(..., min_length=2, max_length=120)


class NextCheckinQuestionPayload(BaseModel):
    lens: str = "auto"
    selected_news_id: str | None = None
    refresh_news: bool = False


class VoiceCalibratePayload(BaseModel):
    enrollment_phrase: str = "Hi! 很高兴在这里注册我的声音分身。"
    gender_hint: str = "female"
    pitch_hz: float = 190.0
    speaking_rate: float = 1.0
    preferred_voice_id: str | None = None


class VoicePreviewPayload(BaseModel):
    text: str = Field(..., min_length=1, max_length=500)


class CheckinAnswerPayload(BaseModel):
    answer_text: str = Field(..., min_length=1, max_length=2000)
    linked_pending_question_id: str | None = None
    preferred_lens: str = "auto"


class ManualMemoryPayload(BaseModel):
    fact_summary: str = Field(..., min_length=1, max_length=1500)
    allowed_tiers: list[str] | None = None


class UpdateMemoryTiersPayload(BaseModel):
    allowed_tiers: list[str]


class GroupPolicyPayload(BaseModel):
    tell_notes: str = ""
    dont_tell_notes: str = ""
    tone_style: str = ""
    reapply_to_existing: bool = True


class ConnectionRequestPayload(BaseModel):
    addressee_id: str
    my_tier_for_peer: str = "friend"
    custom_note: str = ""


class ConnectionApprovePayload(BaseModel):
    my_tier_for_peer: str = "friend"
    custom_note: str = ""


class UpdateEdgePayload(BaseModel):
    my_tier_for_peer: str
    custom_note: str = ""


class TwinChatPayload(BaseModel):
    message_text: str = Field(..., min_length=1, max_length=1500)
    synthesize_audio: bool = True


# ---------- System & User Endpoints ----------


@app.get("/api/status")
def get_status() -> dict[str, Any]:
    return {
        "ok": True,
        "ai_engine": ai_engine.active_ai_mode(),
        "storage_backend": db.active_storage_backend(),
        "voice_backend": voice_engine.VOICE_BACKEND,
        "voice_catalog": voice_engine.BILINGUAL_VOICE_CATALOG,
        "biographer_lenses": biographer.LENS_CATALOG,
        "users": db.list_users(),
    }


@app.post("/api/demo/reset")
def reset_demo_state() -> dict[str, Any]:
    seed.seed_if_empty(force_reset=True)
    return {"ok": True, "users": db.list_users()}


@app.get("/api/users")
def api_list_users() -> dict[str, Any]:
    return {"users": db.list_users()}


@app.post("/api/users")
def api_create_user(payload: CreateUserPayload) -> dict[str, Any]:
    clean_handle = "".join(ch for ch in payload.handle.lower() if ch.isalnum() or ch == "_")
    if not clean_handle:
        raise HTTPException(status_code=400, detail="Handle must contain letters or numbers.")
    matched = voice_engine.match_bilingual_voice(
        195.0 if payload.gender_hint == "female" else 125.0,
        payload.gender_hint,
    )
    loc_area = payload.location_area.strip() or payload.role_subtitle.split("·")[0].strip() or "San Francisco, CA, USA"
    user = db.create_user(
        display_name=payload.display_name.strip(),
        handle=clean_handle,
        timezone_str=payload.timezone_str,
        preferred_lang=payload.preferred_lang,
        role_subtitle=payload.role_subtitle,
        location_area=loc_area,
        avatar_color=payload.avatar_color,
        gender_hint=payload.gender_hint,
        matched_voice=matched["matched_neural_voice"],
    )
    return {"user": user}


@app.patch("/api/users/{user_id}/location")
async def api_update_user_location(user_id: str, payload: UpdateLocationPayload) -> dict[str, Any]:
    try:
        updated = db.update_user_location(user_id, payload.location_area)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    news_topics = await biographer.fetch_area_news_topics(updated, force_refresh=True)
    return {"user": updated, "area_news_topics": news_topics}


# ---------- Voice Enrollment, STT & TTS Audio Endpoints ----------


@app.post("/api/users/{user_id}/voice/enroll-audio")
async def api_enroll_voice_audio(
    user_id: str,
    audio: UploadFile = File(...),
    enrollment_phrase: str = Form("Hi! 很高兴在这里注册我的声音。"),
    gender_hint: str = Form("auto"),
    preferred_voice_id: str = Form(""),
) -> dict[str, Any]:
    user = db.get_user(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    raw_bytes = await audio.read()
    if len(raw_bytes) < 200:
        raise HTTPException(status_code=400, detail="Recorded audio clip is empty or too short.")

    filename = audio.filename or "sample.webm"
    ext = Path(filename).suffix or ".webm"
    try:
        prof = voice_engine.enroll_user_voice_bytes(
            user_id=user_id,
            audio_bytes=raw_bytes,
            ext=ext,
            gender_hint=gender_hint,
            preferred_voice_id=preferred_voice_id.strip() or None,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not analyze audio sample: {exc}") from exc

    updated_user = db.save_voice_profile(
        user_id=user_id,
        sample_wav_path=prof["sample_wav_path"],
        enrollment_phrase=enrollment_phrase,
        pitch_hz=prof["pitch_hz"],
        speaking_rate=prof["speaking_rate"],
        gender_hint=prof["gender_hint"],
        matched_neural_voice=prof["matched_neural_voice"],
        pitch_adjust=prof["pitch_adjust"],
        rate_adjust=prof["rate_adjust"],
    )
    preview_text = f"Hi, I'm {updated_user['display_name']}! 我的双语声音分身已经准备好了，随时找我聊天吧。"
    preview_audio = await voice_engine.synthesize_twin_speech(preview_text, updated_user)
    return {
        "user": updated_user,
        "acoustic_analysis": prof,
        "preview_text": preview_text,
        "preview_audio_url": preview_audio,
    }


@app.post("/api/users/{user_id}/voice/calibrate")
async def api_calibrate_voice_profile(user_id: str, payload: VoiceCalibratePayload) -> dict[str, Any]:
    user = db.get_user(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    matched = voice_engine.match_bilingual_voice(
        payload.pitch_hz,
        payload.gender_hint,
        payload.preferred_voice_id,
    )
    rate_pct = int(round((payload.speaking_rate - 1.0) * 100))
    rate_adjust = f"{max(-15, min(15, rate_pct)):+d}%"
    updated_user = db.save_voice_profile(
        user_id=user_id,
        sample_wav_path=None,
        enrollment_phrase=payload.enrollment_phrase,
        pitch_hz=payload.pitch_hz,
        speaking_rate=payload.speaking_rate,
        gender_hint=payload.gender_hint,
        matched_neural_voice=matched["matched_neural_voice"],
        pitch_adjust=matched["pitch_adjust"],
        rate_adjust=rate_adjust,
    )
    preview_text = f"Hello, this is {updated_user['display_name']}'s virtual twin! 你好，这是我的双语语音效果。"
    preview_audio = await voice_engine.synthesize_twin_speech(preview_text, updated_user)
    return {
        "user": updated_user,
        "preview_text": preview_text,
        "preview_audio_url": preview_audio,
    }


@app.post("/api/users/{user_id}/voice/preview")
async def api_preview_user_voice(user_id: str, payload: VoicePreviewPayload) -> dict[str, Any]:
    user = db.get_user(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    audio_url = await voice_engine.synthesize_twin_speech(payload.text, user)
    return {"audio_url": audio_url, "text": payload.text}


@app.post("/api/stt")
async def api_speech_to_text(
    audio: UploadFile = File(...),
    lang_hint: str = Form(""),
) -> dict[str, Any]:
    raw_bytes = await audio.read()
    if len(raw_bytes) < 200:
        raise HTTPException(status_code=400, detail="Audio clip too short.")
    ext = Path(audio.filename or "clip.webm").suffix or ".webm"
    try:
        result = voice_engine.transcribe_audio_bytes(
            raw_bytes,
            ext=ext,
            lang_hint=lang_hint.strip() or None,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Transcription failed: {exc}") from exc
    return result


@app.get("/api/audio/tts/{filename}")
def serve_tts_audio(filename: str) -> FileResponse:
    safe_name = Path(filename).name
    fpath = db.TTS_CACHE_DIR / safe_name
    if not fpath.exists():
        raise HTTPException(status_code=404, detail="Audio file not found.")
    media = "audio/mpeg" if safe_name.endswith(".mp3") else "audio/wav"
    return FileResponse(str(fpath), media_type=media)


@app.get("/api/audio/sample/{user_id}")
def serve_enrolled_sample(user_id: str) -> FileResponse:
    safe_id = Path(user_id).name
    fpath = db.VOICE_SAMPLES_DIR / f"{safe_id}.wav"
    if not fpath.exists():
        raise HTTPException(status_code=404, detail="No recorded WAV sample for this user yet.")
    return FileResponse(str(fpath), media_type="audio/wav")


# ---------- Daily Check-In (Interviewer + Loopback Queue) ----------


@app.get("/api/users/{user_id}/checkin")
async def api_get_checkin_state(user_id: str) -> dict[str, Any]:
    user = db.get_user(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    turns = db.list_checkin_turns(user_id)
    pending = db.list_pending_questions_for_owner(user_id, status="PENDING")
    area_news = await biographer.fetch_area_news_topics(user)

    need_new_prompt = not turns or turns[-1]["role"] == "user"
    if not need_new_prompt and pending:
        last_q_id = turns[-1].get("linked_pending_question_id")
        if last_q_id != pending[0]["id"]:
            need_new_prompt = True

    if need_new_prompt:
        nxt = await biographer.generate_biographer_checkin_prompt(user, lens="auto")
        pq_id = nxt["pending_question"]["id"] if nxt["pending_question"] else None
        interviewer_voice = {"matched_neural_voice": "en-US-AvaMultilingualNeural", "pitch_adjust": "+0Hz", "rate_adjust": "+0%"}
        audio_url = await voice_engine.synthesize_twin_speech(nxt["prompt_text"], interviewer_voice)
        db.record_checkin_turn(
            user_id=user_id,
            role="interviewer",
            content_text=nxt["prompt_text"],
            linked_pending_question_id=pq_id,
            audio_url=audio_url,
            meta=nxt.get("meta"),
        )
        turns = db.list_checkin_turns(user_id)

    active_turn = turns[-1] if turns else None
    return {
        "turns": turns,
        "pending_questions": pending,
        "active_pending_question_id": active_turn.get("linked_pending_question_id") if active_turn else None,
        "area_news_topics": area_news,
        "location_area": user.get("location_area", ""),
    }


@app.post("/api/users/{user_id}/checkin/next-question")
async def api_next_checkin_question(
    user_id: str,
    payload: NextCheckinQuestionPayload | None = None,
) -> dict[str, Any]:
    user = db.get_user(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    req = payload or NextCheckinQuestionPayload()
    if req.refresh_news:
        await biographer.fetch_area_news_topics(user, force_refresh=True)

    nxt = await biographer.generate_biographer_checkin_prompt(
        user,
        lens=req.lens,
        selected_news_id=req.selected_news_id,
    )
    pq_id = nxt["pending_question"]["id"] if nxt["pending_question"] else None
    interviewer_voice = {"matched_neural_voice": "en-US-AvaMultilingualNeural", "pitch_adjust": "+0Hz", "rate_adjust": "+0%"}
    audio_url = await voice_engine.synthesize_twin_speech(nxt["prompt_text"], interviewer_voice)
    turn = db.record_checkin_turn(
        user_id=user_id,
        role="interviewer",
        content_text=nxt["prompt_text"],
        linked_pending_question_id=pq_id,
        audio_url=audio_url,
        meta=nxt.get("meta"),
    )
    return {
        "turn": turn,
        "pending_questions": db.list_pending_questions_for_owner(user_id, status="PENDING"),
        "area_news_topics": await biographer.fetch_area_news_topics(user),
    }


@app.post("/api/users/{user_id}/checkin/answer")
async def api_submit_checkin_answer(user_id: str, payload: CheckinAnswerPayload) -> dict[str, Any]:
    user = db.get_user(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    linked_pq: dict[str, Any] | None = None
    if payload.linked_pending_question_id:
        all_pqs = db.list_pending_questions_for_owner(user_id, status="PENDING")
        linked_pq = next((q for q in all_pqs if q["id"] == payload.linked_pending_question_id), None)

    extracted = await ai_engine.extract_and_store_checkin_memories(
        user=user,
        answer_text=payload.answer_text,
        linked_question=linked_pq,
    )
    mem_ids = [m["id"] for m in extracted]
    user_turn = db.record_checkin_turn(
        user_id=user_id,
        role="user",
        content_text=payload.answer_text,
        linked_pending_question_id=linked_pq["id"] if linked_pq else None,
        extracted_memory_ids=mem_ids,
    )

    # Prepare the next Biographer interview prompt
    nxt = await biographer.generate_biographer_checkin_prompt(user, lens=payload.preferred_lens)
    next_pq_id = nxt["pending_question"]["id"] if nxt["pending_question"] else None
    ack_prefix = (
        f"Noted for your biography ({len(extracted)} memo saved)! Next angle — "
        if user.get("preferred_lang") == "en"
        else f"已写进你的生活档案（新增 {len(extracted)} 条备忘）！接着聊聊："
    )
    next_text = f"{ack_prefix}{nxt['prompt_text']}"
    interviewer_voice = {"matched_neural_voice": "en-US-AvaMultilingualNeural", "pitch_adjust": "+0Hz", "rate_adjust": "+0%"}
    audio_url = await voice_engine.synthesize_twin_speech(next_text, interviewer_voice)
    next_turn = db.record_checkin_turn(
        user_id=user_id,
        role="interviewer",
        content_text=next_text,
        linked_pending_question_id=next_pq_id,
        audio_url=audio_url,
        meta=nxt.get("meta"),
    )

    return {
        "user_turn": user_turn,
        "extracted_memories": extracted,
        "next_interviewer_turn": next_turn,
        "pending_questions": db.list_pending_questions_for_owner(user_id, status="PENDING"),
    }


# ---------- Memories & Group Sharing Policies ----------


@app.get("/api/users/{user_id}/memories")
def api_get_memories_and_policies(user_id: str) -> dict[str, Any]:
    if not db.get_user(user_id):
        raise HTTPException(status_code=404, detail="User not found.")
    return {
        "memories": db.list_owner_memories(user_id),
        "policies": db.get_group_policies(user_id),
        "pending_questions": db.list_pending_questions_for_owner(user_id, status=None),
    }


@app.post("/api/users/{user_id}/memories")
async def api_add_manual_memory(user_id: str, payload: ManualMemoryPayload) -> dict[str, Any]:
    user = db.get_user(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    if payload.allowed_tiers:
        topic, _, valid_until = ai_engine.classify_clause_baseline(payload.fact_summary)
        occ_at, _ = ai_engine.resolve_event_occurred_at(payload.fact_summary, user)
        mem = db.add_memory(
            owner_user_id=user_id,
            fact_summary=payload.fact_summary,
            verbatim_quote=payload.fact_summary,
            topic=topic,
            allowed_tiers=payload.allowed_tiers,
            keywords=ai_engine.extract_keywords(payload.fact_summary),
            source="manual",
            occurred_at=occ_at,
            valid_until=valid_until,
        )
        return {"memories": [mem]}
    extracted = await ai_engine.extract_and_store_checkin_memories(user, payload.fact_summary)
    return {"memories": extracted}


@app.patch("/api/users/{user_id}/memories/{memory_id}")
def api_update_memory_tiers(
    user_id: str,
    memory_id: str,
    payload: UpdateMemoryTiersPayload,
) -> dict[str, Any]:
    try:
        updated = db.update_memory_tiers(user_id, memory_id, payload.allowed_tiers)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"memory": updated}


@app.delete("/api/users/{user_id}/memories/{memory_id}")
def api_delete_memory(user_id: str, memory_id: str) -> dict[str, Any]:
    db.delete_memory(user_id, memory_id)
    return {"ok": True}


@app.put("/api/users/{user_id}/policies/{tier}")
def api_update_group_policy(
    user_id: str,
    tier: str,
    payload: GroupPolicyPayload,
) -> dict[str, Any]:
    try:
        policy = db.update_group_policy(
            owner_user_id=user_id,
            tier=tier,
            tell_notes=payload.tell_notes,
            dont_tell_notes=payload.dont_tell_notes,
            tone_style=payload.tone_style,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    memories = (
        ai_engine.reapply_policies_to_existing_memories(user_id)
        if payload.reapply_to_existing
        else db.list_owner_memories(user_id)
    )
    return {"policy": policy, "memories": memories}


# ---------- Social Graph & Asymmetric Relationships ----------


@app.get("/api/users/{user_id}/graph")
def api_get_social_graph(user_id: str) -> dict[str, Any]:
    if not db.get_user(user_id):
        raise HTTPException(status_code=404, detail="User not found.")
    return db.list_social_graph_for_user(user_id)


@app.post("/api/users/{user_id}/connections/request")
def api_request_connection(user_id: str, payload: ConnectionRequestPayload) -> dict[str, Any]:
    try:
        conn = db.request_connection(
            requester_id=user_id,
            addressee_id=payload.addressee_id,
            requester_tier=payload.my_tier_for_peer,
            custom_note=payload.custom_note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"connection": conn, "graph": db.list_social_graph_for_user(user_id)}


@app.post("/api/users/{user_id}/connections/{connection_id}/approve")
def api_approve_connection(
    user_id: str,
    connection_id: str,
    payload: ConnectionApprovePayload,
) -> dict[str, Any]:
    try:
        conn = db.approve_connection(
            connection_id=connection_id,
            approver_id=user_id,
            approver_tier=payload.my_tier_for_peer,
            custom_note=payload.custom_note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"connection": conn, "graph": db.list_social_graph_for_user(user_id)}


@app.put("/api/users/{user_id}/relationships/{peer_id}")
def api_update_relationship_edge(
    user_id: str,
    peer_id: str,
    payload: UpdateEdgePayload,
) -> dict[str, Any]:
    try:
        edge = db.upsert_relationship_edge(
            owner_user_id=user_id,
            peer_user_id=peer_id,
            relationship_tier=payload.my_tier_for_peer,
            custom_note=payload.custom_note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"edge": edge, "graph": db.list_social_graph_for_user(user_id)}


# ---------- Virtual Twin Chat ----------


@app.get("/api/users/{querier_id}/twin-chat/{target_owner_id}")
def api_get_twin_chat_thread(querier_id: str, target_owner_id: str) -> dict[str, Any]:
    querier = db.get_user(querier_id)
    owner = db.get_user(target_owner_id)
    if not querier or not owner:
        raise HTTPException(status_code=404, detail="User not found.")
    try:
        access_ctx, permitted_memories = db.get_permitted_memories_for_querier(target_owner_id, querier_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    return {
        "owner": owner,
        "querier": querier,
        "owner_view_of_querier": access_ctx,
        "permitted_memory_count": len(permitted_memories),
        "total_owner_memory_count": len(db.list_owner_memories(target_owner_id)),
        "messages": db.list_chat_messages(querier_id, target_owner_id),
        "answered_loopbacks": db.list_answered_loopbacks_for_thread(querier_id, target_owner_id),
    }


@app.post("/api/users/{querier_id}/twin-chat/{target_owner_id}")
async def api_send_twin_chat_message(
    querier_id: str,
    target_owner_id: str,
    payload: TwinChatPayload,
) -> dict[str, Any]:
    querier = db.get_user(querier_id)
    owner = db.get_user(target_owner_id)
    if not querier or not owner:
        raise HTTPException(status_code=404, detail="User not found.")

    try:
        access_ctx = db.resolve_owner_view_of_querier(target_owner_id, querier_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    resolved_tier = access_ctx["tier"]
    user_msg = db.record_chat_message(
        querier_user_id=querier_id,
        target_owner_user_id=target_owner_id,
        sender_role="querier",
        resolved_tier=resolved_tier,
        content_text=payload.message_text.strip(),
    )

    twin_out = await ai_engine.generate_virtual_twin_response(
        owner=owner,
        querier=querier,
        message_text=payload.message_text.strip(),
    )
    audio_url = None
    if payload.synthesize_audio:
        audio_url = await voice_engine.synthesize_twin_speech(twin_out["reply_text"], owner)

    used_ids = [m["id"] for m in twin_out["used_memories"]]
    queued_q = twin_out["queued_question"]
    twin_msg = db.record_chat_message(
        querier_user_id=querier_id,
        target_owner_user_id=target_owner_id,
        sender_role="twin",
        resolved_tier=resolved_tier,
        content_text=twin_out["reply_text"],
        audio_url=audio_url,
        used_memory_ids=used_ids,
        queued_question_id=queued_q["id"] if queued_q else None,
    )

    owner_reminder_delivery = None
    if queued_q is not None:
        # Always send an instant notification any time a looped-back peer question is received (24/7, independent of daily schedule)
        dispatched = await reminders.dispatch_checkin_reminder(
            user_id=target_owner_id,
            kind="peer_question_nudge",
            specific_pending_question=queued_q,
        )
        owner_reminder_delivery = dispatched["delivery"]

    return {
        "querier_message": user_msg,
        "twin_message": twin_msg,
        "resolved_tier": resolved_tier,
        "used_memories": twin_out["used_memories"],
        "queued_question": queued_q,
        "dispatched_owner_reminder": owner_reminder_delivery,
    }


# ---------- Daily Check-In Reminders, VAPID Web Push & One-Tap Magic Links ----------


class ReminderSettingsPayload(BaseModel):
    enabled: bool = True
    preferred_local_time: str = Field("20:00", pattern=r"^\d{2}:\d{2}$")
    preferred_lens: str = "auto"
    notify_on_peer_question: bool = True
    timezone_str: str = "America/Los_Angeles"


class PushSubscriptionKeys(BaseModel):
    p256dh: str
    auth: str


class PushSubscribePayload(BaseModel):
    endpoint: str
    keys: PushSubscriptionKeys


class TestReminderPayload(BaseModel):
    lens: str | None = None


@app.get("/api/vapid-public-key")
def api_get_vapid_public_key() -> dict[str, str]:
    keys = reminders.get_or_create_vapid_and_secret()
    return {"public_key": keys["public_key"]}


@app.get("/api/users/{user_id}/reminders")
def api_get_user_reminders(user_id: str) -> dict[str, Any]:
    user = db.get_user(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    keys = reminders.get_or_create_vapid_and_secret()
    return {
        "settings": db.get_reminder_settings(user_id),
        "timezone": user.get("timezone", "America/Los_Angeles"),
        "deliveries": db.list_reminder_deliveries(user_id),
        "unopened_peer_nudges": db.list_unopened_peer_nudges(user_id),
        "vapid_public_key": keys["public_key"],
    }


@app.get("/api/users/{user_id}/reminders/stream")
async def api_stream_user_reminders(user_id: str, request: Request) -> StreamingResponse:
    """Real-time Server-Sent Events stream delivering instant peer-question & daily notifications
    to the user's open browser/device the moment they arrive."""
    if not db.get_user(user_id):
        raise HTTPException(status_code=404, detail="User not found.")

    queue = reminders.subscribe_user_notifications(user_id)

    async def event_generator() -> AsyncIterator[str]:
        try:
            yield ": connected\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    delivery = await asyncio.wait_for(queue.get(), timeout=15.0)
                    if delivery is None:
                        break
                    yield f"data: {json.dumps(delivery, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            reminders.unsubscribe_user_notifications(user_id, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/reminders/{reminder_id}/ack")
def api_acknowledge_reminder(reminder_id: str) -> dict[str, Any]:
    updated = db.mark_reminder_opened(reminder_id)
    return {"ok": True, "delivery": updated}


@app.put("/api/users/{user_id}/reminders")
def api_update_user_reminders(user_id: str, payload: ReminderSettingsPayload) -> dict[str, Any]:
    if not db.get_user(user_id):
        raise HTTPException(status_code=404, detail="User not found.")
    settings = db.upsert_reminder_settings(
        user_id=user_id,
        enabled=payload.enabled,
        preferred_local_time=payload.preferred_local_time,
        preferred_lens=payload.preferred_lens,
        notify_on_peer_question=True,
        timezone_str=payload.timezone_str,
    )
    user = db.get_user(user_id)
    return {
        "settings": settings,
        "user": user,
    }


@app.post("/api/users/{user_id}/reminders/push-subscribe")
def api_subscribe_web_push(
    user_id: str,
    payload: PushSubscribePayload,
    request: Request,
) -> dict[str, Any]:
    if not db.get_user(user_id):
        raise HTTPException(status_code=404, detail="User not found.")
    ua = request.headers.get("user-agent", "")
    sub = db.save_push_subscription(
        user_id=user_id,
        endpoint=payload.endpoint,
        p256dh=payload.keys.p256dh,
        auth=payload.keys.auth,
        user_agent=ua,
    )
    return {
        "subscription": sub,
        "settings": db.get_reminder_settings(user_id),
    }


@app.post("/api/users/{user_id}/reminders/test-send")
async def api_send_test_reminder(
    user_id: str,
    payload: TestReminderPayload | None = None,
) -> dict[str, Any]:
    if not db.get_user(user_id):
        raise HTTPException(status_code=404, detail="User not found.")
    req = payload or TestReminderPayload()
    out = await reminders.dispatch_checkin_reminder(
        user_id=user_id,
        kind="manual_test",
        force_lens=req.lens,
    )
    return {
        "delivery": out["delivery"],
        "checkin_turn": out["checkin_turn"],
        "deliveries": db.list_reminder_deliveries(user_id),
    }


@app.get("/api/reminders/resolve-magic")
def api_resolve_magic_deep_link(token: str) -> dict[str, Any]:
    try:
        claims = reminders.verify_magic_token(token)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    user = db.get_user(claims["uid"])
    if not user:
        raise HTTPException(status_code=404, detail="Target user no longer exists.")
    delivery = db.mark_reminder_opened(claims["rid"])
    return {
        "ok": True,
        "user": user,
        "checkin_turn_id": claims.get("tid") or None,
        "delivery": delivery,
    }


# ---------- PWA Root Assets & Static Frontend Hosting ----------

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/manifest.json")
def serve_pwa_manifest() -> FileResponse:
    return FileResponse(
        str(FRONTEND_DIR / "manifest.json"),
        media_type="application/manifest+json",
    )


@app.get("/sw.js")
def serve_service_worker() -> FileResponse:
    return FileResponse(
        str(FRONTEND_DIR / "sw.js"),
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "index.html"))
