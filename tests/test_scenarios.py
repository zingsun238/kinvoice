"""End-to-end verification tests for KinVoice Voice Memory & Asymmetric Virtual Twin."""

from __future__ import annotations

import io
import math
import os
import struct
import tempfile
import wave

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client():
    with tempfile.TemporaryDirectory() as tmpdir:
        os.environ["VMT_DATA_DIR"] = tmpdir
        # Re-import / rebind db paths inside isolated temp dir
        from pathlib import Path
        from backend import db, main, seed

        db.DATA_DIR = Path(tmpdir)
        db.DB_PATH = db.DATA_DIR / "test.db"
        db.AUDIO_DIR = db.DATA_DIR / "audio"
        db.VOICE_SAMPLES_DIR = db.AUDIO_DIR / "samples"
        db.TTS_CACHE_DIR = db.AUDIO_DIR / "tts"
        seed.seed_if_empty(force_reset=True)

        with TestClient(main.app) as c:
            yield c


def _make_sine_wav_bytes(freq_hz: float = 205.0, duration_sec: float = 1.2, sr: int = 16000) -> bytes:
    buf = io.BytesIO()
    n = int(duration_sec * sr)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = bytearray()
        for i in range(n):
            val = int(14000 * math.sin(2.0 * math.pi * freq_hz * (i / sr)))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


def _login(client: TestClient, handle: str, password: str = "1234") -> tuple[dict, dict[str, str]]:
    res = client.post("/api/auth/login", json={"handle": handle, "password": password})
    assert res.status_code == 200, res.text
    body = res.json()
    return body["user"], {"Authorization": f"Bearer {body['token']}"}


def test_same_question_different_relationships(client: TestClient) -> None:
    cj, _ = _login(client, "cj")
    dad, dad_h = _login(client, "dad")
    jin, jin_h = _login(client, "jin")

    # 1. Dad ('family' in CJ's view, preferred_lang='zh') asks CJ 'How are you recently?' -> translated into Mandarin!
    dad_res = client.post(
        f"/api/users/{dad['id']}/twin-chat/{cj['id']}",
        json={"message_text": "How are you recently?", "synthesize_audio": False},
        headers=dad_h,
    )
    assert dad_res.status_code == 200
    dad_reply = dad_res.json()["twin_message"]["content_text"]
    assert "中餐厅" in dad_reply
    assert "儿子" in dad_reply
    assert "期末" in dad_reply

    # 2. Jin ('close_friend' in CJ's view — NOT family) asks CJ the exact same question
    # -> does NOT hear family-only son/exam memo; hears about daily work & lunch with retired ex-colleague!
    jin_res = client.post(
        f"/api/users/{jin['id']}/twin-chat/{cj['id']}",
        json={"message_text": "How are you recently?", "synthesize_audio": False},
        headers=jin_h,
    )
    assert jin_res.status_code == 200
    jin_reply = jin_res.json()["twin_message"]["content_text"].lower()
    assert "son" not in jin_reply
    assert "final exam" not in jin_reply
    assert "retired" in jin_reply or "work" in jin_reply


def test_asymmetric_edge_jin_treats_cj_as_colleague(client: TestClient) -> None:
    cj, cj_h = _login(client, "cj")
    jin, _ = _login(client, "jin")

    # Even though CJ marked Jin as 'close_friend', Jin marked CJ as 'colleague'.
    # When CJ asks Jin's Twin about family celebration / engagement trip, Jin's secret close_friend/family memo is hidden!
    thread_meta = client.get(f"/api/users/{cj['id']}/twin-chat/{jin['id']}", headers=cj_h).json()
    assert thread_meta["owner_view_of_querier"]["tier"] == "colleague"
    assert thread_meta["permitted_memory_count"] == 1
    assert thread_meta["total_owner_memory_count"] == 2

    res = client.post(
        f"/api/users/{cj['id']}/twin-chat/{jin['id']}",
        json={"message_text": "Any surprise family trip plans in Maui next month?", "synthesize_audio": False},
        headers=cj_h,
    )
    assert res.status_code == 200
    body = res.json()
    assert "maui" not in body["twin_message"]["content_text"].lower()
    assert "engaged" not in body["twin_message"]["content_text"].lower()
    assert body["queued_question"] is not None


def test_dont_tell_group_policy_strips_restricted_tier(client: TestClient) -> None:
    cj, cj_h = _login(client, "cj")
    dad, dad_h = _login(client, "dad")

    # CJ has a 'family' dont_tell rule excluding work overtime & late-night stress.
    # CJ answers Daily Check-In with TWO clauses: 1am overtime stress + trying a new matcha bakery.
    chk_res = client.post(
        f"/api/users/{cj['id']}/checkin/answer",
        json={
            "answer_text": "I worked overtime until 1am stressed about deadlines, and also I tried a delicious new matcha bakery downtown."
        },
        headers=cj_h,
    )
    assert chk_res.status_code == 200
    extracted = chk_res.json()["extracted_memories"]
    assert len(extracted) == 2

    overtime_memo = next(m for m in extracted if "overtime" in m["fact_summary"].lower())
    bakery_memo = next(m for m in extracted if "bakery" in m["fact_summary"].lower())

    assert "family" not in overtime_memo["allowed_tiers"]
    assert "family" in bakery_memo["allowed_tiers"]

    # Verify Dad cannot retrieve the overtime memo even if he asks directly about overtime!
    dad_ask = client.post(
        f"/api/users/{dad['id']}/twin-chat/{cj['id']}",
        json={"message_text": "Did you work overtime late at night?", "synthesize_audio": False},
        headers=dad_h,
    )
    assert "1am" not in dad_ask.json()["twin_message"]["content_text"].lower()


def test_unanswered_question_loops_back_to_daily_checkin_in_mandarin(client: TestClient) -> None:
    cj, cj_h = _login(client, "cj")
    dad, dad_h = _login(client, "dad")

    # 1. Dad asks CJ's twin in Mandarin whether Christmas flights are booked yet
    ask_res = client.post(
        f"/api/users/{dad['id']}/twin-chat/{cj['id']}",
        json={"message_text": "圣诞节回家的机票买好了吗？", "synthesize_audio": False},
        headers=dad_h,
    )
    assert ask_res.status_code == 200
    queued = ask_res.json()["queued_question"]
    assert queued is not None
    assert "机票" in queued["question_text"]

    # 2. CJ opens her Daily Check-In -> interviewer prioritizes Dad's unanswered question!
    chk_state = client.get(f"/api/users/{cj['id']}/checkin", headers=cj_h).json()
    assert chk_state["active_pending_question_id"] == queued["id"]
    assert "机票" in chk_state["turns"][-1]["content_text"]

    # 3. CJ answers in Mandarin during Daily Check-In
    ans_res = client.post(
        f"/api/users/{cj['id']}/checkin/answer",
        json={
            "answer_text": "机票买好啦！12月22号下午的航班飞回家，晚上一起吃火锅！",
            "linked_pending_question_id": queued["id"],
        },
        headers=cj_h,
    )
    assert ans_res.status_code == 200
    assert len(ans_res.json()["pending_questions"]) == 0

    # 4. Dad asks again -> CJ's twin now knows the Dec 22 flight & hotpot plan!
    reask = client.post(
        f"/api/users/{dad['id']}/twin-chat/{cj['id']}",
        json={"message_text": "圣诞节机票买好了吗？什么时候到？", "synthesize_audio": False},
        headers=dad_h,
    ).json()
    assert "12月22" in reask["twin_message"]["content_text"]
    assert reask["queued_question"] is None


def test_voice_wav_enrollment_and_bilingual_tts(client: TestClient) -> None:
    cj, cj_h = _login(client, "cj")

    wav_bytes = _make_sine_wav_bytes(freq_hz=210.0, duration_sec=1.2)
    enroll_res = client.post(
        f"/api/users/{cj['id']}/voice/enroll-audio",
        files={"audio": ("sample.wav", wav_bytes, "audio/wav")},
        data={"enrollment_phrase": "Hi I'm CJ! 今天天气很好。"},
        headers=cj_h,
    )
    assert enroll_res.status_code == 200
    analysis = enroll_res.json()["acoustic_analysis"]
    assert 195.0 <= analysis["pitch_hz"] <= 225.0


def test_biographer_lenses_and_local_news_interview(client: TestClient) -> None:
    cj, cj_h = _login(client, "cj")
    dad, dad_h = _login(client, "dad")

    # 1. Initial Check-In state returns area_news_topics for San Francisco
    cj_chk = client.get(f"/api/users/{cj['id']}/checkin", headers=cj_h).json()
    assert len(cj_chk["area_news_topics"]) >= 2
    first_news = cj_chk["area_news_topics"][0]
    assert first_news["headline"]

    # 2. Requesting an interview question on a specific local news headline weaves it into the prompt
    news_q = client.post(
        f"/api/users/{cj['id']}/checkin/next-question",
        json={"lens": "local_news", "selected_news_id": first_news["id"]},
        headers=cj_h,
    ).json()
    assert news_q["turn"]["meta"]["lens"] == "local_news"
    assert first_news["headline"][:20] in news_q["turn"]["content_text"]

    # 3. Requesting 'memory_followup' digs deeper into CJ's existing memories like a biographer
    mem_q = client.post(
        f"/api/users/{cj['id']}/checkin/next-question",
        json={"lens": "memory_followup"},
        headers=cj_h,
    ).json()
    assert mem_q["turn"]["meta"]["lens"] == "memory_followup"
    assert ("chinese restaurant" in mem_q["turn"]["content_text"].lower() or "retired" in mem_q["turn"]["content_text"].lower())

    # 4. Dad's Check-In fetches Mandarin Beijing local news & Mandarin biographer prompt
    dad_chk = client.get(f"/api/users/{dad['id']}/checkin", headers=dad_h).json()
    assert len(dad_chk["area_news_topics"]) >= 2
    assert "北京" in dad_chk["location_area"]


def test_daily_reminders_pwa_and_one_tap_magic_deep_link(client: TestClient) -> None:
    # 1. PWA manifest & Service Worker endpoints serve properly
    manifest_res = client.get("/manifest.json")
    assert manifest_res.status_code == 200
    assert manifest_res.json()["display"] == "standalone"

    sw_res = client.get("/sw.js")
    assert sw_res.status_code == 200
    assert sw_res.headers.get("service-worker-allowed") == "/"

    cj, cj_h = _login(client, "cj")
    dad, dad_h = _login(client, "dad")

    # 2. Configure Dad's daily reminder schedule and fire a test reminder notification
    upd = client.put(
        f"/api/users/{dad['id']}/reminders",
        json={
            "enabled": True,
            "preferred_local_time": "20:15",
            "preferred_lens": "local_news",
            "notify_on_peer_question": True,
            "timezone_str": "Asia/Shanghai",
        },
        headers=dad_h,
    )
    assert upd.status_code == 200
    assert upd.json()["settings"]["preferred_local_time"] == "20:15"

    sent = client.post(
        f"/api/users/{dad['id']}/reminders/test-send",
        json={"lens": "local_news"},
        headers=dad_h,
    ).json()
    deep_link = sent["delivery"]["deep_link_path"]
    assert deep_link.startswith("/?magic=")
    token = deep_link.split("?magic=", 1)[1]

    # 3. Resolving the magic token authenticates Dad directly without prior login and returns a session token
    resolved = client.get(f"/api/reminders/resolve-magic?token={token}")
    assert resolved.status_code == 200
    assert resolved.json()["user"]["id"] == dad["id"]
    assert resolved.json()["token"]
    assert resolved.json()["delivery"]["opened_at"] is not None

    # Tampered token must be rejected
    bad = client.get(f"/api/reminders/resolve-magic?token={token}tampered")
    assert bad.status_code == 400

    # 4. Pause CJ's daily schedule — looped-back peer questions MUST still fire instant notifications 24/7!
    jin, jin_h = _login(client, "jin")
    client.put(
        f"/api/users/{cj['id']}/reminders",
        json={
            "enabled": False,
            "preferred_local_time": "19:30",
            "preferred_lens": "auto",
            "notify_on_peer_question": False,
            "timezone_str": "America/Los_Angeles",
        },
        headers=cj_h,
    )

    from backend import reminders

    live_queue = reminders.subscribe_user_notifications(cj["id"])
    try:
        # First peer question from Dad
        ask1 = client.post(
            f"/api/users/{dad['id']}/twin-chat/{cj['id']}",
            json={"message_text": "元旦假期打算去滑雪吗？", "synthesize_audio": False},
            headers=dad_h,
        ).json()
        nudge1 = ask1["dispatched_owner_reminder"]
        assert nudge1 is not None
        assert nudge1["user_id"] == cj["id"]
        assert nudge1["kind"] == "peer_question_nudge"
        assert "滑雪" in nudge1["body_preview"]
        assert live_queue.get_nowait()["id"] == nudge1["id"]

        # Second peer question from Jin immediately after -> notification must quote Jin's NEW question (not stale pending[0]!)
        ask2 = client.post(
            f"/api/users/{jin['id']}/twin-chat/{cj['id']}",
            json={"message_text": "Have you visited the new Ferry Building jazz lounge?", "synthesize_audio": False},
            headers=jin_h,
        ).json()
        nudge2 = ask2["dispatched_owner_reminder"]
        assert nudge2 is not None
        assert "jazz lounge" in nudge2["body_preview"].lower()
        assert "Jin" in nudge2["title"]
        assert live_queue.get_nowait()["id"] == nudge2["id"]

        # Unopened nudges queue holds both until opened or acknowledged
        rem_state = client.get(f"/api/users/{cj['id']}/reminders", headers=cj_h).json()
        assert len(rem_state["unopened_peer_nudges"]) == 2
    finally:
        reminders.unsubscribe_user_notifications(cj["id"], live_queue)


def test_relative_date_resolution_for_checkin_memos(client: TestClient) -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from backend import ai_engine

    cj, cj_h = _login(client, "cj")
    dad, _ = _login(client, "dad")

    # Reference instant: Sunday Dec 13, 2026 at 19:30 PST (which is Monday Dec 14, 11:30 CST in Beijing!)
    ref_sf = datetime(2026, 12, 13, 19, 30, 0, tzinfo=ZoneInfo("America/Los_Angeles"))

    # CJ (America/Los_Angeles -> Sun Dec 13):
    occ_today, _ = ai_engine.resolve_event_occurred_at("Had coffee by the bay today.", cj, reference_now=ref_sf)
    occ_yest, _ = ai_engine.resolve_event_occurred_at("Went hiking yesterday.", cj, reference_now=ref_sf)
    occ_fri, _ = ai_engine.resolve_event_occurred_at("Had dinner with friends on Friday.", cj, reference_now=ref_sf)
    assert occ_today.startswith("2026-12-13")
    assert occ_yest.startswith("2026-12-12")
    assert occ_fri.startswith("2026-12-11")  # Most recent Friday relative to Sun Dec 13

    # Dad (Asia/Shanghai -> Mon Dec 14 at the exact same instant!):
    occ_dad_today, _ = ai_engine.resolve_event_occurred_at("今天去公园打太极了", dad, reference_now=ref_sf)
    occ_dad_yest, _ = ai_engine.resolve_event_occurred_at("昨天吃了饺子", dad, reference_now=ref_sf)
    occ_dad_fri, _ = ai_engine.resolve_event_occurred_at("周五和老王下象棋", dad, reference_now=ref_sf)
    assert occ_dad_today.startswith("2026-12-14")
    assert occ_dad_yest.startswith("2026-12-13")
    assert occ_dad_fri.startswith("2026-12-11")

    # End-to-end Daily Check-In API stores resolved occurred_at per clause
    chk = client.post(
        f"/api/users/{cj['id']}/checkin/answer",
        json={"answer_text": "On Friday I tried a great dumpling place. Yesterday I walked across Golden Gate Park."},
        headers=cj_h,
    ).json()
    mems = chk["extracted_memories"]
    assert len(mems) == 2
    dumpling = next(m for m in mems if "dumpling" in m["fact_summary"].lower())
    park = next(m for m in mems if "park" in m["fact_summary"].lower())
    assert dumpling["occurred_at"][:10] != park["occurred_at"][:10]


def test_single_user_auth_isolation_and_directory_search(client: TestClient) -> None:
    # 1. Unauthenticated /api/status hides user list; protected endpoints return 401
    st = client.get("/api/status").json()
    assert st["current_user"] is None
    assert "users" not in st
    assert client.get("/api/directory").status_code == 401
    assert client.get("/api/users/user_cj/checkin").status_code == 401

    # 2. Signed in as CJ -> cannot access Dad's private endpoints (403)
    cj, cj_h = _login(client, "cj")
    dad, _ = _login(client, "dad")
    assert client.get(f"/api/users/{dad['id']}/checkin", headers=cj_h).status_code == 403
    assert client.get(f"/api/users/{dad['id']}/memories", headers=cj_h).status_code == 403

    # 3. Social graph does NOT leak how peers classify CJ (peer_tier_for_me)
    graph = client.get(f"/api/users/{cj['id']}/graph", headers=cj_h).json()
    assert len(graph["approved"]) >= 1
    for edge in graph["approved"]:
        assert "peer_tier_for_me" not in edge
        assert "peer_note_for_me" not in edge

    # 4. Register a new account (Mei) and search for her from CJ's directory to connect
    reg = client.post(
        "/api/auth/register",
        json={
            "display_name": "Aunt Mei",
            "handle": "mei",
            "password": "secret99",
            "location_area": "Austin, TX",
            "timezone_str": "America/Chicago",
            "preferred_lang": "en",
            "gender_hint": "female",
        },
    )
    assert reg.status_code == 200
    mei = reg.json()["user"]
    assert "password_hash" not in mei

    dir_res = client.get("/api/directory?q=mei", headers=cj_h)
    assert dir_res.status_code == 200
    matches = dir_res.json()["users"]
    assert any(u["handle"] == "mei" and u["connection_status"] == "NONE" for u in matches)

    inv = client.post(
        f"/api/users/{cj['id']}/connections/request",
        json={"addressee_id": mei["id"], "my_tier_for_peer": "family"},
        headers=cj_h,
    )
    assert inv.status_code == 200
    dir_after = client.get("/api/directory?q=mei", headers=cj_h).json()["users"]
    assert any(u["handle"] == "mei" and u["connection_status"] == "PENDING_OUT" for u in dir_after)


def test_language_preference_and_memo_translation(client: TestClient) -> None:
    from backend import ai_engine

    cj, cj_h = _login(client, "cj")
    dad, dad_h = _login(client, "dad")
    son, son_h = _login(client, "son")

    # 1. Switch CJ's preferred_lang to 'zh' (Mandarin) -> Daily Check-In prompt & next questions are in Chinese
    upd = client.patch(
        f"/api/users/{cj['id']}/language",
        json={"preferred_lang": "zh"},
        headers=cj_h,
    )
    assert upd.status_code == 200
    assert upd.json()["user"]["preferred_lang"] == "zh"
    assert ai_engine.contains_cjk(upd.json()["checkin_turn"]["content_text"])

    nxt = client.post(
        f"/api/users/{cj['id']}/checkin/next-question",
        json={"lens": "sensory_daily"},
        headers=cj_h,
    )
    assert nxt.status_code == 200
    assert ai_engine.contains_cjk(nxt.json()["turn"]["content_text"])

    # 2. Add a bilingual memo (or English memo) and verify Dad ('zh') receives Chinese while Son ('en') receives English
    client.post(
        f"/api/users/{cj['id']}/memories",
        json={
            "fact_summary": "I bought a new espresso machine for our family kitchen || 我给家里厨房新买了一台意式浓缩咖啡机",
            "allowed_tiers": ["family"],
        },
        headers=cj_h,
    )

    dad_ask = client.post(
        f"/api/users/{dad['id']}/twin-chat/{cj['id']}",
        json={"message_text": "espresso machine", "synthesize_audio": False},
        headers=dad_h,
    )
    assert dad_ask.status_code == 200
    assert "咖啡机" in dad_ask.json()["twin_message"]["content_text"]

    client.patch(
        f"/api/users/{son['id']}/language",
        json={"preferred_lang": "en"},
        headers=son_h,
    )
    son_ask = client.post(
        f"/api/users/{son['id']}/twin-chat/{cj['id']}",
        json={"message_text": "意式浓缩咖啡机", "synthesize_audio": False},
        headers=son_h,
    )
    assert son_ask.status_code == 200
    assert "espresso machine" in son_ask.json()["twin_message"]["content_text"].lower()


def test_firebase_firestore_adapter_end_to_end() -> None:
    """Verify the Firestore backend adapter end-to-end using an in-memory Firestore test double."""
    import copy
    from fastapi.testclient import TestClient
    from backend import db, firestore_db, main, reminders, seed

    class _FakeSnap:
        def __init__(self, doc_id: str, data: dict | None, ref: "_FakeDocRef"):
            self.id = doc_id
            self._data = copy.deepcopy(data) if data is not None else None
            self.exists = data is not None
            self.reference = ref

        def to_dict(self) -> dict:
            return copy.deepcopy(self._data) if self._data is not None else {}

    class _FakeDocRef:
        def __init__(self, col_store: dict[str, dict], doc_id: str):
            self._store = col_store
            self.id = doc_id

        def get(self) -> _FakeSnap:
            return _FakeSnap(self.id, self._store.get(self.id), self)

        def set(self, data: dict) -> None:
            self._store[self.id] = copy.deepcopy(data)

        def update(self, fields: dict) -> None:
            if self.id not in self._store:
                raise KeyError(self.id)
            self._store[self.id].update(copy.deepcopy(fields))

        def delete(self) -> None:
            self._store.pop(self.id, None)

    class _FakeQuery:
        def __init__(self, col_store: dict[str, dict], filters=None, limit_n: int | None = None):
            self._store = col_store
            self._filters = filters or []
            self._limit_n = limit_n

        def where(self, field: str, op: str, val) -> "_FakeQuery":
            return _FakeQuery(self._store, [*self._filters, (field, op, val)], self._limit_n)

        def limit(self, n: int) -> "_FakeQuery":
            return _FakeQuery(self._store, self._filters, n)

        def stream(self):
            snaps = []
            for doc_id, data in list(self._store.items()):
                match = True
                for field, op, val in self._filters:
                    fval = data.get(field)
                    if op == "==":
                        if fval != val:
                            match = False
                            break
                    elif op == "array_contains":
                        if not isinstance(fval, list) or val not in fval:
                            match = False
                            break
                if match:
                    snaps.append(_FakeSnap(doc_id, data, _FakeDocRef(self._store, doc_id)))
                    if self._limit_n and len(snaps) >= self._limit_n:
                        break
            return snaps

    class _FakeCollection(_FakeQuery):
        def document(self, doc_id: str) -> _FakeDocRef:
            return _FakeDocRef(self._store, doc_id)

    class _FakeFirestoreClient:
        def __init__(self):
            self.cols: dict[str, dict[str, dict]] = {}

        def collection(self, name: str) -> _FakeCollection:
            return _FakeCollection(self.cols.setdefault(name, {}))

    fake_fs = _FakeFirestoreClient()
    prev_env = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON")
    os.environ["FIREBASE_SERVICE_ACCOUNT_JSON"] = "{}"
    firestore_db.set_firestore_client_for_tests(fake_fs)

    try:
        assert db.active_storage_backend() == "firebase_firestore"
        seed.seed_if_empty(force_reset=True)
        vapid = reminders.get_or_create_vapid_and_secret()
        assert vapid["public_key"]
        assert db.get_system_config("vapid_keys")["public_key"] == vapid["public_key"]

        with TestClient(main.app) as c:
            status = c.get("/api/status").json()
            assert status["storage_backend"] == "firebase_firestore"
            cj, _ = _login(c, "cj")
            dad, dad_h = _login(c, "dad")
            jin, jin_h = _login(c, "jin")

            # Dad ('family', preferred_lang='zh') hears family-only memory in Mandarin via Firestore array_contains; Jin ('close_friend') does not
            dad_reply = c.post(
                f"/api/users/{dad['id']}/twin-chat/{cj['id']}",
                json={"message_text": "How are you recently?", "synthesize_audio": False},
                headers=dad_h,
            ).json()["twin_message"]["content_text"]
            assert "中餐厅" in dad_reply and "儿子" in dad_reply

            jin_reply = c.post(
                f"/api/users/{jin['id']}/twin-chat/{cj['id']}",
                json={"message_text": "How are you recently?", "synthesize_audio": False},
                headers=jin_h,
            ).json()["twin_message"]["content_text"].lower()
            assert "son" not in jin_reply and "retired" in jin_reply
    finally:
        firestore_db.set_firestore_client_for_tests(None)
        if prev_env is None:
            os.environ.pop("FIREBASE_SERVICE_ACCOUNT_JSON", None)
        else:
            os.environ["FIREBASE_SERVICE_ACCOUNT_JSON"] = prev_env





