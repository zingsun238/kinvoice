"""Dual-mode Bilingual (English + Mandarin) AI Engine:
- Mode 1 (Zero-Key Built-in Bilingual Engine): Instant (<50ms) deterministic + semantic bilingual
  extractor, "Tell / Don't Tell" group policy evaluator, interviewer prompt generator, and
  relationship-conditioned Virtual Twin dialogue composer.
- Mode 2 (Drop-in Gemini Flash Upgrade): Automatically activates when GEMINI_API_KEY is present in env.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from . import db

GEMINI_MODEL = os.environ.get("VMT_GEMINI_MODEL", "gemini-2.5-flash")

# Bilingual concept clusters for robust EN + ZH semantic matching & policy enforcement
CONCEPT_SYNONYMS: dict[str, tuple[str, ...]] = {
    "family_kin": (
        "son", "daughter", "kid", "kids", "child", "children", "dad", "father", "mom", "mother",
        "parents", "wife", "husband", "family", "grandma", "grandpa",
        "儿子", "女儿", "孩子", "小孩", "爸", "爸爸", "父亲", "妈", "妈妈", "母亲", "父母", "家人", "家里", "老婆", "老公",
    ),
    "school_exam": (
        "exam", "exams", "final exam", "finals", "midterm", "semester", "school", "college",
        "university", "campus", "dorm", "homework", "grade", "tuition",
        "考试", "期末", "期末考", "学校", "大学", "功课", "成绩", "放假", "寒假", "暑假",
    ),
    "holiday_travel": (
        "christmas", "xmas", "x'mas", "holiday", "vacation", "break", "new year", "spring festival",
        "thanksgiving", "trip", "travel", "come home", "coming home", "visit",
        "圣诞", "圣诞节", "假期", "放假", "过年", "春节", "元旦", "回家", "旅游", "旅行", "出行",
    ),
    "flight_booking": (
        "flight", "flights", "ticket", "tickets", "airfare", "airline", "airport", "book", "booked", "train",
        "机票", "航班", "飞机", "订票", "买票", "车票", "高铁", "机场",
    ),
    "work_career": (
        "work", "working", "office", "project", "meeting", "client", "deadline", "launch",
        "colleague", "ex-colleague", "coworker", "teammate", "retired", "retire", "manager", "team", "report",
        "工作", "上班", "公司", "项目", "开会", "客户", "同事", "前同事", "老同事", "退休", "团队", "业务",
    ),
    "work_stress": (
        "overtime", "stressed", "stress", "burnout", "exhausted", "late night", "1am", "2am", "3am",
        "stay up", "stayed up", "pressure", "anxious", "insomnia", "tired",
        "加班", "熬夜", "压力", "很累", "疲惫", "焦虑", "失眠", "通宵", "烦心",
    ),
    "job_money": (
        "salary", "bonus", "interview", "job search", "quit", "resign", "layoff", "mortgage", "debt",
        "工资", "薪水", "奖金", "面试", "跳槽", "辞职", "裁员", "房贷",
    ),
    "food_dining": (
        "restaurant", "chinese restaurant", "dinner", "lunch", "breakfast", "brunch", "cafe", "coffee",
        "bakery", "hotpot", "dim sum", "noodles", "food", "delicious", "cooked", "cooking", "eat", "ate",
        "餐厅", "中餐厅", "饭店", "吃饭", "晚饭", "午饭", "午餐", "晚餐", "早饭", "火锅", "点心", "川菜",
        "烘焙", "面包", "咖啡", "好吃", "美食", "做饭",
    ),
    "weather_place": (
        "weather", "sunny", "rain", "rainy", "cold", "warm", "snow", "windy", "park", "downtown", "walk",
        "天气", "晴天", "下雨", "降温", "暖和", "下雪", "散步", "公园", "出门",
    ),
    "fun_hobby": (
        "movie", "hiking", "gym", "tennis", "running", "book", "music", "concert", "game", "weekend", "fun",
        "电影", "爬山", "徒步", "健身", "打球", "跑步", "看书", "音乐", "周末", "开心", "好玩",
    ),
    "health_medical": (
        "doctor", "hospital", "clinic", "medicine", "sick", "fever", "back pain", "checkup", "health",
        "医生", "医院", "看病", "感冒", "发烧", "吃药", "体检", "身体", "健康",
    ),
}

STOPWORDS_EN = {
    "i", "me", "my", "we", "our", "you", "your", "he", "she", "they", "it", "is", "are", "was", "were",
    "am", "be", "been", "have", "has", "had", "do", "did", "does", "a", "an", "the", "to", "of", "in",
    "on", "at", "for", "with", "about", "and", "or", "but", "so", "very", "just", "recently", "lately",
    "today", "yesterday", "what", "how", "when", "where", "who", "why", "any", "anything", "tell", "dont",
    "not", "no", "mention", "talk", "share", "going", "went", "got",
}

CASUAL_CHECKIN_QUESTIONS: list[dict[str, str]] = [
    {
        "topic": "food",
        "bilingual": "Have you eaten anything memorable or tried a nice restaurant lately? 最近有没有吃到什么特别好吃的餐厅或美食？",
        "en": "Have you eaten anything special or discovered a great restaurant recently?",
        "zh": "最近有没有吃到什么特别好吃的东西，或者去哪家不错的餐厅？",
    },
    {
        "topic": "daily_life",
        "bilingual": "How has your week been feeling overall — anything fun or noteworthy happen? 这周过得怎么样，有什么好玩或特别的事吗？",
        "en": "How has your week been going — any fun moments or highlights you'd like me to remember?",
        "zh": "这周过得怎么样？生活里有什么开心或者值得记一笔的小事吗？",
    },
    {
        "topic": "people",
        "bilingual": "Who have you caught up with recently — family, kids, or old friends/colleagues? 最近和家人、孩子或者老朋友老同事有联系吗？",
        "en": "Have you caught up with family or any old friends or colleagues recently?",
        "zh": "最近有没有和家人、孩子，或者哪位老朋友、老同事聚一聚？",
    },
    {
        "topic": "holiday_plan",
        "bilingual": "Any upcoming weekend or holiday plans on your mind? 接下来的周末或者假期有什么安排和打算吗？",
        "en": "Do you have any upcoming weekend outings or holiday plans coming up?",
        "zh": "接下来的周末或者节日假期，有什么打算或安排吗？",
    },
    {
        "topic": "weather_location",
        "bilingual": "How's the weather where you are today — did you get outside anywhere nice? 你那边今天天气怎么样，有出门逛逛吗？",
        "en": "How's the weather in your city lately — been out to any favorite spots?",
        "zh": "你那边最近天气怎么样？有没有去公园或者附近哪里走走？",
    },
    {
        "topic": "work",
        "bilingual": "How are things going at work or on your daytime projects lately? 最近工作或手头忙的事情进展顺不顺利？",
        "en": "How have things been going at work or with your projects lately?",
        "zh": "最近工作或者手头在忙的事情怎么样，还顺利吗？",
    },
]


def has_gemini_key() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY", "").strip())


def active_ai_mode() -> dict[str, str]:
    if has_gemini_key():
        return {
            "mode": "gemini_api",
            "label": f"Gemini API ({GEMINI_MODEL}) + Hard SQL ACL",
        }
    return {
        "mode": "local_bilingual",
        "label": "Zero-Key Local Bilingual Engine (EN + 中文) + Hard SQL ACL",
    }


_TRANSLATION_CACHE: dict[tuple[str, str], str] = {}


def contains_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


async def translate_text(text: str, target_lang: str) -> str:
    """Translate text into 'en' or 'zh' using Gemini (if configured) or free Google Translate GTX endpoint."""
    clean = (text or "").strip()
    if not clean or target_lang not in ("en", "zh"):
        return clean
    if target_lang == "zh" and contains_cjk(clean) and not re.search(r"[a-zA-Z]{4,}", clean):
        return clean
    if target_lang == "en" and not contains_cjk(clean):
        return clean

    cache_key = (clean, target_lang)
    if cache_key in _TRANSLATION_CACHE:
        return _TRANSLATION_CACHE[cache_key]

    translated: str | None = None
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if api_key:
        lang_name = "natural Simplified Chinese (Mandarin)" if target_lang == "zh" else "natural English"
        prompt = (
            f"Translate the following personal memo or question into {lang_name}. "
            f"Preserve first-person voice, dates, and names. Return ONLY the translated text.\n\n{clean}"
        )
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.post(
                    url,
                    headers={"x-goog-api-key": api_key},
                    json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.1}},
                )
                resp.raise_for_status()
                cand = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                if cand:
                    translated = cand
        except Exception:
            translated = None

    if not translated:
        tl = "zh-CN" if target_lang == "zh" else "en"
        try:
            async with httpx.AsyncClient(timeout=3.5) as client:
                resp = await client.get(
                    "https://translate.googleapis.com/translate_a/single",
                    params={"client": "gtx", "sl": "auto", "tl": tl, "dt": "t", "q": clean},
                )
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, list) and data and isinstance(data[0], list):
                        joined = "".join(seg[0] for seg in data[0] if isinstance(seg, list) and seg and seg[0])
                        if joined.strip():
                            translated = joined.strip()
        except Exception:
            translated = None

    result = translated or clean
    _TRANSLATION_CACHE[cache_key] = result
    return result


async def ensure_bilingual_summary(summary: str) -> str:
    """Ensure newly stored memos have both English and Chinese versions separated by ' || '."""
    clean = (summary or "").strip()
    if not clean or "||" in clean:
        return clean
    if contains_cjk(clean):
        en_part = await translate_text(clean, "en")
        if en_part and en_part != clean and not contains_cjk(en_part):
            return f"{en_part} || {clean}"
        return clean
    zh_part = await translate_text(clean, "zh")
    if zh_part and zh_part != clean and contains_cjk(zh_part):
        return f"{clean} || {zh_part}"
    return clean


def detect_reply_language(
    message_text: str,
    owner: dict[str, Any],
    edge_note: str = "",
    querier: dict[str, Any] | None = None,
) -> str:
    if querier:
        q_pref = (querier.get("preferred_lang") or "").lower()
        if q_pref in ("zh", "en"):
            return q_pref
    note_lower = (edge_note or "").lower()
    if "mandarin" in note_lower or "chinese" in note_lower or "中文" in note_lower or "普通话" in note_lower:
        if not re.search(r"\benglish only\b", note_lower):
            if contains_cjk(message_text):
                return "zh"
    if contains_cjk(message_text):
        return "zh"
    if re.search(r"[a-zA-Z]{2,}", message_text):
        return "en"
    pref = owner.get("preferred_lang", "bilingual")
    return "zh" if pref == "zh" else "en"


def _term_matches(term: str, lower_text: str) -> bool:
    if re.search(r"[\u4e00-\u9fff]", term):
        return term in lower_text
    return bool(re.search(rf"\b{re.escape(term)}\b", lower_text))


def extract_keywords(text: str) -> list[str]:
    lower = text.lower()
    tokens: list[str] = []
    for cluster_name, words in CONCEPT_SYNONYMS.items():
        for w in words:
            if _term_matches(w, lower):
                tokens.append(f"#{cluster_name}")
                tokens.append(w)
                break
    for word in re.findall(r"[a-zA-Z][a-zA-Z'-]{2,}", lower):
        if word not in STOPWORDS_EN and word not in tokens:
            tokens.append(word)
    for cjk_seq in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        cleaned = re.sub(r"[的了呢吗吧啊哦呀是和与在去有我你他她它这那很都也就还]", " ", cjk_seq)
        for part in cleaned.split():
            if len(part) >= 2 and part not in tokens:
                tokens.append(part)
                if len(part) > 3:
                    for i in range(len(part) - 1):
                        bg = part[i : i + 2]
                        if bg not in tokens:
                            tokens.append(bg)
    return tokens[:28]


def _matched_concepts(text: str) -> set[str]:
    lower = text.lower()
    matched: set[str] = set()
    for concept, words in CONCEPT_SYNONYMS.items():
        if any(_term_matches(w, lower) for w in words):
            matched.add(concept)
    return matched


def split_into_atomic_clauses(answer_text: str) -> list[str]:
    """Split user check-in answers into coherent atomic memos.
    Splits on sentence endings or contrasting conjunctions when clauses discuss different topics,
    while merging short exclamations ('机票买好啦！', 'Booked them!') and pronoun continuations."""
    raw = answer_text.strip()
    if not raw:
        return []

    parts = re.split(r"(?:[;；。！？!?]+|\.\s+|\n+)", raw)
    refined: list[str] = []
    for p in parts:
        chunk = p.strip(" ,，.。;；")
        if not chunk:
            continue
        subparts = re.split(
            r"(?:,\s*(?:and also|also|plus|meanwhile)\s+|，\s*(?:另外|还有|而且还|顺便|不过另外)\s*)",
            chunk,
            flags=re.IGNORECASE,
        )
        for sp in subparts:
            s = sp.strip(" ,，")
            if len(s) >= 2:
                refined.append(s)

    if len(refined) <= 1:
        return refined or [raw]

    merged: list[str] = []
    for clause in refined:
        if not merged:
            merged.append(clause)
            continue
        prev = merged[-1]
        prev_c = _matched_concepts(prev)
        curr_c = _matched_concepts(clause)
        starts_with_pronoun = bool(
            re.match(r"^(he|she|they|it|and he|and she|他|她|它|而且他|而且她)\b", clause.strip(), re.IGNORECASE)
        )
        short_lead_ack = len(prev) <= 14
        stress_mismatch = ("work_stress" in prev_c) != ("work_stress" in curr_c)
        if (short_lead_ack or starts_with_pronoun) and not stress_mismatch and len(prev) + len(clause) < 240:
            joiner = "，" if contains_cjk(prev) or contains_cjk(clause) else ", "
            merged[-1] = f"{prev}{joiner}{clause}"
        else:
            merged.append(clause)
    return merged


def classify_clause_baseline(clause: str) -> tuple[str, list[str], str | None]:
    """Determine (topic, default_allowed_tiers, valid_until_iso) before user policy overrides."""
    concepts = _matched_concepts(clause)
    now = datetime.now(timezone.utc)
    valid_until: str | None = None

    lower = clause.lower()
    if any(k in lower for k in ("currently", "this week", "final exam week", "right now", "这周", "正在", "期末考周")):
        valid_until = (now + timedelta(days=10)).replace(microsecond=0).isoformat()
    elif "holiday_travel" in concepts:
        valid_until = (now + timedelta(days=30)).replace(microsecond=0).isoformat()

    if "family_kin" in concepts or "school_exam" in concepts:
        topic = "family"
    elif "holiday_travel" in concepts or "flight_booking" in concepts:
        topic = "holiday_plan"
    elif "work_career" in concepts or "work_stress" in concepts:
        topic = "work"
    elif "health_medical" in concepts:
        topic = "health"
    elif "food_dining" in concepts:
        topic = "food"
    elif "weather_place" in concepts:
        topic = "weather_location"
    elif "fun_hobby" in concepts:
        topic = "fun_hobby"
    else:
        topic = "daily_life"

    if "job_money" in concepts:
        tiers = ["family"]
    elif "family_kin" in concepts or "school_exam" in concepts:
        tiers = ["family"]
    elif "health_medical" in concepts or "work_stress" in concepts:
        tiers = ["family", "close_friend"]
    elif topic == "holiday_plan":
        tiers = ["family", "close_friend"]
    elif topic == "work":
        tiers = ["family", "close_friend", "friend", "colleague"]
    else:
        tiers = ["family", "close_friend", "friend", "colleague"]

    return topic, tiers, valid_until


def _sanitize_dont_tell_text(dont_text: str) -> str:
    """Remove audience references ('对家人', 'to family') and compound 'work overtime/stress' modifiers
    so 'work overtime' forbids work_stress without forbidding normal career/lunch memos."""
    cleaned = re.sub(r"(对家人|给家人|跟家人|对父母|对朋友|对同事|to family|with family|for family)", " ", dont_text, flags=re.IGNORECASE)
    cleaned = re.sub(r"\b(work|office)\s+(overtime|stress|politics)\b", r"\2", cleaned, flags=re.IGNORECASE)
    return cleaned


def apply_group_policies_to_tiers(
    clause: str,
    baseline_tiers: list[str],
    group_policies: list[dict[str, Any]],
) -> list[str]:
    """Enforce user-written 'Tell / Don't Tell' group policy notes in English & Mandarin."""
    clause_concepts = _matched_concepts(clause)
    clause_lower = clause.lower()
    allowed = set(baseline_tiers)

    for pol in group_policies:
        tier = pol["tier"]
        tell_text = (pol.get("tell_notes") or "").strip()
        dont_text = (pol.get("dont_tell_notes") or "").strip()

        if tell_text:
            tell_concepts = _matched_concepts(tell_text)
            if tell_concepts & clause_concepts:
                if tier == "colleague" and ("family_kin" in clause_concepts or "school_exam" in clause_concepts):
                    if "family_kin" in tell_concepts or "school_exam" in tell_concepts:
                        allowed.add(tier)
                else:
                    allowed.add(tier)

        if dont_text:
            sanitized_dont = _sanitize_dont_tell_text(dont_text)
            dont_concepts = _matched_concepts(sanitized_dont)
            if dont_concepts & clause_concepts:
                allowed.discard(tier)
                continue

            en_forbidden = [
                w for w in re.findall(r"[a-zA-Z]{4,}", sanitized_dont.lower())
                if w not in STOPWORDS_EN and w not in ("family", "friend", "friends", "colleague", "colleagues", "group", "personal", "private", "details", "topics", "matters", "unless", "explicitly", "tagged", "schedules", "plans")
            ]
            zh_forbidden = re.findall(r"[\u4e00-\u9fff]{2,4}", re.sub(r"[不要别勿提说聊告诉分享给对家人朋友同事报喜不报忧的了和或以及]", " ", sanitized_dont))

            if any(_term_matches(w, clause_lower) for w in en_forbidden) or any(zw in clause for zw in zh_forbidden):
                allowed.discard(tier)

    ordered = [t for t in db.VALID_TIERS if t in allowed]
    return ordered if ordered else ["private"]


_EN_WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}

_ZH_WEEKDAYS = {
    "一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6,
}

_EN_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}


def resolve_event_occurred_at(
    text: str,
    user: dict[str, Any],
    reference_now: datetime | None = None,
) -> tuple[str, str | None]:
    """Resolve relative or explicit date mentions ('today', 'yesterday', 'Friday', '昨天', '上周五',
    '12月22号') against the user's current local date/time in their timezone.
    Returns (occurred_at_iso, matched_label_or_none)."""
    tz_name = (user or {}).get("timezone") or "America/Los_Angeles"
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo("America/Los_Angeles")

    now_local = reference_now.astimezone(tz) if reference_now else datetime.now(tz)
    today_date = now_local.date()
    lower = text.lower()
    target_date = None
    matched_cue = None

    # 1. Multi-day / relative day cues (most specific first)
    if re.search(r"\bthe day before yesterday\b", lower) or "前天" in text:
        if "大前天" in text:
            target_date = today_date - timedelta(days=3)
            matched_cue = "大前天"
        else:
            target_date = today_date - timedelta(days=2)
            matched_cue = "前天" if "前天" in text else "day before yesterday"
    elif re.search(r"\bthe day after tomorrow\b", lower) or "后天" in text:
        target_date = today_date + timedelta(days=2)
        matched_cue = "后天" if "后天" in text else "day after tomorrow"
    elif re.search(r"\b(yesterday|last night)\b", lower) or any(k in text for k in ("昨天", "昨晚", "昨日")):
        target_date = today_date - timedelta(days=1)
        matched_cue = "昨天" if contains_cjk(text) else "yesterday"
    elif re.search(r"\btomorrow\b", lower) or any(k in text for k in ("明天", "明晚", "明日")):
        target_date = today_date + timedelta(days=1)
        matched_cue = "明天" if contains_cjk(text) else "tomorrow"
    elif re.search(r"\b(today|tonight|this morning|this afternoon|this evening)\b", lower) or any(
        k in text for k in ("今天", "今晚", "今早", "今日", "刚才")
    ):
        target_date = today_date
        matched_cue = "今天" if contains_cjk(text) else "today"

    # 2. "N days ago" / "N天前"
    if target_date is None:
        m_en_ago = re.search(r"\b(\d+)\s+days?\s+ago\b", lower)
        m_zh_ago = re.search(r"(\d+)\s*天前", text)
        if m_en_ago:
            days = min(int(m_en_ago.group(1)), 365)
            target_date = today_date - timedelta(days=days)
            matched_cue = m_en_ago.group(0)
        elif m_zh_ago:
            days = min(int(m_zh_ago.group(1)), 365)
            target_date = today_date - timedelta(days=days)
            matched_cue = m_zh_ago.group(0)

    # 3. English weekday names: "Friday", "on Friday", "last Friday", "next Friday"
    if target_date is None:
        m_en_wd = re.search(
            r"\b(?:(last|this|next|upcoming|on)\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)\b",
            lower,
        )
        if m_en_wd:
            mod = (m_en_wd.group(1) or "").lower()
            wd_num = _EN_WEEKDAYS[m_en_wd.group(2).lower()]
            today_wd = today_date.weekday()
            if mod in ("next", "upcoming"):
                delta = (wd_num - today_wd) % 7 or 7
                target_date = today_date + timedelta(days=delta)
            else:
                # Default for check-in memories ("Friday", "last Friday"): most recent past/current occurrence
                delta = (today_wd - wd_num) % 7
                if mod == "last" and delta == 0:
                    delta = 7
                target_date = today_date - timedelta(days=delta)
            matched_cue = m_en_wd.group(0).strip()

    # 4. Mandarin weekday names: "周五", "星期五", "上周五", "下周五", "礼拜天"
    if target_date is None:
        m_zh_wd = re.search(r"(上周|上星期|上礼拜|这周|本周|下周|下星期|下礼拜)?(?:星期|礼拜|周)([一二三四五六日天])", text)
        if m_zh_wd:
            mod = m_zh_wd.group(1) or ""
            wd_num = _ZH_WEEKDAYS[m_zh_wd.group(2)]
            today_wd = today_date.weekday()
            if mod.startswith("下"):
                delta = (wd_num - today_wd) % 7 or 7
                target_date = today_date + timedelta(days=delta)
            elif mod.startswith("上"):
                # Previous calendar week or most recent past occurrence
                days_since_monday = today_wd
                this_monday = today_date - timedelta(days=days_since_monday)
                last_week_target = this_monday - timedelta(days=7 - wd_num)
                target_date = last_week_target
            else:
                delta = (today_wd - wd_num) % 7
                target_date = today_date - timedelta(days=delta)
            matched_cue = m_zh_wd.group(0)

    # 5. Explicit Month + Day ("12月22号", "Dec 22", "December 22")
    if target_date is None:
        m_zh_md = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[号日]?", text)
        m_en_md = re.search(
            r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(\d{1,2})(?:st|nd|rd|th)?\b",
            lower,
        )
        month_num = day_num = None
        if m_zh_md:
            month_num, day_num = int(m_zh_md.group(1)), int(m_zh_md.group(2))
            matched_cue = m_zh_md.group(0)
        elif m_en_md:
            month_num, day_num = _EN_MONTHS[m_en_md.group(1)], int(m_en_md.group(2))
            matched_cue = m_en_md.group(0)

        if month_num and day_num:
            try:
                cand = today_date.replace(month=month_num, day=day_num)
                if (today_date - cand).days > 180:
                    cand = cand.replace(year=today_date.year + 1)
                target_date = cand
            except ValueError:
                target_date = None

    if target_date is None:
        return now_local.replace(microsecond=0).isoformat(), None

    if target_date == today_date:
        return now_local.replace(microsecond=0).isoformat(), matched_cue

    resolved_dt = datetime(
        target_date.year,
        target_date.month,
        target_date.day,
        12,
        0,
        0,
        tzinfo=tz,
    )
    return resolved_dt.isoformat(), matched_cue


async def extract_and_store_checkin_memories(
    user: dict[str, Any],
    answer_text: str,
    linked_question: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Extract atomic memos from a Daily Check-In answer, apply AI categorization + user group policy rules,
    resolve relative dates against current local time, and persist them automatically."""
    policies = db.get_group_policies(user["id"])

    # If Gemini API is configured, try structured extraction first, then STILL enforce deterministic policy filter!
    gemini_clauses: list[dict[str, Any]] | None = None
    if has_gemini_key():
        gemini_clauses = await _gemini_extract_memories(user, answer_text, policies, linked_question)

    saved_memories: list[dict[str, Any]] = []
    source_tag = "loopback_answer" if linked_question else "checkin"

    if gemini_clauses:
        for item in gemini_clauses:
            raw_summary = item.get("fact_summary", "").strip() or answer_text.strip()
            summary = await ensure_bilingual_summary(raw_summary)
            topic = item.get("topic", "daily_life")
            raw_tiers = [t for t in item.get("allowed_tiers", []) if t in db.VALID_TIERS]
            if not raw_tiers:
                _, raw_tiers, _ = classify_clause_baseline(raw_summary)
            final_tiers = apply_group_policies_to_tiers(raw_summary, raw_tiers, policies)
            kws = extract_keywords(summary)
            occ_at, _ = resolve_event_occurred_at(raw_summary, user)
            mem = db.add_memory(
                owner_user_id=user["id"],
                fact_summary=summary,
                verbatim_quote=answer_text.strip(),
                topic=topic,
                allowed_tiers=final_tiers,
                keywords=kws,
                source=source_tag,
                occurred_at=occ_at,
            )
            saved_memories.append(mem)
    else:
        clauses = split_into_atomic_clauses(answer_text)
        for clause in clauses:
            enriched_clause = clause
            if linked_question and len(clause) < 28:
                if contains_cjk(linked_question["question_text"]) or contains_cjk(clause):
                    enriched_clause = f"关于“{linked_question['question_text']}”：{clause}"
                else:
                    enriched_clause = f"Regarding '{linked_question['question_text']}': {clause}"

            topic, baseline_tiers, valid_until = classify_clause_baseline(enriched_clause)
            if linked_question and linked_question.get("asker_tier_snapshot") in db.VALID_TIERS:
                asker_tier = linked_question["asker_tier_snapshot"]
                if asker_tier not in baseline_tiers:
                    baseline_tiers = [*baseline_tiers, asker_tier]

            final_tiers = apply_group_policies_to_tiers(enriched_clause, baseline_tiers, policies)
            bilingual_summary = await ensure_bilingual_summary(enriched_clause)
            kws = extract_keywords(bilingual_summary)
            if linked_question:
                for qkw in extract_keywords(linked_question["question_text"]):
                    if qkw not in kws:
                        kws.append(qkw)
            occ_at, _ = resolve_event_occurred_at(clause, user)
            mem = db.add_memory(
                owner_user_id=user["id"],
                fact_summary=bilingual_summary,
                verbatim_quote=clause,
                topic=topic,
                allowed_tiers=final_tiers,
                keywords=kws,
                source=source_tag,
                occurred_at=occ_at,
                valid_until=valid_until,
            )
            saved_memories.append(mem)

    if linked_question and saved_memories:
        db.mark_pending_question_answered(
            question_id=linked_question["id"],
            owner_user_id=user["id"],
            answer_text=answer_text.strip(),
            answer_memory_id=saved_memories[0]["id"],
        )

    return saved_memories


def reapply_policies_to_existing_memories(owner_user_id: str) -> list[dict[str, Any]]:
    """Re-evaluate all owner memories whenever the owner updates their 'Tell / Don't Tell' rules."""
    policies = db.get_group_policies(owner_user_id)
    memories = db.list_owner_memories(owner_user_id)
    updated: list[dict[str, Any]] = []
    for m in memories:
        _, baseline_tiers, _ = classify_clause_baseline(m["fact_summary"])
        # Preserve existing manual/baseline tiers then apply current tell/dont_tell rules
        seed_tiers = list({*baseline_tiers, *[t for t in m["allowed_tiers"] if t in db.VALID_TIERS]})
        new_tiers = apply_group_policies_to_tiers(m["fact_summary"], seed_tiers, policies)
        updated.append(db.update_memory_tiers(owner_user_id, m["id"], new_tiers))
    return updated


def generate_next_checkin_prompt(user: dict[str, Any]) -> dict[str, Any]:
    """Generate the next Daily Check-In prompt:
    1. First prioritizes any unanswered questions looped back from connected peers!
    2. Otherwise picks a varied, casual friend-like question in the user's preferred language."""
    pending = db.list_pending_questions_for_owner(user["id"], status="PENDING")
    pref_lang = user.get("preferred_lang", "bilingual")

    if pending:
        pq = pending[0]
        asker = pq["asker_name"]
        tier_label_en = pq["asker_tier_snapshot"].replace("_", " ")
        tier_label_zh = {
            "family": "家人",
            "close_friend": "好友",
            "friend": "朋友",
            "colleague": "同事",
        }.get(pq["asker_tier_snapshot"], "联系人")

        if pref_lang == "zh":
            prompt_text = (
                f"嗨 {user['display_name']}！在随便聊聊之前，你的{tier_label_zh} {asker} 之前找过你的分身，问了一个我还不确定的问题："
                f"“{pq['question_text']}” —— 这件事现在情况怎么样，要我怎么记下来？"
            )
        elif pref_lang == "en":
            prompt_text = (
                f"Hey {user['display_name']}! Before our casual catch-up, {asker} ({tier_label_en}) asked your twin earlier: "
                f"\"{pq['question_text']}\" — what's the latest on that so I can remember it?"
            )
        else:
            prompt_text = (
                f"Hey {user['display_name']}! Your {tier_label_en} {asker} asked your twin earlier: "
                f"\"{pq['question_text']}\" —— 这件事最新情况怎么样？告诉我一声，我帮你记到备忘里！"
            )
        return {
            "prompt_text": prompt_text,
            "is_loopback": True,
            "pending_question": pq,
            "topic": "loopback",
        }

    recent_turns = db.list_checkin_turns(user["id"], limit=12)
    recent_interviewer_texts = " ".join(
        t["content_text"] for t in recent_turns if t["role"] == "interviewer"
    )[-600:]

    chosen = CASUAL_CHECKIN_QUESTIONS[0]
    for idx, candidate in enumerate(CASUAL_CHECKIN_QUESTIONS):
        # Rotate based on turn count and avoid immediate repeats
        rotated = CASUAL_CHECKIN_QUESTIONS[(len(recent_turns) + idx) % len(CASUAL_CHECKIN_QUESTIONS)]
        if rotated["en"][:24] not in recent_interviewer_texts and rotated["zh"][:10] not in recent_interviewer_texts:
            chosen = rotated
            break

    key = pref_lang if pref_lang in ("en", "zh", "bilingual") else "bilingual"
    return {
        "prompt_text": chosen[key],
        "is_loopback": False,
        "pending_question": None,
        "topic": chosen["topic"],
    }


def _is_general_catchup_query(message_text: str) -> bool:
    lower = message_text.lower().strip()
    general_patterns = (
        r"\bhow are you\b",
        r"\bhow's it going\b",
        r"\bhow have you been\b",
        r"\bwhat's up\b",
        r"\bwhats up\b",
        r"\bwhat's new\b",
        r"\bhow is everything\b",
        r"\bwhat are you up to\b",
        r"\bwhat have you been doing\b",
        r"\banything new\b",
        r"^(hi|hello|hey)\b[!.? ]*$",
        r"最近怎么样",
        r"最近好吗",
        r"近来可好",
        r"最近在忙什么",
        r"最近忙啥",
        r"最近干嘛",
        r"最近有什么新鲜事",
        r"最近过得咋样",
        r"最近如何",
        r"^(你好|嗨|哈喽)[！!。？? ]*$",
    )
    # If the user ALSO asks a concrete specific question in the same message (like flight/ticket/where), treat as specific
    specific_overrides = ("flight", "ticket", "book", "机票", "航班", "几点", "买好", "去哪儿玩")
    if any(sp in lower for sp in specific_overrides):
        return False
    return any(re.search(pat, lower) for pat in general_patterns)


def _is_question_like(message_text: str) -> bool:
    lower = message_text.lower().strip()
    if "?" in message_text or "？" in message_text:
        return True
    q_cues = (
        "what", "when", "where", "who", "which", "did you", "have you", "are you", "do you", "will you", "any plan",
        "吗", "呢", "什么", "哪", "几", "有没有", "买好", "定了", "打算", "怎么", "谁",
    )
    return any(c in lower for c in q_cues)


def _score_memory_for_query(
    mem: dict[str, Any],
    query_text: str,
    query_concepts: set[str],
    query_keywords: list[str],
    resolved_tier: str,
    is_general_catchup: bool,
) -> float:
    summary = mem["fact_summary"]
    mem_concepts = _matched_concepts(summary)
    mem_keywords = set(k.lower() for k in mem.get("keywords", []))
    summary_lower = summary.lower()

    if is_general_catchup:
        # Rank by relationship-tier natural topic priority!
        tier_topic_bonus = {
            "family": {"family": 6.0, "holiday_plan": 5.0, "food": 4.0, "health": 3.5, "daily_life": 3.0, "work": 1.0},
            "close_friend": {"fun_hobby": 5.0, "food": 4.8, "holiday_plan": 4.2, "work": 4.0, "daily_life": 3.5, "family": 3.0},
            "friend": {"fun_hobby": 5.0, "food": 4.5, "weather_location": 4.0, "work": 3.8, "daily_life": 3.5},
            "colleague": {"work": 6.0, "weather_location": 3.8, "food": 3.2, "fun_hobby": 2.5, "daily_life": 2.0},
        }.get(resolved_tier, {})
        return tier_topic_bonus.get(mem.get("topic", "daily_life"), 2.0)

    score = 0.0
    concept_hits = query_concepts & mem_concepts
    score += len(concept_hits) * 4.0

    for kw in query_keywords:
        if kw.startswith("#"):
            continue
        if kw in mem_keywords or kw in summary_lower:
            score += 2.5

    # Extract distinct subject chunks (stripping question framing verbs) to verify every asked subject is covered
    stripped_q = re.sub(
        r"(什么时候到|什么时候|买好了|打算去|打算|准备去|准备|最近|有没有|好不好|怎么样|[的了呢吗吧啊哦呀去在有到？?！!，,。.])",
        " ",
        query_text.lower(),
    )
    en_filler = STOPWORDS_EN | {"plan", "plans", "planning", "doing", "going", "lately", "next", "month", "week", "surprise"}
    missing_subject_chunk = False
    for chunk in stripped_q.split():
        chunk = chunk.strip()
        if not chunk:
            continue
        if re.fullmatch(r"[a-z'-]+", chunk):
            if len(chunk) < 3 or chunk in en_filler:
                continue
            if chunk not in mem_keywords and chunk not in summary_lower and not (_matched_concepts(chunk) & mem_concepts):
                missing_subject_chunk = True
                break
        elif contains_cjk(chunk) and len(chunk) >= 2:
            rem = chunk
            known_cjk = sorted(
                [k for k in mem_keywords if not k.startswith("#") and len(k) >= 2 and contains_cjk(k)],
                key=len,
                reverse=True,
            )
            for mk in known_cjk:
                if mk in rem:
                    rem = rem.replace(mk, " ")
            leftover = [part for part in rem.split() if len(part) >= 2 and part not in summary_lower]
            if leftover:
                missing_subject_chunk = True
                break

    if "flight_booking" in query_concepts and "flight_booking" not in mem_concepts:
        score = min(score, 2.0)
    elif missing_subject_chunk and _is_question_like(query_text):
        score = min(score, 2.0)

    return score


async def generate_virtual_twin_response(
    owner: dict[str, Any],
    querier: dict[str, Any],
    message_text: str,
) -> dict[str, Any]:
    """Generate a response acting as `owner`'s Virtual Twin speaking to `querier`.
    Strictly enforces `Edge[owner -> querier]` SQL ACL filtering before any synthesis."""
    access_ctx, permitted_memories = db.get_permitted_memories_for_querier(
        owner_user_id=owner["id"],
        querier_user_id=querier["id"],
    )
    resolved_tier = access_ctx["tier"]
    edge_note = access_ctx["edge_custom_note"]
    policy = access_ctx["policy"]
    lang = detect_reply_language(message_text, owner, edge_note, querier=querier)

    is_general = _is_general_catchup_query(message_text)
    query_concepts = _matched_concepts(message_text)
    query_keywords = extract_keywords(message_text)

    scored = [
        (
            _score_memory_for_query(m, message_text, query_concepts, query_keywords, resolved_tier, is_general),
            idx,
            m,
        )
        for idx, m in enumerate(permitted_memories)
    ]
    # Sort descending by score, then preserve recency order (smaller idx = newer)
    scored.sort(key=lambda item: (-item[0], item[1]))

    if is_general:
        selected = [m for sc, _, m in scored[:2] if sc > 0]
        missing_answer = len(selected) == 0
        partial_only = False
    else:
        strong = [m for sc, _, m in scored if sc >= 3.5][:2]
        partial = [m for sc, _, m in scored if 1.5 <= sc < 3.5][:1]
        selected = strong if strong else partial
        missing_answer = len(strong) == 0 and _is_question_like(message_text)
        partial_only = len(strong) == 0 and len(partial) > 0

    # Try Gemini API if configured (passing ONLY permitted_memories — hard ACL guaranteed!)
    if has_gemini_key():
        gem_resp = await _gemini_twin_reply(
            owner=owner,
            querier=querier,
            resolved_tier=resolved_tier,
            edge_note=edge_note,
            policy=policy,
            permitted_memories=permitted_memories,
            message_text=message_text,
            lang=lang,
        )
        if gem_resp:
            queued_q = None
            if gem_resp.get("unanswered") and _is_question_like(message_text):
                queued_q = db.create_pending_question(
                    target_owner_id=owner["id"],
                    asked_by_user_id=querier["id"],
                    asker_tier_snapshot=resolved_tier,
                    question_text=message_text,
                )
            return {
                "reply_text": gem_resp["reply_text"],
                "resolved_tier": resolved_tier,
                "used_memories": selected,
                "queued_question": queued_q,
            }

    # Translate any single-language memo into the target listener's preferred language
    localized_selected: list[dict[str, Any]] = []
    for m in selected:
        fact = (m.get("fact_summary") or "").strip()
        if "||" not in fact:
            fact = await translate_text(fact, lang)
        localized_selected.append({**m, "fact_summary": fact})

    # Built-in Zero-Key Bilingual Persona Composer
    reply_text = _compose_bilingual_persona_reply(
        owner=owner,
        querier=querier,
        resolved_tier=resolved_tier,
        edge_note=edge_note,
        lang=lang,
        selected_memories=localized_selected,
        is_general=is_general,
        missing_answer=missing_answer,
        partial_only=partial_only,
    )

    queued_q = None
    if missing_answer:
        queued_q = db.create_pending_question(
            target_owner_id=owner["id"],
            asked_by_user_id=querier["id"],
            asker_tier_snapshot=resolved_tier,
            question_text=message_text,
        )

    return {
        "reply_text": reply_text,
        "resolved_tier": resolved_tier,
        "used_memories": selected,
        "queued_question": queued_q,
    }


def _naturalize_memo_first_person(summary: str, lang: str) -> str:
    text = summary.strip()
    if "||" in text:
        en_part, zh_part = [p.strip() for p in text.split("||", 1)]
        text = zh_part if lang == "zh" else en_part
    return text.rstrip(".。!！")


def _compose_bilingual_persona_reply(
    owner: dict[str, Any],
    querier: dict[str, Any],
    resolved_tier: str,
    edge_note: str,
    lang: str,
    selected_memories: list[dict[str, Any]],
    is_general: bool,
    missing_answer: bool,
    partial_only: bool,
) -> str:
    q_name = querier["display_name"]
    o_name = owner["display_name"]
    style = owner.get("speaking_style") or {}

    # Tone greetings tailored strictly to how OWNER views QUERIER (`resolved_tier`)
    if lang == "zh":
        openers = {
            "family": style.get("zh_family_opener") or f"{q_name}，放心吧我挺好的！",
            "close_friend": f"嘿 {q_name}！跟你说说我最近的近况：",
            "friend": f"嗨 {q_name}，好久不见！",
            "colleague": f"{q_name} 你好！感谢关心，工作和近况都挺顺利的。",
        }
        closers = {
            "family": "你那边也要注意身体、按时吃饭哦！",
            "close_friend": "你最近怎么样？有空一起约饭呀！",
            "friend": "你最近忙什么呢？改天一起聚聚！",
            "colleague": "有工作或近况随时留言交流！",
        }
    else:
        openers = {
            "family": style.get("en_family_opener") or f"Hey {q_name}! Everything's going well on my end — ",
            "close_friend": f"Hey {q_name}! So good hearing from you — ",
            "friend": f"Hi {q_name}! Doing well lately — ",
            "colleague": f"Hi {q_name}, thanks for checking in! Things have been going smoothly — ",
        }
        closers = {
            "family": "Hope you're eating well and getting good rest too!",
            "close_friend": "How have things been on your side? Let's catch up live soon!",
            "friend": "What have you been up to lately?",
            "colleague": "Hope your week is going smoothly as well!",
        }

    opener = openers.get(resolved_tier, openers["friend"])
    closer = closers.get(resolved_tier, closers["friend"])

    facts = [_naturalize_memo_first_person(m["fact_summary"], lang) for m in selected_memories]

    if missing_answer:
        if lang == "zh":
            prefix = f"{opener}{facts[0]}。不过" if (partial_only and facts) else opener
            return (
                f"{prefix}你问的这个具体细节我还没记在最近的备忘里，不敢乱编哈哈。"
                f"我已经把这个问题记到 {o_name} 的下一次「日常打卡」里啦，等本人回答后就会第一时间更新给你！"
            )
        prefix = f"{opener}{facts[0]}. Though on that specific question, " if (partial_only and facts) else opener
        return (
            f"{prefix}I haven't logged that specific detail in my memory notes yet so I don't want to guess! "
            f"I've queued your question into {o_name}'s next Daily Check-In so the real {o_name} can answer it for you soon."
        )

    if not facts:
        if lang == "zh":
            return f"{opener}我最近还没录新的日常备忘呢，你有什么想问我的直接留言，我下次打卡时回复你！"
        return f"{opener}I haven't recorded fresh check-in memos for this circle yet — feel free to ask me anything specific and I'll queue it for my next check-in!"

    if lang == "zh":
        joined = "；另外，".join(facts)
        return f"{opener}{joined}。{closer}"

    if len(facts) == 1:
        body = facts[0]
    else:
        body = f"{facts[0]}. Also, {facts[1]}"
    return f"{opener}{body}. {closer}"


async def _gemini_extract_memories(
    user: dict[str, Any],
    answer_text: str,
    policies: list[dict[str, Any]],
    linked_question: dict[str, Any] | None,
) -> list[dict[str, Any]] | None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    policy_summary = "\n".join(
        f"- {p['tier']}: TELL=[{p['tell_notes']}] | DONT_TELL=[{p['dont_tell_notes']}]"
        for p in policies
    )
    tz_name = user.get("timezone") or "America/Los_Angeles"
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo("America/Los_Angeles")
    today_local = datetime.now(tz).strftime("%Y-%m-%d (%A)")

    q_ctx = f"Answering peer question: {linked_question['question_text']} (from tier {linked_question['asker_tier_snapshot']})" if linked_question else "Casual daily check-in"
    prompt = (
        f"Current local date for {user['display_name']}: {today_local}.\n"
        f"Extract atomic personal memory facts from {user['display_name']}'s message ({q_ctx}).\n"
        f"Resolve relative date words ('today', 'yesterday', 'Friday', '昨天', '周五') against {today_local} and preserve clear dates.\n"
        f"Preserve original language (English, Mandarin, or bilingual).\n"
        f"Owner's sharing policies:\n{policy_summary}\n\n"
        f"User message: {answer_text}\n\n"
        f"Return strict JSON array of objects with keys: "
        f"fact_summary (first-person string), topic (one of family, work, food, holiday_plan, weather_location, fun_hobby, health, daily_life), "
        f"allowed_tiers (subset of ['family','close_friend','friend','colleague'])."
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(
                url,
                headers={"x-goog-api-key": api_key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
                },
            )
            resp.raise_for_status()
            data = resp.json()
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(raw_text)
            if isinstance(parsed, list) and parsed:
                return parsed
    except Exception:
        return None
    return None


async def _gemini_twin_reply(
    owner: dict[str, Any],
    querier: dict[str, Any],
    resolved_tier: str,
    edge_note: str,
    policy: dict[str, Any],
    permitted_memories: list[dict[str, Any]],
    message_text: str,
    lang: str,
) -> dict[str, Any] | None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    mem_bullets = "\n".join(f"- [{m['topic']}] {m['fact_summary']}" for m in permitted_memories) or "(No permitted memories yet)"
    prompt = (
        f"You are {owner['display_name']}'s Virtual Twin speaking in first person ('I' / '我') to {querier['display_name']}.\n"
        f"{owner['display_name']} classifies {querier['display_name']} strictly as relationship tier: '{resolved_tier}'.\n"
        f"Tone guideline for '{resolved_tier}': {policy.get('tone_style', '')}\n"
        f"What to emphasize: {policy.get('tell_notes', '')}\n"
        f"Personal relationship note: {edge_note}\n"
        f"Permitted memories (ONLY use facts listed here; NEVER invent life events):\n{mem_bullets}\n\n"
        f"{querier['display_name']} says: {message_text}\n\n"
        f"Respond naturally in {'Mandarin Chinese' if lang == 'zh' else 'English'} (2-4 sentences). "
        f"If they ask a specific question NOT covered in Permitted memories, do not invent an answer: say naturally you haven't logged that yet and will queue it for {owner['display_name']}'s next daily check-in, and set unanswered=true.\n"
        f"Return strict JSON: {{\"reply_text\": \"...\", \"unanswered\": true/false}}"
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(
                url,
                headers={"x-goog-api-key": api_key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0.4},
                },
            )
            resp.raise_for_status()
            data = resp.json()
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(raw_text)
            if isinstance(parsed, dict) and parsed.get("reply_text"):
                return parsed
    except Exception:
        return None
    return None
