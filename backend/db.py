"""SQLite persistence and hard-ACL data access layer for Voice Memory & Virtual Twin."""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("VMT_DATA_DIR", str(BASE_DIR / "data")))
DB_PATH = DATA_DIR / "voice_memory_twin.db"
AUDIO_DIR = DATA_DIR / "audio"
VOICE_SAMPLES_DIR = AUDIO_DIR / "samples"
TTS_CACHE_DIR = AUDIO_DIR / "tts"

VALID_TIERS = ("family", "close_friend", "friend", "colleague")
ALL_VISIBILITY_TIERS = ("family", "close_friend", "friend", "colleague", "private")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def ensure_dirs() -> None:
    for path in (DATA_DIR, AUDIO_DIR, VOICE_SAMPLES_DIR, TTS_CACHE_DIR):
        path.mkdir(parents=True, exist_ok=True)


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    ensure_dirs()
    conn = sqlite3.connect(str(DB_PATH), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                handle TEXT UNIQUE NOT NULL,
                display_name TEXT NOT NULL,
                password_hash TEXT NOT NULL DEFAULT '',
                role_subtitle TEXT NOT NULL DEFAULT '',
                location_area TEXT NOT NULL DEFAULT 'San Francisco, California, USA',
                avatar_color TEXT NOT NULL DEFAULT '#B85D3B',
                timezone TEXT NOT NULL DEFAULT 'America/Los_Angeles',
                preferred_lang TEXT NOT NULL DEFAULT 'bilingual',
                speaking_style_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS voice_profiles (
                user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                sample_wav_path TEXT,
                enrollment_phrase TEXT NOT NULL DEFAULT '',
                pitch_hz REAL NOT NULL DEFAULT 185.0,
                speaking_rate REAL NOT NULL DEFAULT 1.0,
                gender_hint TEXT NOT NULL DEFAULT 'female',
                matched_neural_voice TEXT NOT NULL DEFAULT 'zh-CN-XiaoxiaoMultilingualNeural',
                pitch_adjust TEXT NOT NULL DEFAULT '+0Hz',
                rate_adjust TEXT NOT NULL DEFAULT '+0%',
                is_enrolled INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS connections (
                id TEXT PRIMARY KEY,
                requester_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                addressee_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                status TEXT NOT NULL CHECK(status IN ('PENDING', 'APPROVED')),
                requester_initial_tier TEXT NOT NULL DEFAULT 'friend',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(requester_id, addressee_id)
            );

            CREATE TABLE IF NOT EXISTS relationship_edges (
                owner_user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                peer_user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                relationship_tier TEXT NOT NULL CHECK(
                    relationship_tier IN ('family', 'close_friend', 'friend', 'colleague')
                ),
                custom_note TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (owner_user_id, peer_user_id)
            );

            CREATE TABLE IF NOT EXISTS group_policies (
                owner_user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                tier TEXT NOT NULL CHECK(
                    tier IN ('family', 'close_friend', 'friend', 'colleague')
                ),
                tell_notes TEXT NOT NULL DEFAULT '',
                dont_tell_notes TEXT NOT NULL DEFAULT '',
                tone_style TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (owner_user_id, tier)
            );

            CREATE TABLE IF NOT EXISTS memories (
                id TEXT PRIMARY KEY,
                owner_user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                fact_summary TEXT NOT NULL,
                verbatim_quote TEXT NOT NULL DEFAULT '',
                topic TEXT NOT NULL DEFAULT 'daily_life',
                allowed_tiers_json TEXT NOT NULL DEFAULT '["family"]',
                keywords_json TEXT NOT NULL DEFAULT '[]',
                source TEXT NOT NULL DEFAULT 'checkin',
                occurred_at TEXT NOT NULL,
                valid_until TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pending_questions (
                id TEXT PRIMARY KEY,
                target_owner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                asked_by_user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                asker_tier_snapshot TEXT NOT NULL,
                question_text TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('PENDING', 'ANSWERED', 'DISMISSED')) DEFAULT 'PENDING',
                answer_text TEXT,
                answer_memory_id TEXT REFERENCES memories(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL,
                answered_at TEXT
            );

            CREATE TABLE IF NOT EXISTS checkin_turns (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                role TEXT NOT NULL CHECK(role IN ('interviewer', 'user')),
                content_text TEXT NOT NULL,
                linked_pending_question_id TEXT REFERENCES pending_questions(id) ON DELETE SET NULL,
                extracted_memory_ids_json TEXT NOT NULL DEFAULT '[]',
                meta_json TEXT NOT NULL DEFAULT '{}',
                audio_url TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chat_messages (
                id TEXT PRIMARY KEY,
                querier_user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                target_owner_user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                sender_role TEXT NOT NULL CHECK(sender_role IN ('querier', 'twin')),
                resolved_tier TEXT NOT NULL,
                content_text TEXT NOT NULL,
                audio_url TEXT,
                used_memory_ids_json TEXT NOT NULL DEFAULT '[]',
                queued_question_id TEXT REFERENCES pending_questions(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS reminder_settings (
                user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                enabled INTEGER NOT NULL DEFAULT 1,
                preferred_local_time TEXT NOT NULL DEFAULT '20:00',
                preferred_lens TEXT NOT NULL DEFAULT 'auto',
                notify_on_peer_question INTEGER NOT NULL DEFAULT 1,
                last_sent_local_date TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS push_subscriptions (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                endpoint TEXT UNIQUE NOT NULL,
                p256dh TEXT NOT NULL,
                auth TEXT NOT NULL,
                user_agent TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS reminder_deliveries (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                body_preview TEXT NOT NULL,
                checkin_turn_id TEXT REFERENCES checkin_turns(id) ON DELETE SET NULL,
                deep_link_path TEXT NOT NULL,
                push_sent_count INTEGER NOT NULL DEFAULT 0,
                opened_at TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS system_config (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL
            );
            """
        )
        # Safe forward-migrations for existing SQLite files
        user_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "location_area" not in user_cols:
            conn.execute(
                "ALTER TABLE users ADD COLUMN location_area TEXT NOT NULL DEFAULT 'San Francisco, California, USA'"
            )
        if "password_hash" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN password_hash TEXT NOT NULL DEFAULT ''")
        turn_cols = {r["name"] for r in conn.execute("PRAGMA table_info(checkin_turns)").fetchall()}
        if "meta_json" not in turn_cols:
            conn.execute("ALTER TABLE checkin_turns ADD COLUMN meta_json TEXT NOT NULL DEFAULT '{}'")


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return dict(row)


def list_users() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT u.*,
                   vp.is_enrolled,
                   vp.matched_neural_voice,
                   vp.pitch_hz,
                   vp.speaking_rate,
                   vp.pitch_adjust,
                   vp.rate_adjust,
                   vp.gender_hint,
                   vp.enrollment_phrase,
                   vp.sample_wav_path
            FROM users u
            LEFT JOIN voice_profiles vp ON vp.user_id = u.id
            ORDER BY u.created_at ASC
            """
        ).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            d.pop("password_hash", None)
            d["speaking_style"] = json.loads(d.pop("speaking_style_json", "{}") or "{}")
            d["has_sample_wav"] = bool(d.get("sample_wav_path") and Path(d["sample_wav_path"]).exists())
            d.pop("sample_wav_path", None)
            result.append(d)
        return result


def get_user(user_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT u.*,
                   vp.is_enrolled,
                   vp.matched_neural_voice,
                   vp.pitch_hz,
                   vp.speaking_rate,
                   vp.pitch_adjust,
                   vp.rate_adjust,
                   vp.gender_hint,
                   vp.enrollment_phrase,
                   vp.sample_wav_path
            FROM users u
            LEFT JOIN voice_profiles vp ON vp.user_id = u.id
            WHERE u.id = ?
            """,
            (user_id,),
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d.pop("password_hash", None)
        d["speaking_style"] = json.loads(d.pop("speaking_style_json", "{}") or "{}")
        d["has_sample_wav"] = bool(d.get("sample_wav_path") and Path(d["sample_wav_path"]).exists())
        return d


def get_user_by_handle(handle: str) -> dict[str, Any] | None:
    clean = handle.strip().lower()
    with get_conn() as conn:
        row = conn.execute("SELECT id, password_hash FROM users WHERE lower(handle) = ?", (clean,)).fetchone()
        if not row:
            return None
        user = get_user(row["id"])
        if not user:
            return None
        return {"user": user, "password_hash": row["password_hash"] or ""}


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
    with get_conn() as conn:
        existing = conn.execute("SELECT id FROM users WHERE lower(handle) = ?", (clean_handle,)).fetchone()
        if existing:
            user_id = existing["id"]
        else:
            user_id = f"user_{uuid.uuid4().hex[:8]}"
            conn.execute(
                """
                INSERT INTO users (
                    id, handle, display_name, password_hash, role_subtitle, location_area, avatar_color,
                    timezone, preferred_lang, speaking_style_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    clean_handle,
                    display_name,
                    password_hash,
                    role_subtitle,
                    location_area,
                    avatar_color,
                    timezone_str,
                    preferred_lang,
                    json.dumps(speaking_style or {}, ensure_ascii=False),
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO voice_profiles (
                    user_id, gender_hint, matched_neural_voice, is_enrolled, updated_at
                ) VALUES (?, ?, ?, 0, ?)
                """,
                (user_id, gender_hint, matched_voice, now),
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
                conn.execute(
                    """
                    INSERT INTO group_policies (
                        owner_user_id, tier, tell_notes, dont_tell_notes, tone_style, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (user_id, tier, tell_n, dont_n, tone_s, now),
                )
    user = get_user(user_id)
    assert user is not None
    return user


def update_user_language(user_id: str, preferred_lang: str) -> dict[str, Any]:
    lang = preferred_lang.strip().lower()
    if lang not in ("en", "zh", "bilingual"):
        raise ValueError("preferred_lang must be 'en', 'zh', or 'bilingual'.")
    with get_conn() as conn:
        cur = conn.execute("UPDATE users SET preferred_lang = ? WHERE id = ?", (lang, user_id))
        if cur.rowcount == 0:
            raise ValueError("User not found.")
    user = get_user(user_id)
    assert user is not None
    return user


def get_connection_between(user_a: str, user_b: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT * FROM connections
            WHERE (requester_id = ? AND addressee_id = ?)
               OR (requester_id = ? AND addressee_id = ?)
            """,
            (user_a, user_b, user_b, user_a),
        ).fetchone()
        return row_to_dict(row)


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
    with get_conn() as conn:
        if existing:
            conn_id = existing["id"]
        else:
            conn_id = f"conn_{uuid.uuid4().hex[:8]}"
            conn.execute(
                """
                INSERT INTO connections (
                    id, requester_id, addressee_id, status, requester_initial_tier, created_at, updated_at
                ) VALUES (?, ?, ?, 'PENDING', ?, ?, ?)
                """,
                (conn_id, requester_id, addressee_id, requester_tier, now, now),
            )
        # Requester immediately defines how THEY view addressee
        conn.execute(
            """
            INSERT INTO relationship_edges (owner_user_id, peer_user_id, relationship_tier, custom_note, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(owner_user_id, peer_user_id) DO UPDATE SET
                relationship_tier = excluded.relationship_tier,
                custom_note = excluded.custom_note,
                updated_at = excluded.updated_at
            """,
            (requester_id, addressee_id, requester_tier, custom_note, now),
        )
        row = conn.execute("SELECT * FROM connections WHERE id = ?", (conn_id,)).fetchone()
        return dict(row)


def approve_connection(
    connection_id: str,
    approver_id: str,
    approver_tier: str,
    custom_note: str = "",
) -> dict[str, Any]:
    if approver_tier not in VALID_TIERS:
        raise ValueError(f"Invalid relationship tier: {approver_tier}")
    now = utc_now_iso()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM connections WHERE id = ?", (connection_id,)).fetchone()
        if not row:
            raise ValueError("Connection request not found.")
        if row["addressee_id"] != approver_id:
            raise ValueError("Only the invited user can approve this connection.")
        peer_id = row["requester_id"]
        conn.execute(
            "UPDATE connections SET status = 'APPROVED', updated_at = ? WHERE id = ?",
            (now, connection_id),
        )
        conn.execute(
            """
            INSERT INTO relationship_edges (owner_user_id, peer_user_id, relationship_tier, custom_note, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(owner_user_id, peer_user_id) DO UPDATE SET
                relationship_tier = excluded.relationship_tier,
                custom_note = excluded.custom_note,
                updated_at = excluded.updated_at
            """,
            (approver_id, peer_id, approver_tier, custom_note, now),
        )
        updated = conn.execute("SELECT * FROM connections WHERE id = ?", (connection_id,)).fetchone()
        return dict(updated)


def upsert_relationship_edge(
    owner_user_id: str,
    peer_user_id: str,
    relationship_tier: str,
    custom_note: str = "",
) -> dict[str, Any]:
    if relationship_tier not in VALID_TIERS:
        raise ValueError(f"Invalid tier: {relationship_tier}")
    now = utc_now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO relationship_edges (owner_user_id, peer_user_id, relationship_tier, custom_note, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(owner_user_id, peer_user_id) DO UPDATE SET
                relationship_tier = excluded.relationship_tier,
                custom_note = excluded.custom_note,
                updated_at = excluded.updated_at
            """,
            (owner_user_id, peer_user_id, relationship_tier, custom_note, now),
        )
        row = conn.execute(
            "SELECT * FROM relationship_edges WHERE owner_user_id = ? AND peer_user_id = ?",
            (owner_user_id, peer_user_id),
        ).fetchone()
        return dict(row)


def list_social_graph_for_user(user_id: str) -> dict[str, Any]:
    """Return approved peers (with MY label for them; NEVER leaks their private label for me in ACL logic,
    though for prototype inspection we also show the demo asymmetry indicator clearly)."""
    all_users = {u["id"]: u for u in list_users()}
    with get_conn() as conn:
        conns = conn.execute(
            """
            SELECT * FROM connections
            WHERE requester_id = ? OR addressee_id = ?
            ORDER BY updated_at DESC
            """,
            (user_id, user_id),
        ).fetchall()
        edges = conn.execute(
            "SELECT * FROM relationship_edges WHERE owner_user_id = ? OR peer_user_id = ?",
            (user_id, user_id),
        ).fetchall()

    edge_map = {(e["owner_user_id"], e["peer_user_id"]): dict(e) for e in edges}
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


def get_group_policies(owner_user_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM group_policies WHERE owner_user_id = ?",
            (owner_user_id,),
        ).fetchall()
        by_tier = {r["tier"]: dict(r) for r in rows}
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
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO group_policies (owner_user_id, tier, tell_notes, dont_tell_notes, tone_style, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(owner_user_id, tier) DO UPDATE SET
                tell_notes = excluded.tell_notes,
                dont_tell_notes = excluded.dont_tell_notes,
                tone_style = excluded.tone_style,
                updated_at = excluded.updated_at
            """,
            (owner_user_id, tier, tell_notes.strip(), dont_tell_notes.strip(), tone_style.strip(), now),
        )
        row = conn.execute(
            "SELECT * FROM group_policies WHERE owner_user_id = ? AND tier = ?",
            (owner_user_id, tier),
        ).fetchone()
        return dict(row)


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
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO memories (
                id, owner_user_id, fact_summary, verbatim_quote, topic,
                allowed_tiers_json, keywords_json, source, occurred_at, valid_until, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mem_id,
                owner_user_id,
                fact_summary.strip(),
                verbatim_quote.strip(),
                topic,
                json.dumps(tiers, ensure_ascii=False),
                json.dumps(keywords or [], ensure_ascii=False),
                source,
                occurred_at or now,
                valid_until,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM memories WHERE id = ?", (mem_id,)).fetchone()
        return _hydrate_memory(dict(row))


def _hydrate_memory(d: dict[str, Any]) -> dict[str, Any]:
    d["allowed_tiers"] = json.loads(d.pop("allowed_tiers_json", "[]") or "[]")
    d["keywords"] = json.loads(d.pop("keywords_json", "[]") or "[]")
    return d


def list_owner_memories(owner_user_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM memories WHERE owner_user_id = ? ORDER BY occurred_at DESC, created_at DESC",
            (owner_user_id,),
        ).fetchall()
        return [_hydrate_memory(dict(r)) for r in rows]


def update_memory_tiers(owner_user_id: str, memory_id: str, allowed_tiers: list[str]) -> dict[str, Any]:
    tiers = [t for t in allowed_tiers if t in ALL_VISIBILITY_TIERS]
    if not tiers:
        tiers = ["private"]
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE memories SET allowed_tiers_json = ? WHERE id = ? AND owner_user_id = ?",
            (json.dumps(tiers, ensure_ascii=False), memory_id, owner_user_id),
        )
        if cur.rowcount == 0:
            raise ValueError("Memory not found.")
        row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return _hydrate_memory(dict(row))


def delete_memory(owner_user_id: str, memory_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM memories WHERE id = ? AND owner_user_id = ?", (memory_id, owner_user_id))


def resolve_owner_view_of_querier(owner_user_id: str, querier_user_id: str) -> dict[str, Any]:
    """CRITICAL PRIVACY BOUNDARY:
    Always resolves how the MEMORY OWNER classifies the QUERIER (Edge[Owner -> Querier]),
    never how the querier classifies the owner."""
    conn_record = get_connection_between(owner_user_id, querier_user_id)
    if not conn_record or conn_record["status"] != "APPROVED":
        raise PermissionError("Users do not have an approved connection.")

    with get_conn() as conn:
        edge = conn.execute(
            """
            SELECT relationship_tier, custom_note
            FROM relationship_edges
            WHERE owner_user_id = ? AND peer_user_id = ?
            """,
            (owner_user_id, querier_user_id),
        ).fetchone()
        if not edge:
            raise PermissionError("Memory owner has not assigned a relationship tier to this peer.")
        tier = edge["relationship_tier"]
        policy = conn.execute(
            "SELECT * FROM group_policies WHERE owner_user_id = ? AND tier = ?",
            (owner_user_id, tier),
        ).fetchone()
        return {
            "tier": tier,
            "edge_custom_note": edge["custom_note"] or "",
            "policy": dict(policy) if policy else {
                "tier": tier,
                "tell_notes": "",
                "dont_tell_notes": "",
                "tone_style": "",
            },
        }


def get_permitted_memories_for_querier(
    owner_user_id: str,
    querier_user_id: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Hard DB-level ACL filter: loads ONLY memories where Owner's tier for Querier is in allowed_tiers."""
    access_ctx = resolve_owner_view_of_querier(owner_user_id, querier_user_id)
    resolved_tier = access_ctx["tier"]

    with get_conn() as conn:
        # Use SQLite json_each to filter strictly inside SQL before data reaches Python/LLM prompt
        rows = conn.execute(
            """
            SELECT DISTINCT m.*
            FROM memories m, json_each(m.allowed_tiers_json) je
            WHERE m.owner_user_id = ?
              AND je.value = ?
            ORDER BY m.occurred_at DESC, m.created_at DESC
            """,
            (owner_user_id, resolved_tier),
        ).fetchall()

    permitted = [_hydrate_memory(dict(r)) for r in rows]
    return access_ctx, permitted


def create_pending_question(
    target_owner_id: str,
    asked_by_user_id: str,
    asker_tier_snapshot: str,
    question_text: str,
) -> dict[str, Any]:
    now = utc_now_iso()
    with get_conn() as conn:
        # Deduplicate identical pending question from the same asker
        existing = conn.execute(
            """
            SELECT * FROM pending_questions
            WHERE target_owner_id = ? AND asked_by_user_id = ?
              AND status = 'PENDING' AND lower(trim(question_text)) = lower(trim(?))
            """,
            (target_owner_id, asked_by_user_id, question_text),
        ).fetchone()
        if existing:
            return dict(existing)

        qid = f"pq_{uuid.uuid4().hex[:8]}"
        conn.execute(
            """
            INSERT INTO pending_questions (
                id, target_owner_id, asked_by_user_id, asker_tier_snapshot, question_text, status, created_at
            ) VALUES (?, ?, ?, ?, ?, 'PENDING', ?)
            """,
            (qid, target_owner_id, asked_by_user_id, asker_tier_snapshot, question_text.strip(), now),
        )
        row = conn.execute("SELECT * FROM pending_questions WHERE id = ?", (qid,)).fetchone()
        return dict(row)


def list_pending_questions_for_owner(
    target_owner_id: str,
    status: str | None = "PENDING",
) -> list[dict[str, Any]]:
    with get_conn() as conn:
        if status:
            rows = conn.execute(
                """
                SELECT pq.*, u.display_name AS asker_name, u.avatar_color AS asker_color
                FROM pending_questions pq
                JOIN users u ON u.id = pq.asked_by_user_id
                WHERE pq.target_owner_id = ? AND pq.status = ?
                ORDER BY pq.created_at ASC
                """,
                (target_owner_id, status),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT pq.*, u.display_name AS asker_name, u.avatar_color AS asker_color
                FROM pending_questions pq
                JOIN users u ON u.id = pq.asked_by_user_id
                WHERE pq.target_owner_id = ?
                ORDER BY pq.created_at DESC
                """,
                (target_owner_id,),
            ).fetchall()
        return [dict(r) for r in rows]


def list_answered_loopbacks_for_thread(querier_id: str, target_owner_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT pq.*, m.fact_summary, m.allowed_tiers_json
            FROM pending_questions pq
            LEFT JOIN memories m ON m.id = pq.answer_memory_id
            WHERE pq.asked_by_user_id = ? AND pq.target_owner_id = ? AND pq.status = 'ANSWERED'
            ORDER BY pq.answered_at DESC
            """,
            (querier_id, target_owner_id),
        ).fetchall()
        results = []
        # Still verify the answer memory is permitted for querier's current tier!
        try:
            access_ctx = resolve_owner_view_of_querier(target_owner_id, querier_id)
            cur_tier = access_ctx["tier"]
        except PermissionError:
            return []
        for r in rows:
            d = dict(r)
            tiers = json.loads(d.pop("allowed_tiers_json", "[]") or "[]")
            if not d.get("answer_memory_id") or cur_tier in tiers:
                results.append(d)
        return results


def mark_pending_question_answered(
    question_id: str,
    owner_user_id: str,
    answer_text: str,
    answer_memory_id: str | None,
) -> dict[str, Any]:
    now = utc_now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE pending_questions
            SET status = 'ANSWERED', answer_text = ?, answer_memory_id = ?, answered_at = ?
            WHERE id = ? AND target_owner_id = ?
            """,
            (answer_text, answer_memory_id, now, question_id, owner_user_id),
        )
        row = conn.execute("SELECT * FROM pending_questions WHERE id = ?", (question_id,)).fetchone()
        return dict(row)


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
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO voice_profiles (
                user_id, sample_wav_path, enrollment_phrase, pitch_hz, speaking_rate,
                gender_hint, matched_neural_voice, pitch_adjust, rate_adjust, is_enrolled, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                sample_wav_path = COALESCE(excluded.sample_wav_path, voice_profiles.sample_wav_path),
                enrollment_phrase = excluded.enrollment_phrase,
                pitch_hz = excluded.pitch_hz,
                speaking_rate = excluded.speaking_rate,
                gender_hint = excluded.gender_hint,
                matched_neural_voice = excluded.matched_neural_voice,
                pitch_adjust = excluded.pitch_adjust,
                rate_adjust = excluded.rate_adjust,
                is_enrolled = 1,
                updated_at = excluded.updated_at
            """,
            (
                user_id,
                sample_wav_path,
                enrollment_phrase,
                pitch_hz,
                speaking_rate,
                gender_hint,
                matched_neural_voice,
                pitch_adjust,
                rate_adjust,
                now,
            ),
        )
    user = get_user(user_id)
    assert user is not None
    return user


def update_user_location(user_id: str, location_area: str) -> dict[str, Any]:
    clean_loc = location_area.strip() or "San Francisco, California, USA"
    with get_conn() as conn:
        conn.execute(
            "UPDATE users SET location_area = ? WHERE id = ?",
            (clean_loc, user_id),
        )
    user = get_user(user_id)
    if not user:
        raise ValueError("User not found.")
    return user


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
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO checkin_turns (
                id, user_id, role, content_text, linked_pending_question_id,
                extracted_memory_ids_json, meta_json, audio_url, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tid,
                user_id,
                role,
                content_text,
                linked_pending_question_id,
                json.dumps(extracted_memory_ids or []),
                json.dumps(meta or {}, ensure_ascii=False),
                audio_url,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM checkin_turns WHERE id = ?", (tid,)).fetchone()
        d = dict(row)
        d["extracted_memory_ids"] = json.loads(d.pop("extracted_memory_ids_json", "[]"))
        d["meta"] = json.loads(d.pop("meta_json", "{}") or "{}")
        return d


def list_checkin_turns(user_id: str, limit: int = 40) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM checkin_turns
            WHERE user_id = ?
            ORDER BY created_at ASC
            LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["extracted_memory_ids"] = json.loads(d.pop("extracted_memory_ids_json", "[]"))
            d["meta"] = json.loads(d.pop("meta_json", "{}") or "{}")
            out.append(d)
        return out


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
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO chat_messages (
                id, querier_user_id, target_owner_user_id, sender_role,
                resolved_tier, content_text, audio_url, used_memory_ids_json, queued_question_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mid,
                querier_user_id,
                target_owner_user_id,
                sender_role,
                resolved_tier,
                content_text,
                audio_url,
                json.dumps(used_memory_ids or []),
                queued_question_id,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM chat_messages WHERE id = ?", (mid,)).fetchone()
        d = dict(row)
        d["used_memory_ids"] = json.loads(d.pop("used_memory_ids_json", "[]"))
        return d


def list_chat_messages(querier_user_id: str, target_owner_user_id: str, limit: int = 60) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM chat_messages
            WHERE querier_user_id = ? AND target_owner_user_id = ?
            ORDER BY created_at ASC
            LIMIT ?
            """,
            (querier_user_id, target_owner_user_id, limit),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(row_to_dict(r) or {})
            d["used_memory_ids"] = json.loads(d.pop("used_memory_ids_json", "[]"))
            out.append(d)
        return out


# ---------- Daily Check-In Reminders & Web Push Subscriptions ----------


def get_reminder_settings(user_id: str) -> dict[str, Any]:
    now = utc_now_iso()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM reminder_settings WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            conn.execute(
                """
                INSERT INTO reminder_settings (
                    user_id, enabled, preferred_local_time, preferred_lens, notify_on_peer_question, updated_at
                ) VALUES (?, 1, '20:00', 'auto', 1, ?)
                """,
                (user_id, now),
            )
            row = conn.execute("SELECT * FROM reminder_settings WHERE user_id = ?", (user_id,)).fetchone()
        sub_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM push_subscriptions WHERE user_id = ?",
            (user_id,),
        ).fetchone()["cnt"]
        d = dict(row)
        d["enabled"] = bool(d["enabled"])
        d["notify_on_peer_question"] = bool(d["notify_on_peer_question"])
        d["push_subscription_count"] = int(sub_count)
        return d


def upsert_reminder_settings(
    user_id: str,
    enabled: bool,
    preferred_local_time: str,
    preferred_lens: str = "auto",
    notify_on_peer_question: bool = True,
    timezone_str: str | None = None,
) -> dict[str, Any]:
    now = utc_now_iso()
    with get_conn() as conn:
        if timezone_str:
            conn.execute("UPDATE users SET timezone = ? WHERE id = ?", (timezone_str.strip(), user_id))
        conn.execute(
            """
            INSERT INTO reminder_settings (
                user_id, enabled, preferred_local_time, preferred_lens, notify_on_peer_question, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                enabled = excluded.enabled,
                preferred_local_time = excluded.preferred_local_time,
                preferred_lens = excluded.preferred_lens,
                notify_on_peer_question = excluded.notify_on_peer_question,
                updated_at = excluded.updated_at
            """,
            (
                user_id,
                1 if enabled else 0,
                preferred_local_time.strip(),
                preferred_lens.strip() or "auto",
                1 if notify_on_peer_question else 0,
                now,
            ),
        )
    return get_reminder_settings(user_id)


def mark_reminder_sent_for_date(user_id: str, local_date_str: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE reminder_settings SET last_sent_local_date = ?, updated_at = ? WHERE user_id = ?",
            (local_date_str, utc_now_iso(), user_id),
        )


def list_enabled_reminder_users() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT u.*, rs.preferred_local_time, rs.preferred_lens,
                   rs.notify_on_peer_question, rs.last_sent_local_date
            FROM reminder_settings rs
            JOIN users u ON u.id = rs.user_id
            WHERE rs.enabled = 1
            """
        ).fetchall()
        return [dict(r) for r in rows]


def save_push_subscription(
    user_id: str,
    endpoint: str,
    p256dh: str,
    auth: str,
    user_agent: str = "",
) -> dict[str, Any]:
    now = utc_now_iso()
    sid = f"push_{uuid.uuid4().hex[:8]}"
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO push_subscriptions (id, user_id, endpoint, p256dh, auth, user_agent, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(endpoint) DO UPDATE SET
                user_id = excluded.user_id,
                p256dh = excluded.p256dh,
                auth = excluded.auth,
                user_agent = excluded.user_agent
            """,
            (sid, user_id, endpoint, p256dh, auth, user_agent[:200], now),
        )
        row = conn.execute("SELECT * FROM push_subscriptions WHERE endpoint = ?", (endpoint,)).fetchone()
        return dict(row)


def list_push_subscriptions(user_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM push_subscriptions WHERE user_id = ? ORDER BY created_at DESC",
            (user_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def delete_push_subscription_by_endpoint(endpoint: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))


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
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO reminder_deliveries (
                id, user_id, kind, title, body_preview, checkin_turn_id,
                deep_link_path, push_sent_count, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                reminder_id,
                user_id,
                kind,
                title,
                body_preview,
                checkin_turn_id,
                deep_link_path,
                push_sent_count,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM reminder_deliveries WHERE id = ?", (reminder_id,)).fetchone()
        return dict(row)


def mark_reminder_opened(reminder_id: str) -> dict[str, Any] | None:
    now = utc_now_iso()
    with get_conn() as conn:
        conn.execute(
            "UPDATE reminder_deliveries SET opened_at = COALESCE(opened_at, ?) WHERE id = ?",
            (now, reminder_id),
        )
        row = conn.execute("SELECT * FROM reminder_deliveries WHERE id = ?", (reminder_id,)).fetchone()
        return row_to_dict(row)


def list_reminder_deliveries(user_id: str, limit: int = 12) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM reminder_deliveries
            WHERE user_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def list_unopened_peer_nudges(user_id: str, limit: int = 5) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM reminder_deliveries
            WHERE user_id = ? AND kind = 'peer_question_nudge' AND opened_at IS NULL
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def get_system_config(key: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT value_json FROM system_config WHERE key = ?", (key,)).fetchone()
        if not row:
            return None
        return json.loads(row["value_json"])


def set_system_config(key: str, value: dict[str, Any]) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO system_config (key, value_json) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
            """,
            (key, json.dumps(value, ensure_ascii=False)),
        )


def active_storage_backend() -> str:
    from . import firestore_db

    return "firebase_firestore" if firestore_db.is_firestore_configured() else "sqlite"


def _wrap_firestore_dispatch() -> None:
    from . import firestore_db

    _sqlite_impls = {
        name: globals()[name]
        for name in (
            "init_db",
            "get_system_config",
            "set_system_config",
            "list_users",
            "get_user",
            "get_user_by_handle",
            "search_directory",
            "create_user",
            "update_user_location",
            "update_user_language",
            "save_voice_profile",
            "get_connection_between",
            "request_connection",
            "approve_connection",
            "upsert_relationship_edge",
            "list_social_graph_for_user",
            "get_group_policies",
            "update_group_policy",
            "add_memory",
            "list_owner_memories",
            "update_memory_tiers",
            "delete_memory",
            "resolve_owner_view_of_querier",
            "get_permitted_memories_for_querier",
            "create_pending_question",
            "list_pending_questions_for_owner",
            "list_answered_loopbacks_for_thread",
            "mark_pending_question_answered",
            "record_checkin_turn",
            "list_checkin_turns",
            "record_chat_message",
            "list_chat_messages",
            "get_reminder_settings",
            "upsert_reminder_settings",
            "mark_reminder_sent_for_date",
            "list_enabled_reminder_users",
            "save_push_subscription",
            "list_push_subscriptions",
            "delete_push_subscription_by_endpoint",
            "record_reminder_delivery",
            "mark_reminder_opened",
            "list_reminder_deliveries",
            "list_unopened_peer_nudges",
        )
    }

    for fn_name, sqlite_fn in _sqlite_impls.items():
        fs_fn = getattr(firestore_db, fn_name)

        def _make_dispatcher(s_fn: Any, f_fn: Any) -> Any:
            def _dispatch(*args: Any, **kwargs: Any) -> Any:
                if firestore_db.is_firestore_configured():
                    return f_fn(*args, **kwargs)
                return s_fn(*args, **kwargs)

            _dispatch.__name__ = s_fn.__name__
            _dispatch.__doc__ = s_fn.__doc__
            return _dispatch

        globals()[fn_name] = _make_dispatcher(sqlite_fn, fs_fn)


_wrap_firestore_dispatch()



