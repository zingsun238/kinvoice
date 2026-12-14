"""Firebase Cloud Firestore persistence & hard-ACL adapter for KinVoice.

Activates automatically when `FIREBASE_SERVICE_ACCOUNT_JSON` (raw JSON or base64-encoded JSON)
or `FIREBASE_CREDENTIALS_PATH` is configured in the environment.
Uses native Firestore `array_contains` queries on `allowed_tiers` so restricted memories never
leave the database layer when answering Virtual Twin queries.
"""

from __future__ import annotations

import base64
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

VALID_TIERS = ("family", "close_friend", "friend", "colleague")
ALL_VISIBILITY_TIERS = ("family", "close_friend", "friend", "colleague", "private")

_FS_CLIENT: Any = None


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def is_firestore_configured() -> bool:
    if os.environ.get("USE_FIRESTORE", "").strip().lower() in ("1", "true", "yes"):
        return True
    return bool(
        os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()
        or os.environ.get("FIREBASE_CREDENTIALS_PATH", "").strip()
    )


def set_firestore_client_for_tests(client: Any) -> None:
    global _FS_CLIENT
    _FS_CLIENT = client


def get_firestore_client() -> Any:
    global _FS_CLIENT
    if _FS_CLIENT is not None:
        return _FS_CLIENT

    import firebase_admin
    from firebase_admin import credentials, firestore

    if not firebase_admin._apps:
        raw_json = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()
        cred_path = os.environ.get("FIREBASE_CREDENTIALS_PATH", "").strip()
        if raw_json:
            if not raw_json.startswith("{"):
                raw_json = base64.b64decode(raw_json).decode("utf-8")
            cert_dict = json.loads(raw_json)
            cred = credentials.Certificate(cert_dict)
            firebase_admin.initialize_app(cred)
        elif cred_path:
            cred = credentials.Certificate(cred_path)
            firebase_admin.initialize_app(cred)
        else:
            firebase_admin.initialize_app()

    _FS_CLIENT = firestore.client()
    return _FS_CLIENT


def _col(name: str) -> Any:
    return get_firestore_client().collection(name)


def init_db() -> None:
    # Firestore creates collections/documents on first write; verify client initialization works.
    get_firestore_client()


def clear_all_collections() -> None:
    """Used by Demo Reset to wipe seeded demo collections cleanly."""
    collections = (
        "kv_reminder_deliveries",
        "kv_push_subscriptions",
        "kv_reminder_settings",
        "kv_chat_messages",
        "kv_checkin_turns",
        "kv_pending_questions",
        "kv_memories",
        "kv_group_policies",
        "kv_relationship_edges",
        "kv_connections",
        "kv_voice_profiles",
        "kv_users",
    )
    for col_name in collections:
        for snap in _col(col_name).stream():
            snap.reference.delete()


# ---------- System Config (VAPID Keys & Secrets) ----------


def get_system_config(key: str) -> dict[str, Any] | None:
    snap = _col("kv_system_config").document(key).get()
    return snap.to_dict() if snap.exists else None


def set_system_config(key: str, value: dict[str, Any]) -> None:
    _col("kv_system_config").document(key).set(dict(value))


# ---------- Users & Voice Profiles ----------


def _merge_user_and_voice(u: dict[str, Any], vp: dict[str, Any] | None) -> dict[str, Any]:
    vp = vp or {}
    out = dict(u)
    out.pop("password_hash", None)
    out.setdefault("location_area", "San Francisco, California, USA")
    out["speaking_style"] = u.get("speaking_style") or {}
    out["is_enrolled"] = int(vp.get("is_enrolled", 0))
    out["matched_neural_voice"] = vp.get("matched_neural_voice", "zh-CN-XiaoxiaoMultilingualNeural")
    out["pitch_hz"] = float(vp.get("pitch_hz", 185.0))
    out["speaking_rate"] = float(vp.get("speaking_rate", 1.0))
    out["pitch_adjust"] = vp.get("pitch_adjust", "+0Hz")
    out["rate_adjust"] = vp.get("rate_adjust", "+0%")
    out["gender_hint"] = vp.get("gender_hint", "female")
    out["enrollment_phrase"] = vp.get("enrollment_phrase", "")
    sample_path = vp.get("sample_wav_path")
    has_b64 = bool(vp.get("sample_wav_b64"))
    out["sample_wav_path"] = sample_path
    out["has_sample_wav"] = bool((sample_path and Path(sample_path).exists()) or has_b64)
    return out


def list_users() -> list[dict[str, Any]]:
    users = [s.to_dict() for s in _col("kv_users").stream() if s.exists]
    users.sort(key=lambda x: x.get("created_at", ""))
    vps = {s.id: s.to_dict() for s in _col("kv_voice_profiles").stream() if s.exists}
    out = []
    for u in users:
        merged = _merge_user_and_voice(u, vps.get(u["id"]))
        merged.pop("sample_wav_path", None)
        out.append(merged)
    return out


def get_user(user_id: str) -> dict[str, Any] | None:
    u_snap = _col("kv_users").document(user_id).get()
    if not u_snap.exists:
        return None
    vp_snap = _col("kv_voice_profiles").document(user_id).get()
    return _merge_user_and_voice(u_snap.to_dict(), vp_snap.to_dict() if vp_snap.exists else None)


def get_user_by_handle(handle: str) -> dict[str, Any] | None:
    clean = handle.strip().lower()
    matches = list(_col("kv_users").where("handle", "==", clean).limit(1).stream())
    if not matches:
        return None
    raw = matches[0].to_dict()
    user = get_user(raw["id"])
    if not user:
        return None
    return {"user": user, "password_hash": raw.get("password_hash", "")}


def search_directory(query: str, exclude_user_id: str) -> list[dict[str, Any]]:
    q = query.strip().lower()
    out = []
    for u in list_users():
        if u["id"] == exclude_user_id:
            continue
        if q and q not in u["handle"].lower() and q not in u["display_name"].lower() and q not in (u.get("location_area") or "").lower():
            continue
        out.append(
            {
                "id": u["id"],
                "handle": u["handle"],
                "display_name": u["display_name"],
                "role_subtitle": u.get("role_subtitle", ""),
                "location_area": u.get("location_area", ""),
                "avatar_color": u.get("avatar_color", "#B85D3B"),
            }
        )
    return out


def create_user(
    display_name: str,
    handle: str,
    timezone_str: str = "America/Los_Angeles",
    preferred_lang: str = "bilingual",
    role_subtitle: str = "",
    location_area: str = "San Francisco, California, USA",
    avatar_color: str = "#B85D3B",
    gender_hint: str = "female",
    matched_voice: str = "zh-CN-XiaoxiaoMultilingualNeural",
    speaking_style: dict[str, Any] | None = None,
    password_hash: str = "",
) -> dict[str, Any]:
    now = utc_now_iso()
    clean_handle = handle.strip().lower()
    existing = list(_col("kv_users").where("handle", "==", clean_handle).limit(1).stream())
    if existing:
        user_id = existing[0].id
    else:
        user_id = f"user_{uuid.uuid4().hex[:8]}"
        _col("kv_users").document(user_id).set(
            {
                "id": user_id,
                "handle": clean_handle,
                "display_name": display_name,
                "password_hash": password_hash,
                "role_subtitle": role_subtitle,
                "location_area": location_area,
                "avatar_color": avatar_color,
                "timezone": timezone_str,
                "preferred_lang": preferred_lang,
                "speaking_style": speaking_style or {},
                "created_at": now,
            }
        )
        _col("kv_voice_profiles").document(user_id).set(
            {
                "user_id": user_id,
                "sample_wav_path": None,
                "sample_wav_b64": None,
                "enrollment_phrase": "",
                "pitch_hz": 185.0,
                "speaking_rate": 1.0,
                "gender_hint": gender_hint,
                "matched_neural_voice": matched_voice,
                "pitch_adjust": "+0Hz",
                "rate_adjust": "+0%",
                "is_enrolled": 0,
                "updated_at": now,
            }
        )
        default_policies = {
            "family": (
                "Daily meals, family activities, kids/parents updates, holiday plans, warm personal news",
                "",
                "Warm, caring, intimate family tone (English + Mandarin mix welcome)",
            ),
            "close_friend": (
                "Life updates, good restaurants, fun outings, work stories, travel ideas",
                "Private family-only matters unless explicitly tagged for close friends",
                "Relaxed, candid, lively close-friend vibe",
            ),
            "friend": (
                "Hobbies, food spots, weather, general work & weekend catch-ups",
                "Kids' exam schedules, private family plans, sensitive personal topics",
                "Friendly, upbeat, casual social tone",
            ),
            "colleague": (
                "Work themes, industry/retired colleagues news, professional lunches, weather",
                "Family details, kids' school/exams, private holiday flights, personal stress",
                "Polite, collegial, respectful workplace boundary",
            ),
        }
        for tier, (tell_n, dont_n, tone_s) in default_policies.items():
            doc_id = f"{user_id}__{tier}"
            _col("kv_group_policies").document(doc_id).set(
                {
                    "owner_user_id": user_id,
                    "tier": tier,
                    "tell_notes": tell_n,
                    "dont_tell_notes": dont_n,
                    "tone_style": tone_s,
                    "updated_at": now,
                }
            )
    user = get_user(user_id)
    assert user is not None
    return user


def update_user_location(user_id: str, location_area: str) -> dict[str, Any]:
    clean_loc = location_area.strip() or "San Francisco, California, USA"
    ref = _col("kv_users").document(user_id)
    if not ref.get().exists:
        raise ValueError("User not found.")
    ref.update({"location_area": clean_loc})
    user = get_user(user_id)
    assert user is not None
    return user


def update_user_language(user_id: str, preferred_lang: str) -> dict[str, Any]:
    lang = preferred_lang.strip().lower()
    if lang not in ("en", "zh", "bilingual"):
        raise ValueError("preferred_lang must be 'en', 'zh', or 'bilingual'.")
    ref = _col("kv_users").document(user_id)
    if not ref.get().exists:
        raise ValueError("User not found.")
    ref.update({"preferred_lang": lang})
    user = get_user(user_id)
    assert user is not None
    return user


def save_voice_profile(
    user_id: str,
    sample_wav_path: str | None,
    enrollment_phrase: str,
    pitch_hz: float,
    speaking_rate: float,
    gender_hint: str,
    matched_neural_voice: str,
    pitch_adjust: str,
    rate_adjust: str,
) -> dict[str, Any]:
    now = utc_now_iso()
    ref = _col("kv_voice_profiles").document(user_id)
    prev = ref.get().to_dict() or {}
    wav_b64 = prev.get("sample_wav_b64")
    if sample_wav_path and Path(sample_wav_path).exists():
        raw_bytes = Path(sample_wav_path).read_bytes()
        if len(raw_bytes) <= 650_000:
            wav_b64 = base64.b64encode(raw_bytes).decode("ascii")

    ref.set(
        {
            "user_id": user_id,
            "sample_wav_path": sample_wav_path if sample_wav_path is not None else prev.get("sample_wav_path"),
            "sample_wav_b64": wav_b64,
            "enrollment_phrase": enrollment_phrase,
            "pitch_hz": pitch_hz,
            "speaking_rate": speaking_rate,
            "gender_hint": gender_hint,
            "matched_neural_voice": matched_neural_voice,
            "pitch_adjust": pitch_adjust,
            "rate_adjust": rate_adjust,
            "is_enrolled": 1,
            "updated_at": now,
        }
    )
    user = get_user(user_id)
    assert user is not None
    return user


# ---------- Connections & Asymmetric Relationship Edges ----------


def _edge_id(owner_user_id: str, peer_user_id: str) -> str:
    return f"{owner_user_id}__{peer_user_id}"


def get_connection_between(user_a: str, user_b: str) -> dict[str, Any] | None:
    for s in _col("kv_connections").where("requester_id", "==", user_a).stream():
        d = s.to_dict()
        if d.get("addressee_id") == user_b:
            return d
    for s in _col("kv_connections").where("requester_id", "==", user_b).stream():
        d = s.to_dict()
        if d.get("addressee_id") == user_a:
            return d
    return None


def request_connection(
    requester_id: str,
    addressee_id: str,
    requester_tier: str,
    custom_note: str = "",
) -> dict[str, Any]:
    if requester_id == addressee_id:
        raise ValueError("Cannot connect to yourself.")
    if requester_tier not in VALID_TIERS:
        raise ValueError(f"Invalid relationship tier: {requester_tier}")
    now = utc_now_iso()
    existing = get_connection_between(requester_id, addressee_id)
    if existing:
        conn_doc = existing
    else:
        conn_id = f"conn_{uuid.uuid4().hex[:8]}"
        conn_doc = {
            "id": conn_id,
            "requester_id": requester_id,
            "addressee_id": addressee_id,
            "status": "PENDING",
            "requester_initial_tier": requester_tier,
            "created_at": now,
            "updated_at": now,
        }
        _col("kv_connections").document(conn_id).set(conn_doc)

    _col("kv_relationship_edges").document(_edge_id(requester_id, addressee_id)).set(
        {
            "owner_user_id": requester_id,
            "peer_user_id": addressee_id,
            "relationship_tier": requester_tier,
            "custom_note": custom_note,
            "updated_at": now,
        }
    )
    return conn_doc


def approve_connection(
    connection_id: str,
    approver_id: str,
    approver_tier: str,
    custom_note: str = "",
) -> dict[str, Any]:
    if approver_tier not in VALID_TIERS:
        raise ValueError(f"Invalid relationship tier: {approver_tier}")
    now = utc_now_iso()
    ref = _col("kv_connections").document(connection_id)
    snap = ref.get()
    if not snap.exists:
        raise ValueError("Connection request not found.")
    row = snap.to_dict()
    if row["addressee_id"] != approver_id:
        raise ValueError("Only the invited user can approve this connection.")
    peer_id = row["requester_id"]
    ref.update({"status": "APPROVED", "updated_at": now})
    row["status"] = "APPROVED"
    row["updated_at"] = now

    _col("kv_relationship_edges").document(_edge_id(approver_id, peer_id)).set(
        {
            "owner_user_id": approver_id,
            "peer_user_id": peer_id,
            "relationship_tier": approver_tier,
            "custom_note": custom_note,
            "updated_at": now,
        }
    )
    return row


def upsert_relationship_edge(
    owner_user_id: str,
    peer_user_id: str,
    relationship_tier: str,
    custom_note: str = "",
) -> dict[str, Any]:
    if relationship_tier not in VALID_TIERS:
        raise ValueError(f"Invalid tier: {relationship_tier}")
    now = utc_now_iso()
    doc = {
        "owner_user_id": owner_user_id,
        "peer_user_id": peer_user_id,
        "relationship_tier": relationship_tier,
        "custom_note": custom_note,
        "updated_at": now,
    }
    _col("kv_relationship_edges").document(_edge_id(owner_user_id, peer_user_id)).set(doc)
    return doc


def list_social_graph_for_user(user_id: str) -> dict[str, Any]:
    all_users = {u["id"]: u for u in list_users()}
    conns_map: dict[str, dict[str, Any]] = {}
    for s in _col("kv_connections").where("requester_id", "==", user_id).stream():
        d = s.to_dict()
        conns_map[d["id"]] = d
    for s in _col("kv_connections").where("addressee_id", "==", user_id).stream():
        d = s.to_dict()
        conns_map[d["id"]] = d
    conns = sorted(conns_map.values(), key=lambda x: x.get("updated_at", ""), reverse=True)

    edge_map: dict[tuple[str, str], dict[str, Any]] = {}
    for s in _col("kv_relationship_edges").where("owner_user_id", "==", user_id).stream():
        e = s.to_dict()
        edge_map[(e["owner_user_id"], e["peer_user_id"])] = e
    for s in _col("kv_relationship_edges").where("peer_user_id", "==", user_id).stream():
        e = s.to_dict()
        edge_map[(e["owner_user_id"], e["peer_user_id"])] = e

    approved_peers = []
    incoming_pending = []
    outgoing_pending = []
    connected_ids = {user_id}

    for c in conns:
        peer_id = c["addressee_id"] if c["requester_id"] == user_id else c["requester_id"]
        connected_ids.add(peer_id)
        peer_user = all_users.get(peer_id)
        if not peer_user:
            continue
        my_edge = edge_map.get((user_id, peer_id))
        item = {
            "connection_id": c["id"],
            "status": c["status"],
            "peer": peer_user,
            "my_tier_for_peer": my_edge["relationship_tier"] if my_edge else c["requester_initial_tier"],
            "my_note_for_peer": my_edge["custom_note"] if my_edge else "",
        }
        if c["status"] == "APPROVED":
            approved_peers.append(item)
        elif c["addressee_id"] == user_id:
            incoming_pending.append(item)
        else:
            outgoing_pending.append(item)

    discoverable = [u for uid, u in all_users.items() if uid not in connected_ids]
    return {
        "approved": approved_peers,
        "incoming_pending": incoming_pending,
        "outgoing_pending": outgoing_pending,
        "discoverable": discoverable,
    }


# ---------- Group Sharing Policies ----------


def get_group_policies(owner_user_id: str) -> list[dict[str, Any]]:
    by_tier = {}
    for s in _col("kv_group_policies").where("owner_user_id", "==", owner_user_id).stream():
        d = s.to_dict()
        by_tier[d["tier"]] = d
    ordered = []
    for t in VALID_TIERS:
        if t in by_tier:
            ordered.append(by_tier[t])
        else:
            ordered.append(
                {
                    "owner_user_id": owner_user_id,
                    "tier": t,
                    "tell_notes": "",
                    "dont_tell_notes": "",
                    "tone_style": "",
                }
            )
    return ordered


def update_group_policy(
    owner_user_id: str,
    tier: str,
    tell_notes: str,
    dont_tell_notes: str,
    tone_style: str,
) -> dict[str, Any]:
    if tier not in VALID_TIERS:
        raise ValueError(f"Invalid tier: {tier}")
    now = utc_now_iso()
    doc = {
        "owner_user_id": owner_user_id,
        "tier": tier,
        "tell_notes": tell_notes.strip(),
        "dont_tell_notes": dont_tell_notes.strip(),
        "tone_style": tone_style.strip(),
        "updated_at": now,
    }
    _col("kv_group_policies").document(f"{owner_user_id}__{tier}").set(doc)
    return doc


# ---------- Memories & Hard Pre-LLM Firestore ACL ----------


def add_memory(
    owner_user_id: str,
    fact_summary: str,
    verbatim_quote: str = "",
    topic: str = "daily_life",
    allowed_tiers: list[str] | None = None,
    keywords: list[str] | None = None,
    source: str = "checkin",
    occurred_at: str | None = None,
    valid_until: str | None = None,
) -> dict[str, Any]:
    now = utc_now_iso()
    mem_id = f"mem_{uuid.uuid4().hex[:8]}"
    tiers = [t for t in (allowed_tiers or ["family"]) if t in ALL_VISIBILITY_TIERS]
    if not tiers:
        tiers = ["private"]
    doc = {
        "id": mem_id,
        "owner_user_id": owner_user_id,
        "fact_summary": fact_summary.strip(),
        "verbatim_quote": verbatim_quote.strip(),
        "topic": topic,
        "allowed_tiers": tiers,
        "keywords": keywords or [],
        "source": source,
        "occurred_at": occurred_at or now,
        "valid_until": valid_until,
        "created_at": now,
    }
    _col("kv_memories").document(mem_id).set(doc)
    return doc


def list_owner_memories(owner_user_id: str) -> list[dict[str, Any]]:
    docs = [s.to_dict() for s in _col("kv_memories").where("owner_user_id", "==", owner_user_id).stream()]
    docs.sort(key=lambda m: (m.get("occurred_at", ""), m.get("created_at", "")), reverse=True)
    return docs


def update_memory_tiers(owner_user_id: str, memory_id: str, allowed_tiers: list[str]) -> dict[str, Any]:
    tiers = [t for t in allowed_tiers if t in ALL_VISIBILITY_TIERS]
    if not tiers:
        tiers = ["private"]
    ref = _col("kv_memories").document(memory_id)
    snap = ref.get()
    if not snap.exists or snap.to_dict().get("owner_user_id") != owner_user_id:
        raise ValueError("Memory not found.")
    ref.update({"allowed_tiers": tiers})
    updated = snap.to_dict()
    updated["allowed_tiers"] = tiers
    return updated


def delete_memory(owner_user_id: str, memory_id: str) -> None:
    ref = _col("kv_memories").document(memory_id)
    snap = ref.get()
    if snap.exists and snap.to_dict().get("owner_user_id") == owner_user_id:
        ref.delete()


def resolve_owner_view_of_querier(owner_user_id: str, querier_user_id: str) -> dict[str, Any]:
    conn_record = get_connection_between(owner_user_id, querier_user_id)
    if not conn_record or conn_record["status"] != "APPROVED":
        raise PermissionError("Users do not have an approved connection.")

    edge_snap = _col("kv_relationship_edges").document(_edge_id(owner_user_id, querier_user_id)).get()
    if not edge_snap.exists:
        raise PermissionError("Memory owner has not assigned a relationship tier to this peer.")
    edge = edge_snap.to_dict()
    tier = edge["relationship_tier"]
    pol_snap = _col("kv_group_policies").document(f"{owner_user_id}__{tier}").get()
    policy = pol_snap.to_dict() if pol_snap.exists else {
        "tier": tier,
        "tell_notes": "",
        "dont_tell_notes": "",
        "tone_style": "",
    }
    return {
        "tier": tier,
        "edge_custom_note": edge.get("custom_note") or "",
        "policy": policy,
    }


def get_permitted_memories_for_querier(
    owner_user_id: str,
    querier_user_id: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Hard DB-level ACL filter using Firestore native `array_contains`."""
    access_ctx = resolve_owner_view_of_querier(owner_user_id, querier_user_id)
    resolved_tier = access_ctx["tier"]

    q = (
        _col("kv_memories")
        .where("owner_user_id", "==", owner_user_id)
        .where("allowed_tiers", "array_contains", resolved_tier)
    )
    permitted = [s.to_dict() for s in q.stream()]
    permitted.sort(key=lambda m: (m.get("occurred_at", ""), m.get("created_at", "")), reverse=True)
    return access_ctx, permitted


# ---------- Pending Questions (Loopback Queue) ----------


def create_pending_question(
    target_owner_id: str,
    asked_by_user_id: str,
    asker_tier_snapshot: str,
    question_text: str,
) -> dict[str, Any]:
    norm = question_text.strip().lower()
    for s in _col("kv_pending_questions").where("target_owner_id", "==", target_owner_id).stream():
        d = s.to_dict()
        if (
            d.get("asked_by_user_id") == asked_by_user_id
            and d.get("status") == "PENDING"
            and d.get("question_text", "").strip().lower() == norm
        ):
            return d

    now = utc_now_iso()
    qid = f"pq_{uuid.uuid4().hex[:8]}"
    doc = {
        "id": qid,
        "target_owner_id": target_owner_id,
        "asked_by_user_id": asked_by_user_id,
        "asker_tier_snapshot": asker_tier_snapshot,
        "question_text": question_text.strip(),
        "status": "PENDING",
        "answer_text": None,
        "answer_memory_id": None,
        "created_at": now,
        "answered_at": None,
    }
    _col("kv_pending_questions").document(qid).set(doc)
    return doc


def list_pending_questions_for_owner(
    target_owner_id: str,
    status: str | None = "PENDING",
) -> list[dict[str, Any]]:
    users = {u["id"]: u for u in list_users()}
    out = []
    for s in _col("kv_pending_questions").where("target_owner_id", "==", target_owner_id).stream():
        d = s.to_dict()
        if status and d.get("status") != status:
            continue
        asker = users.get(d["asked_by_user_id"], {})
        d["asker_name"] = asker.get("display_name", "Peer")
        d["asker_color"] = asker.get("avatar_color", "#888")
        out.append(d)
    out.sort(key=lambda x: x.get("created_at", ""), reverse=(status is None))
    return out


def list_answered_loopbacks_for_thread(querier_id: str, target_owner_id: str) -> list[dict[str, Any]]:
    try:
        access_ctx = resolve_owner_view_of_querier(target_owner_id, querier_id)
        cur_tier = access_ctx["tier"]
    except PermissionError:
        return []

    rows = []
    for s in _col("kv_pending_questions").where("target_owner_id", "==", target_owner_id).stream():
        d = s.to_dict()
        if d.get("asked_by_user_id") == querier_id and d.get("status") == "ANSWERED":
            mem_id = d.get("answer_memory_id")
            if mem_id:
                msnap = _col("kv_memories").document(mem_id).get()
                if msnap.exists:
                    mdata = msnap.to_dict()
                    if cur_tier not in mdata.get("allowed_tiers", []):
                        continue
                    d["fact_summary"] = mdata.get("fact_summary", "")
            rows.append(d)
    rows.sort(key=lambda x: x.get("answered_at") or "", reverse=True)
    return rows


def mark_pending_question_answered(
    question_id: str,
    owner_user_id: str,
    answer_text: str,
    answer_memory_id: str | None,
) -> dict[str, Any]:
    now = utc_now_iso()
    ref = _col("kv_pending_questions").document(question_id)
    snap = ref.get()
    if not snap.exists or snap.to_dict().get("target_owner_id") != owner_user_id:
        raise ValueError("Pending question not found.")
    ref.update(
        {
            "status": "ANSWERED",
            "answer_text": answer_text,
            "answer_memory_id": answer_memory_id,
            "answered_at": now,
        }
    )
    return ref.get().to_dict()


# ---------- Check-in Turns & Twin Chat Messages ----------


def record_checkin_turn(
    user_id: str,
    role: str,
    content_text: str,
    linked_pending_question_id: str | None = None,
    extracted_memory_ids: list[str] | None = None,
    audio_url: str | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = utc_now_iso()
    tid = f"chk_{uuid.uuid4().hex[:8]}"
    doc = {
        "id": tid,
        "user_id": user_id,
        "role": role,
        "content_text": content_text,
        "linked_pending_question_id": linked_pending_question_id,
        "extracted_memory_ids": extracted_memory_ids or [],
        "meta": meta or {},
        "audio_url": audio_url,
        "created_at": now,
    }
    _col("kv_checkin_turns").document(tid).set(doc)
    return doc


def list_checkin_turns(user_id: str, limit: int = 40) -> list[dict[str, Any]]:
    docs = [s.to_dict() for s in _col("kv_checkin_turns").where("user_id", "==", user_id).stream()]
    docs.sort(key=lambda x: x.get("created_at", ""))
    return docs[-limit:] if len(docs) > limit else docs


def record_chat_message(
    querier_user_id: str,
    target_owner_user_id: str,
    sender_role: str,
    resolved_tier: str,
    content_text: str,
    audio_url: str | None = None,
    used_memory_ids: list[str] | None = None,
    queued_question_id: str | None = None,
) -> dict[str, Any]:
    now = utc_now_iso()
    mid = f"msg_{uuid.uuid4().hex[:8]}"
    doc = {
        "id": mid,
        "querier_user_id": querier_user_id,
        "target_owner_user_id": target_owner_user_id,
        "sender_role": sender_role,
        "resolved_tier": resolved_tier,
        "content_text": content_text,
        "audio_url": audio_url,
        "used_memory_ids": used_memory_ids or [],
        "queued_question_id": queued_question_id,
        "created_at": now,
    }
    _col("kv_chat_messages").document(mid).set(doc)
    return doc


def list_chat_messages(querier_user_id: str, target_owner_user_id: str, limit: int = 60) -> list[dict[str, Any]]:
    docs = []
    for s in _col("kv_chat_messages").where("querier_user_id", "==", querier_user_id).stream():
        d = s.to_dict()
        if d.get("target_owner_user_id") == target_owner_user_id:
            docs.append(d)
    docs.sort(key=lambda x: x.get("created_at", ""))
    return docs[-limit:] if len(docs) > limit else docs


# ---------- Reminders & Push Subscriptions ----------


def get_reminder_settings(user_id: str) -> dict[str, Any]:
    now = utc_now_iso()
    ref = _col("kv_reminder_settings").document(user_id)
    snap = ref.get()
    if not snap.exists:
        doc = {
            "user_id": user_id,
            "enabled": True,
            "preferred_local_time": "20:00",
            "preferred_lens": "auto",
            "notify_on_peer_question": True,
            "last_sent_local_date": None,
            "updated_at": now,
        }
        ref.set(doc)
    else:
        doc = snap.to_dict()

    subs = list(_col("kv_push_subscriptions").where("user_id", "==", user_id).stream())
    doc["enabled"] = bool(doc.get("enabled", True))
    doc["notify_on_peer_question"] = bool(doc.get("notify_on_peer_question", True))
    doc["push_subscription_count"] = len(subs)
    return doc


def upsert_reminder_settings(
    user_id: str,
    enabled: bool,
    preferred_local_time: str,
    preferred_lens: str = "auto",
    notify_on_peer_question: bool = True,
    timezone_str: str | None = None,
) -> dict[str, Any]:
    now = utc_now_iso()
    if timezone_str:
        _col("kv_users").document(user_id).update({"timezone": timezone_str.strip()})
    ref = _col("kv_reminder_settings").document(user_id)
    prev = ref.get().to_dict() or {}
    ref.set(
        {
            "user_id": user_id,
            "enabled": bool(enabled),
            "preferred_local_time": preferred_local_time.strip(),
            "preferred_lens": preferred_lens.strip() or "auto",
            "notify_on_peer_question": bool(notify_on_peer_question),
            "last_sent_local_date": prev.get("last_sent_local_date"),
            "updated_at": now,
        }
    )
    return get_reminder_settings(user_id)


def mark_reminder_sent_for_date(user_id: str, local_date_str: str) -> None:
    _col("kv_reminder_settings").document(user_id).update(
        {"last_sent_local_date": local_date_str, "updated_at": utc_now_iso()}
    )


def list_enabled_reminder_users() -> list[dict[str, Any]]:
    users = {u["id"]: u for u in list_users()}
    out = []
    for s in _col("kv_reminder_settings").where("enabled", "==", True).stream():
        rs = s.to_dict()
        u = users.get(rs["user_id"])
        if not u:
            continue
        merged = dict(u)
        merged.update(
            {
                "preferred_local_time": rs.get("preferred_local_time", "20:00"),
                "preferred_lens": rs.get("preferred_lens", "auto"),
                "notify_on_peer_question": rs.get("notify_on_peer_question", True),
                "last_sent_local_date": rs.get("last_sent_local_date"),
            }
        )
        out.append(merged)
    return out


def save_push_subscription(
    user_id: str,
    endpoint: str,
    p256dh: str,
    auth: str,
    user_agent: str = "",
) -> dict[str, Any]:
    now = utc_now_iso()
    import hashlib

    doc_id = "push_" + hashlib.sha1(endpoint.encode("utf-8")).hexdigest()[:12]
    doc = {
        "id": doc_id,
        "user_id": user_id,
        "endpoint": endpoint,
        "p256dh": p256dh,
        "auth": auth,
        "user_agent": user_agent[:200],
        "created_at": now,
    }
    _col("kv_push_subscriptions").document(doc_id).set(doc)
    return doc


def list_push_subscriptions(user_id: str) -> list[dict[str, Any]]:
    docs = [s.to_dict() for s in _col("kv_push_subscriptions").where("user_id", "==", user_id).stream()]
    docs.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return docs


def delete_push_subscription_by_endpoint(endpoint: str) -> None:
    import hashlib

    doc_id = "push_" + hashlib.sha1(endpoint.encode("utf-8")).hexdigest()[:12]
    _col("kv_push_subscriptions").document(doc_id).delete()


def record_reminder_delivery(
    reminder_id: str,
    user_id: str,
    kind: str,
    title: str,
    body_preview: str,
    checkin_turn_id: str | None,
    deep_link_path: str,
    push_sent_count: int = 0,
) -> dict[str, Any]:
    now = utc_now_iso()
    doc = {
        "id": reminder_id,
        "user_id": user_id,
        "kind": kind,
        "title": title,
        "body_preview": body_preview,
        "checkin_turn_id": checkin_turn_id,
        "deep_link_path": deep_link_path,
        "push_sent_count": push_sent_count,
        "opened_at": None,
        "created_at": now,
    }
    _col("kv_reminder_deliveries").document(reminder_id).set(doc)
    return doc


def mark_reminder_opened(reminder_id: str) -> dict[str, Any] | None:
    ref = _col("kv_reminder_deliveries").document(reminder_id)
    snap = ref.get()
    if not snap.exists:
        return None
    d = snap.to_dict()
    if not d.get("opened_at"):
        now = utc_now_iso()
        ref.update({"opened_at": now})
        d["opened_at"] = now
    return d


def list_reminder_deliveries(user_id: str, limit: int = 12) -> list[dict[str, Any]]:
    docs = [s.to_dict() for s in _col("kv_reminder_deliveries").where("user_id", "==", user_id).stream()]
    docs.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return docs[:limit]


def list_unopened_peer_nudges(user_id: str, limit: int = 5) -> list[dict[str, Any]]:
    docs = [
        s.to_dict()
        for s in _col("kv_reminder_deliveries").where("user_id", "==", user_id).stream()
        if s.to_dict().get("kind") == "peer_question_nudge" and not s.to_dict().get("opened_at")
    ]
    docs.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return docs[:limit]
