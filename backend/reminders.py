"""Daily Check-In Reminder Engine:
- Auto-generates & persists ECDSA P-256 VAPID keys + HMAC secret in `data/vapid_keys.json` (zero hardcoded secrets).
- Issues & verifies HMAC-signed One-Tap Magic Deep-Link tokens (`/?magic=<token>`) so tapping a reminder
  opens straight into that user's Biographer Check-In prompt without logging in.
- Dispatches real encrypted VAPID Web Push notifications via `pywebpush` to subscribed browsers/PWAs.
- Runs a timezone-aware background asyncio scheduler firing daily Biographer check-in reminders at each
  user's chosen local time (`HH:MM` in their IANA timezone), plus instant nudges when peers leave questions.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from . import biographer, db, voice_engine


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def get_or_create_vapid_and_secret() -> dict[str, str]:
    """Load or generate VAPID P-256 keypair and magic-link HMAC secret, persisted in DB (Firestore/SQLite)."""
    stored = db.get_system_config("vapid_keys")
    if stored and stored.get("public_key") and stored.get("private_key") and stored.get("hmac_secret"):
        return stored

    db.ensure_dirs()
    key_file = db.DATA_DIR / "vapid_keys.json"
    if key_file.exists():
        try:
            loaded = json.loads(key_file.read_text(encoding="utf-8"))
            if loaded.get("public_key") and loaded.get("private_key") and loaded.get("hmac_secret"):
                db.set_system_config("vapid_keys", loaded)
                return loaded
        except Exception:
            pass

    priv = ec.generate_private_key(ec.SECP256R1())
    raw_priv = priv.private_numbers().private_value.to_bytes(32, "big")
    pub_bytes = priv.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    bundle = {
        "public_key": _b64url_encode(pub_bytes),
        "private_key": _b64url_encode(raw_priv),
        "hmac_secret": secrets.token_urlsafe(32),
        "subject": "mailto:reminders@kinvoice.local",
    }
    db.set_system_config("vapid_keys", bundle)
    key_file.write_text(json.dumps(bundle, indent=2), encoding="utf-8")
    return bundle


def create_magic_token(
    user_id: str,
    checkin_turn_id: str | None,
    reminder_id: str,
    ttl_seconds: int = 7 * 86400,
) -> str:
    keys = get_or_create_vapid_and_secret()
    payload = {
        "uid": user_id,
        "tid": checkin_turn_id or "",
        "rid": reminder_id,
        "exp": int(time.time()) + ttl_seconds,
    }
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(keys["hmac_secret"].encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{payload_b64}.{_b64url_encode(sig)}"


def verify_magic_token(token: str) -> dict[str, Any]:
    if "." not in token:
        raise ValueError("Malformed magic token.")
    payload_b64, sig_b64 = token.split(".", 1)
    keys = get_or_create_vapid_and_secret()
    expected_sig = hmac.new(
        keys["hmac_secret"].encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(_b64url_encode(expected_sig), sig_b64):
        raise ValueError("Invalid magic token signature.")

    payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    if int(payload.get("exp", 0)) < int(time.time()):
        raise ValueError("This reminder link has expired.")
    return payload


def _send_webpush_sync(subscription: dict[str, Any], notification_payload: dict[str, Any]) -> bool:
    """Send encrypted RFC 8291 Web Push message via pywebpush. Returns True on HTTP 2xx."""
    from pywebpush import WebPushException, webpush

    keys = get_or_create_vapid_and_secret()
    sub_info = {
        "endpoint": subscription["endpoint"],
        "keys": {
            "p256dh": subscription["p256dh"],
            "auth": subscription["auth"],
        },
    }
    try:
        webpush(
            subscription_info=sub_info,
            data=json.dumps(notification_payload, ensure_ascii=False),
            vapid_private_key=keys["private_key"],
            vapid_claims={"sub": keys["subject"]},
            timeout=5.0,
        )
        return True
    except WebPushException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in (404, 410):
            db.delete_push_subscription_by_endpoint(subscription["endpoint"])
        return False
    except Exception:
        return False


# In-memory live notification pub/sub queues for connected browser sessions (SSE)
_LIVE_SUBSCRIBERS: dict[str, set[asyncio.Queue[dict[str, Any] | None]]] = {}


def subscribe_user_notifications(user_id: str) -> asyncio.Queue[dict[str, Any] | None]:
    q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=32)
    _LIVE_SUBSCRIBERS.setdefault(user_id, set()).add(q)
    return q


def unsubscribe_user_notifications(user_id: str, q: asyncio.Queue[dict[str, Any] | None]) -> None:
    subs = _LIVE_SUBSCRIBERS.get(user_id)
    if subs:
        subs.discard(q)
        if not subs:
            _LIVE_SUBSCRIBERS.pop(user_id, None)


def close_all_live_streams() -> None:
    for queues in _LIVE_SUBSCRIBERS.values():
        for q in list(queues):
            try:
                q.put_nowait(None)
            except asyncio.QueueFull:
                pass
    _LIVE_SUBSCRIBERS.clear()


def _broadcast_live_notification(user_id: str, delivery: dict[str, Any]) -> int:
    queues = _LIVE_SUBSCRIBERS.get(user_id)
    if not queues:
        return 0
    delivered = 0
    for q in list(queues):
        try:
            q.put_nowait(delivery)
            delivered += 1
        except asyncio.QueueFull:
            pass
    return delivered


def _build_specific_peer_question_prompt(
    owner: dict[str, Any],
    pending_question: dict[str, Any],
) -> tuple[str, str, dict[str, Any]]:
    """Build exact interviewer prompt & notification title for the specific newly-received peer question."""
    asker = db.get_user(pending_question["asked_by_user_id"])
    asker_name = (asker["display_name"] if asker else pending_question.get("asker_name")) or "Someone"
    tier_raw = pending_question.get("asker_tier_snapshot", "friend")
    tier_en = tier_raw.replace("_", " ")
    tier_zh = {
        "family": "家人",
        "close_friend": "密友",
        "friend": "朋友",
        "colleague": "同事",
    }.get(tier_raw, "亲友")

    q_text = pending_question["question_text"]
    pref_lang = owner.get("preferred_lang", "bilingual")

    if pref_lang == "zh":
        title = f"KinVoice 即时提醒 · {asker_name} 刚问了一个新问题"
        prompt_text = (
            f"刚刚您的{tier_zh} {asker_name} 找您的分身聊了天，留了一个备忘里还没有答案的问题："
            f"“{q_text}” —— 这件事现在情况怎么样？直接告诉我，我马上帮您记下来！"
        )
    elif pref_lang == "en":
        title = f"KinVoice Instant Question · {asker_name} just asked for you"
        prompt_text = (
            f"Your {tier_en} {asker_name} just asked your twin a question not in your memory yet: "
            f"\"{q_text}\" — what's the latest on that so I can record it right away?"
        )
    else:
        title = f"KinVoice 即时追问 · {asker_name} just left a question"
        prompt_text = (
            f"Your {tier_en} {asker_name} just asked your twin: \"{q_text}\" —— "
            f"这件事最新情况怎么样？现在随口回一句，我立刻帮你更新到记忆库！"
        )

    meta = {
        "lens": "loopback",
        "lens_label": f"Instant Question from {asker_name} · 亲友即时追问",
    }
    return title, prompt_text, meta


async def dispatch_checkin_reminder(
    user_id: str,
    kind: str = "manual_test",
    force_lens: str | None = None,
    specific_pending_question: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a personalized Biographer check-in prompt (or bind an exact newly-received peer question)
    for `user_id`, create a signed One-Tap Magic Deep Link (`/?magic=...`), record delivery, broadcast
    live via SSE, and send VAPID Web Push to all subscribed devices."""
    user = db.get_user(user_id)
    if not user:
        raise ValueError("User not found.")
    settings = db.get_reminder_settings(user_id)
    is_zh = user.get("preferred_lang") == "zh"

    if kind == "peer_question_nudge" and specific_pending_question is not None:
        title, prompt_text, meta = _build_specific_peer_question_prompt(user, specific_pending_question)
        pq_id = specific_pending_question["id"]
    else:
        lens = force_lens or ("auto" if kind == "peer_question_nudge" else settings.get("preferred_lens", "auto"))
        nxt = await biographer.generate_biographer_checkin_prompt(user, lens=lens)
        prompt_text = nxt["prompt_text"]
        pq_id = nxt["pending_question"]["id"] if nxt.get("pending_question") else None
        meta = nxt.get("meta") or {}
        if kind == "peer_question_nudge" and nxt.get("pending_question"):
            asker_name = nxt["pending_question"]["asker_name"]
            title = (
                f"KinVoice 即时提醒 · {asker_name} 刚问了一个新问题"
                if is_zh
                else f"KinVoice Instant Question · {asker_name} just asked for you"
            )
        else:
            title = (
                f"KinVoice 传记打卡 · {user['display_name']}，聊聊今天的故事"
                if is_zh
                else f"KinVoice Daily Story · Hi {user['display_name']}, quick 30s check-in?"
            )

    interviewer_voice = {
        "matched_neural_voice": "en-US-AvaMultilingualNeural",
        "pitch_adjust": "+0Hz",
        "rate_adjust": "+0%",
    }
    audio_url = await voice_engine.synthesize_twin_speech(prompt_text, interviewer_voice)
    turn = db.record_checkin_turn(
        user_id=user_id,
        role="interviewer",
        content_text=prompt_text,
        linked_pending_question_id=pq_id,
        audio_url=audio_url,
        meta=meta,
    )

    clean_preview = prompt_text.strip()
    if len(clean_preview) > 165:
        clean_preview = clean_preview[:162].rstrip() + "…"

    reminder_id = f"rem_{uuid.uuid4().hex[:8]}"
    magic_tok = create_magic_token(user_id=user_id, checkin_turn_id=turn["id"], reminder_id=reminder_id)
    deep_link_path = f"/?magic={magic_tok}"

    push_payload = {
        "title": title,
        "body": clean_preview,
        "url": deep_link_path,
        "reminder_id": reminder_id,
        "turn_id": turn["id"],
        "kind": kind,
        "user_display_name": user["display_name"],
    }

    subs = db.list_push_subscriptions(user_id)
    sent_count = 0
    if subs:
        results = await asyncio.gather(
            *[asyncio.to_thread(_send_webpush_sync, sub, push_payload) for sub in subs],
            return_exceptions=True,
        )
        sent_count = sum(1 for r in results if r is True)

    delivery = db.record_reminder_delivery(
        reminder_id=reminder_id,
        user_id=user_id,
        kind=kind,
        title=title,
        body_preview=clean_preview,
        checkin_turn_id=turn["id"],
        deep_link_path=deep_link_path,
        push_sent_count=sent_count,
    )
    _broadcast_live_notification(user_id, delivery)

    return {
        "delivery": delivery,
        "checkin_turn": turn,
        "user": user,
    }


async def check_and_fire_due_scheduled_reminders() -> int:
    """Check all users with enabled daily schedules and dispatch if local HH:MM matches today."""
    fired = 0
    utc_now = datetime.now(timezone.utc)
    candidates = db.list_enabled_reminder_users()

    for row in candidates:
        tz_name = row.get("timezone") or "America/Los_Angeles"
        try:
            tz = ZoneInfo(tz_name)
        except Exception:
            tz = ZoneInfo("America/Los_Angeles")

        local_now = utc_now.astimezone(tz)
        today_str = local_now.strftime("%Y-%m-%d")
        if row.get("last_sent_local_date") == today_str:
            continue

        pref_hhmm = (row.get("preferred_local_time") or "20:00").strip()
        cur_hhmm = local_now.strftime("%H:%M")
        if cur_hhmm == pref_hhmm:
            db.mark_reminder_sent_for_date(row["id"], today_str)
            try:
                await dispatch_checkin_reminder(row["id"], kind="scheduled_daily")
                fired += 1
            except Exception:
                pass
    return fired


async def reminder_scheduler_loop(poll_seconds: float = 25.0) -> None:
    """Background asyncio worker started during FastAPI lifespan."""
    while True:
        try:
            await check_and_fire_due_scheduled_reminders()
        except asyncio.CancelledError:
            break
        except Exception:
            pass
        await asyncio.sleep(poll_seconds)

