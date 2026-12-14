"""Biographer & Local-News Daily Check-In Interviewer Engine.

Acts like a warm, curious personal biographer & life chronicler:
1. Fetches real-time local/city/state/country headlines via free Google News RSS (EN + zh-CN),
   filters out violent crime/grisly tragedies, deduplicates overlapping stories, and weaves real
   headlines into personal, daily-life reflection questions.
2. Digs deeper into the user's existing memories (follow-up probing like an author writing a scene).
3. Explores rich biographical chapters (origins, family traditions, turning points, sensory micro-moments).
4. Always prioritizes unanswered peer questions looped back from Virtual Twin chats in 'auto' mode.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

import httpx

from . import ai_engine, db

NEWS_CACHE_TTL_SEC = 900.0  # 15 minutes
_NEWS_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}

CRIME_TRAGEDY_BLOCK_RE = re.compile(
    r"\b(murder|murdered|homicide|shooting|shootout|shot dead|stabbing|stabbed|killed|kills|"
    r"dies|dead|death|fatal|fatality|assault|sexual|rape|abused|kidnap|fugitive|arrested|indicted|"
    r"suicide|terror|massacre|crash kills|body found|pedestrian struck)\b|"
    r"(身亡|遇难|凶杀|命案|坠亡|枪击|死亡|致死|尸体|逮捕|刑拘|强奸|自杀|惨剧|车祸致)",
    re.IGNORECASE,
)

LENS_CATALOG: list[dict[str, str]] = [
    {"id": "auto", "label": "Auto Biographer · 智能传记混搭"},
    {"id": "local_news", "label": "Nearby News · 身边今日头条"},
    {"id": "memory_followup", "label": "Story Follow-Up · 顺着记忆追问"},
    {"id": "sensory_daily", "label": "Today's Scene · 生活切片"},
    {"id": "life_story", "label": "Life Chapters · 人生篇章"},
]

BIOGRAPHER_LIFE_CHAPTERS: list[dict[str, str]] = [
    {
        "chapter": "Table Traditions · 餐桌记忆",
        "bilingual": (
            "If I were writing a chapter in your biography titled 'The Dish That Feels Like Home,' "
            "what specific meal from your family's kitchen or neighborhood would open that chapter—and who is sitting across the table? "
            "如果给你的生活传记写一章《最有家味的一道菜》，你会选哪道菜做开头？当时餐桌对面坐着谁？"
        ),
        "en": (
            "If I were writing a chapter in your biography titled 'The Dish That Feels Like Home,' "
            "what specific meal would open that chapter—and what memory or person is tied to its aroma?"
        ),
        "zh": (
            "如果我要给您的生活传记写一章《最有家味的一道菜》，您会选哪道菜做开篇？每次闻到那个味道，脑海里最先浮现出谁的身影？"
        ),
    },
    {
        "chapter": "First Impressions of Your City · 初到这座城",
        "bilingual": (
            "Think back to your very first week living in {city}. What surprised you most about the rhythm of daily life here compared to today? "
            "回想你刚来到 {city} 的第一个星期，这座城市当时给你的第一印象是什么？和现在的日常相比有什么变化？"
        ),
        "en": (
            "Take me back to your very first month living in {city}—what street, weather quirk, or local habit surprised you most when you arrived?"
        ),
        "zh": (
            "带我回到您刚在 {city} 生活的那段日子吧——当时这里的街道、气候或者街坊习惯，有什么最让您印象深刻的小细节？"
        ),
    },
    {
        "chapter": "Generational Echoes · 家风与传承",
        "bilingual": (
            "Biographers love small habits passed down without anyone noticing: what's one everyday phrase, cooking trick, or life habit you picked up from your parents—or see echoed in the younger generation? "
            "传记作家最爱捕捉代际之间不经意的小默契：你身上有没有哪句口头禅、做菜习惯或处事方式是从父母那儿传下来的，或者在晚辈身上看到了影子？"
        ),
        "en": (
            "What is one small everyday habit, saying, or kitchen trick you inherited from an older family member without even realizing it until years later?"
        ),
        "zh": (
            "生活里常常有代代相传的小印记：您身上有没有哪个生活习惯、口头禅或者拿手绝活，是从长辈那儿学来、又想传给家里年轻人的？"
        ),
    },
    {
        "chapter": "Unplanned Detours · 意外的转折",
        "bilingual": (
            "Some of life's best stories start with a tiny detour—a chance meeting, a missed train, or trying something on a whim. Did any small spontaneous decision ever change your routine for the better? "
            "很多好故事都始于一次小小的偶然——比如临时起意去的地方、偶遇的人。你最近或过去有没有哪次“临时起意”带来了意外的惊喜？"
        ),
        "en": (
            "Every good biography has happy accidents: what's a small spontaneous choice—a class, a trip, a hobby, or a chance conversation—that ended up meaning a lot to you?"
        ),
        "zh": (
            "好故事往往来自不经意的偶遇：您有没有哪次临时起意去逛的地方、新学的爱好，或者偶然结识的朋友，后来成了生活里很珍贵的一部分？"
        ),
    },
    {
        "chapter": "Seasonal Rituals · 四季仪式感",
        "bilingual": (
            "As December settles into {city}, do you have a personal winter ritual—a favorite coat, a warm drink, a holiday tradition, or a walk you take every year when the air turns crisp? "
            "十二月到了，在 {city} 入冬的这段时间里，你有没有属于自己的入冬小仪式——比如必吃的一口热乎食物、常走的一条路，或者每年年底必做的一件事？"
        ),
        "en": (
            "Every season has its own texture: as winter settles over {city}, what small ritual, comfort food, or yearly tradition makes December feel truly like December for you?"
        ),
        "zh": (
            "每到十二月深冬，在 {city} 的日子里，您有没有什么雷打不动的过冬小仪式——比如爱喝的一碗热汤、爱晒太阳的角落，或是年底心里的期盼？"
        ),
    },
    {
        "chapter": "Quiet Pride · 心底的小骄傲",
        "bilingual": (
            "Forget formal resumes for a moment—what is something quiet you pulled off this year (fixing something, caring for someone, keeping a habit) that deserves a paragraph in your story? "
            "抛开正式的工作成绩不谈——今年生活里有没有哪件看似不起眼、但你自己心里挺得意的小事（比如坚持了一个习惯、照顾好了家人、做好了一顿饭）？"
        ),
        "en": (
            "Stepping away from resumes and big milestones: what is one quiet thing you did recently—for yourself, a friend, or your home—that you're genuinely proud of?"
        ),
        "zh": (
            "不说大道理，只聊生活里的小成就：最近这段时间，有没有哪件小事——哪怕是做成功一道新菜、赢了一盘棋、或者帮了别人一个小忙——让您心里挺舒坦挺自豪的？"
        ),
    },
]

SENSORY_DAILY_PROMPTS: list[dict[str, str]] = [
    {
        "chapter": "10-Minute Documentary · 十分钟纪录片",
        "bilingual": (
            "Imagine a documentary filmmaker followed you for just 10 quiet minutes today in {city}—no staging allowed. What scene would the camera capture, and what background sounds would be playing? "
            "假如今天有一位纪录片导演在 {city} 跟拍你最真实的十分钟，镜头里会拍到怎样的画面和周围的声音？"
        ),
        "en": (
            "If a documentary camera quietly followed you for 10 ordinary minutes today in {city}, what scene would it capture—and what details in the room or street would stand out?"
        ),
        "zh": (
            "假如今天有一台纪录片摄影机在 {city} 拍下您最寻常的十分钟生活画面，镜头里会是什么场景？周围有什么声音或气味？"
        ),
    },
    {
        "chapter": "Out-of-Town Guest · 带朋友逛一天",
        "bilingual": (
            "Suppose a dear friend landed in {city} tonight with three free hours and asked you—not a guidebook—where to go for a bite or a walk. Where would you take them right now? "
            "假如今晚有位好久不见的老朋友突然来到 {city}，只有三个小时空闲，不看旅游攻略只听你的，你会带TA去哪儿吃点东西或走走？"
        ),
        "en": (
            "If a close friend landed in {city} tonight with three free hours and refused tourist traps, which neighborhood spot or local bite would you take them to?"
        ),
        "zh": (
            "假如今晚有位知心老友来 {city} 看您，只有半天时间、不去游客扎堆的景点，您最想带TA去附近哪家馆子或者哪条街走走？"
        ),
    },
    {
        "chapter": "Micro-Joy of the Day · 今日小确幸",
        "bilingual": (
            "Biographers pay attention to tiny sparks: what was the single best five-minute stretch of your day today—a first sip of coffee, a funny message, a shaft of sunlight, or finishing a nagging task? "
            "好的传记藏在细节里：回想今天从早到现在，最让你觉得放松或嘴角上扬的那五分钟是什么时候？"
        ),
        "en": (
            "Zooming in on today: what was the single best five-minute moment of your day so far—a great cup of coffee/tea, a quick laugh, or stepping outside into fresh air?"
        ),
        "zh": (
            "把镜头拉近到今天：从早上醒来到现在，最让您觉得舒心、放松或者会心一笑的那五分钟是什么时刻？"
        ),
    },
    {
        "chapter": "Neighborhood Soundtrack · 街角烟火气",
        "bilingual": (
            "When you step outside in {city} this week, what small sign tells you what season or mood the neighborhood is in—holiday lights, street vendors, rain on pavement, or students rushing by? "
            "这周在 {city} 出门时，街上有没有什么小细节让你一下子感受到现在的季节和烟火气——比如街边的灯光、热气腾腾的小店，还是路人的穿搭？"
        ),
        "en": (
            "When you stepped outside or looked out the window in {city} recently, what small detail immediately gave away the mood or season of your neighborhood?"
        ),
        "zh": (
            "这几天在 {city} 出门或往窗外看时，街坊四邻有没有什么小画面让您一下子感受到眼下的季节气息和生活烟火味？"
        ),
    },
]


def _contains_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


def parse_location_parts(user: dict[str, Any]) -> dict[str, str]:
    raw = (user.get("location_area") or user.get("role_subtitle") or "San Francisco, California, USA").strip()
    # Strip UTC offset if coming from role_subtitle
    raw = re.sub(r"·?\s*UTC[+-]\d+", "", raw).strip(" ·,")
    parts = [p.strip() for p in re.split(r"[,，]", raw) if p.strip()]
    city = parts[0] if parts else "San Francisco"
    region = parts[1] if len(parts) >= 2 else city
    country = parts[2] if len(parts) >= 3 else ("中国" if _contains_cjk(raw) else "USA")
    is_zh_region = _contains_cjk(raw) or any(
        k in raw.lower() for k in ("beijing", "shanghai", "china", "shenzhen", "guangzhou", "chengdu", "taipei", "hong kong")
    )
    return {
        "full": raw,
        "city": city,
        "region": region,
        "country": country,
        "is_zh_region": "1" if is_zh_region else "",
    }


def _clean_rss_title(raw_title: str) -> tuple[str, str]:
    title = raw_title.strip()
    source = "Local News"
    if " - " in title:
        head, tail = title.rsplit(" - ", 1)
        if 2 <= len(tail) <= 36:
            title = head.strip()
            source = tail.strip()
    return title, source


def _classify_headline_theme(headline: str) -> str:
    lower = headline.lower()
    if any(k in lower for k in ("earthquake", "quake", "tremor", "magnitude", "地震")):
        return "quake_alert"
    if any(
        k in lower
        for k in (
            "weather", "cold", "chill", "frigid", "snow", "flakes", "storm", "rain", "atmospheric river",
            "wind", "sunny", "temperature", "freeze", "天气", "降温", "降雪", "飘雪", "寒", "气温", "冰点", "晴", "大雨",
        )
    ):
        return "cold_snow_weather"
    if any(
        k in lower
        for k in (
            "restaurant", "food", "dining", "chef", "cafe", "coffee", "bakery", "dish", "menu", "michelin",
            "美食", "餐厅", "中餐", "申遗", "小吃", "火锅", "咖啡", "菜", "老字号",
        )
    ):
        return "food_culinary"
    if any(
        k in lower
        for k in (
            "festival", "concert", "music", "museum", "art", "theater", "movie", "film", "exhibit", "holiday",
            "演唱会", "文化", "展览", "博物馆", "电影", "音乐", "艺术", "文旅", "庙会", "非遗",
        )
    ):
        return "festival_music_arts"
    if any(
        k in lower
        for k in ("school", "student", "university", "college", "campus", "phone-free", "education", "学校", "大学", "学生", "校园")
    ):
        return "school_youth_campus"
    if any(
        k in lower
        for k in ("ai", "tech", "robot", "waymo", "self-driving", "startup", "transit", "train", "subway", "科技", "数字", "人工智能", "地铁", "高铁")
    ):
        return "tech_work_future"
    if any(
        k in lower
        for k in ("park", "trail", "hiking", "marathon", "football", "basketball", "warriors", "seahawks", "celtics", "公园", "徒步", "滑雪", "体育", "比赛")
    ):
        return "sports_outdoors_park"
    return "city_life_general"


def _headline_tokens(text: str) -> set[str]:
    en_words = {
        w for w in re.findall(r"[a-zA-Z]{3,}", text.lower())
        if w not in {"the", "and", "for", "with", "from", "could", "about", "after", "into", "area", "new", "bay", "san", "francisco"}
    }
    zh_bigrams: set[str] = set()
    for seq in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        for i in range(len(seq) - 1):
            zh_bigrams.add(seq[i : i + 2])
    return en_words | zh_bigrams


def _is_near_duplicate(headline: str, existing_list: list[dict[str, Any]], theme: str) -> bool:
    toks = _headline_tokens(headline)
    same_theme_count = sum(1 for item in existing_list if item["theme"] == theme)
    # Limit at most 2 items of the exact same theme so the menu is eclectic and creative!
    if same_theme_count >= 2:
        return True
    for item in existing_list:
        other = _headline_tokens(item["headline"])
        if toks and other:
            jaccard = len(toks & other) / float(len(toks | other))
            if jaccard >= 0.34:
                return True
    return False


async def _fetch_single_rss(client: httpx.AsyncClient, query: str, scope_label: str, use_zh: bool) -> list[dict[str, Any]]:
    encoded = urllib.parse.quote(query)
    if use_zh:
        url = f"https://news.google.com/rss/search?q={encoded}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
    else:
        url = f"https://news.google.com/rss/search?q={encoded}&hl=en-US&gl=US&ceid=US:en"
    try:
        resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0"})
        if resp.status_code != 200:
            return []
        root = ET.fromstring(resp.text)
        items: list[dict[str, Any]] = []
        for elem in root.findall("./channel/item")[:10]:
            raw_t = elem.findtext("title") or ""
            pub_date = elem.findtext("pubDate") or ""
            headline, source = _clean_rss_title(raw_t)
            if len(headline) < 10 or CRIME_TRAGEDY_BLOCK_RE.search(headline):
                continue
            theme = _classify_headline_theme(headline)
            hid = "news_" + hashlib.sha1(headline.encode("utf-8")).hexdigest()[:10]
            items.append(
                {
                    "id": hid,
                    "headline": headline,
                    "source": source,
                    "scope": scope_label,
                    "theme": theme,
                    "published": pub_date[:16],
                }
            )
        return items
    except Exception:
        return []


async def fetch_area_news_topics(user: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]:
    """Fetch 4-6 diverse, safe, real-world headlines across Nearby City, State/Region, and Country."""
    loc = parse_location_parts(user)
    pref_lang = user.get("preferred_lang", "bilingual")
    use_zh = True if pref_lang == "zh" else (False if pref_lang == "en" else bool(loc["is_zh_region"]))
    cache_key = f"{loc['full']}|{'zh' if use_zh else 'en'}"

    now = time.time()
    if not force_refresh and cache_key in _NEWS_CACHE:
        ts, cached_items = _NEWS_CACHE[cache_key]
        if now - ts < NEWS_CACHE_TTL_SEC and cached_items:
            return cached_items

    city = loc["city"]
    region = loc["region"]
    country = loc["country"]

    if use_zh:
        queries = [
            (f"{city} (天气 OR 降雪 OR 公园 OR 交通 OR 周末) when:4d", f"{city} · 本地动态"),
            (f"{city} (美食 OR 餐厅 OR 文化 OR 展览 OR 非遗 OR 演出) when:5d", f"{city} · 文化美食"),
            (f"{country} (生活 OR 旅游 OR 科技 OR 传统美食) when:4d", f"{country} · 热门话题"),
        ]
    else:
        queries = [
            (f"{city} (weather OR earthquake OR park OR transit OR neighborhood) when:3d", f"{city} · Nearby"),
            (f"{city} {region} (restaurant OR food OR festival OR museum OR music OR university) when:5d", f"{region} · Culture & Food"),
            (f"{country} (lifestyle OR food trend OR travel OR holiday tradition OR technology) when:3d", f"{country} · National Pulse"),
        ]

    async with httpx.AsyncClient(timeout=3.6, follow_redirects=True) as client:
        bucket_results = await asyncio.gather(
            *[_fetch_single_rss(client, q, scope, use_zh) for q, scope in queries]
        )

    curated: list[dict[str, Any]] = []
    # Interleave across buckets (Nearby -> Culture/Region -> Country) for maximum variety!
    max_len = max((len(b) for b in bucket_results), default=0)
    for idx in range(max_len):
        for bucket in bucket_results:
            if idx < len(bucket):
                cand = bucket[idx]
                if not _is_near_duplicate(cand["headline"], curated, cand["theme"]):
                    curated.append(cand)
                if len(curated) >= 5:
                    break
        if len(curated) >= 5:
            break

    if not curated:
        curated = _offline_fallback_news(city, region, use_zh)

    _NEWS_CACHE[cache_key] = (now, curated)
    return curated


def _offline_fallback_news(city: str, region: str, use_zh: bool) -> list[dict[str, Any]]:
    if use_zh:
        return [
            {
                "id": "news_fb_zh_1",
                "headline": f"{city}本周迎来入冬降温，市民纷纷开启冬日暖身美食模式",
                "source": "本地生活报",
                "scope": f"{city} · 本地动态",
                "theme": "cold_snow_weather",
                "published": "Today",
            },
            {
                "id": "news_fb_zh_2",
                "headline": f"{city}多项传统风味美食与老字号手艺入选年度文化体验榜单",
                "source": "文化周刊",
                "scope": f"{city} · 文化美食",
                "theme": "food_culinary",
                "published": "Today",
            },
        ]
    return [
        {
            "id": "news_fb_en_1",
            "headline": f"Crisp December cold snap sweeps across {city} and {region} this week",
            "source": "Regional Weather Desk",
            "scope": f"{city} · Nearby",
            "theme": "cold_snow_weather",
            "published": "Today",
        },
        {
            "id": "news_fb_en_2",
            "headline": f"Neighborhood restaurants and bakeries in {city} roll out winter comfort menus",
            "source": "City Dining Guide",
            "scope": f"{region} · Culture & Food",
            "theme": "food_culinary",
            "published": "Today",
        },
    ]


def _craft_news_biographer_question(
    user: dict[str, Any],
    news_item: dict[str, Any],
    city: str,
) -> str:
    pref = user.get("preferred_lang", "bilingual")
    headline = news_item["headline"]
    source = news_item["source"]
    theme = news_item["theme"]

    if pref == "zh":
        templates_zh = {
            "quake_alert": (
                f"今天看到 {city} 附近的新闻：《{headline}》（{source}）。"
                f"作为记录您生活的访谈官，我特别好奇：当时您在做什么、有感觉到晃动吗？遇到这种突发小插曲，您第一反应最想联系谁？"
            ),
            "cold_snow_weather": (
                f"刚刷到 {city} 这边的天气新闻：《{headline}》（{source}）。"
                f"每次遇到这样的天气变化，您家里或日常有什么特别的“御寒仪式感”？比如最馋哪一口热乎菜，或者出门有什么习惯？"
            ),
            "food_culinary": (
                f"今天看到一条很有意思的美食文化话题：《{headline}》（{source}）。"
                f"如果把您的个人美食地图写进传记里，在 {city} 或者老家，哪道菜或哪家小馆子是您心目中无可替代的“白月光”？背后有什么故事？"
            ),
            "festival_music_arts": (
                f"今天 {city} 文化圈有条新闻：《{headline}》（{source}）。"
                f"聊到演出、展览和文化活动，您最近一次被某首歌、某部老电影或某个现场打动是什么时候？"
            ),
            "school_youth_campus": (
                f"今天看到一条关于校园和年轻一代的新闻：《{headline}》（{source}）。"
                f"站在您的人生阅历回看，您读书年代的校园日常和现在的孩子们最大的不同是什么？有什么想留给晚辈的小故事吗？"
            ),
            "tech_work_future": (
                f"今天看到一条科技与生活变迁的新闻：《{headline}》（{source}）。"
                f"回想这几年在 {city} 的生活，哪样新科技或新变化最实实在在地改变了您的日常习惯？"
            ),
            "sports_outdoors_park": (
                f"刚看到 {city} 本地动态：《{headline}》（{source}）。"
                f"说到户外活动和锻炼，您在 {city} 最喜欢去散步、透透气或者活动筋骨的地方是哪儿？通常跟谁一起去？"
            ),
            "city_life_general": (
                f"今天在 {news_item['scope']} 看到一条新闻：《{headline}》（{source}）。"
                f"如果把今天当作您个人传记里的一个日常切面，这件事跟您身边的生活有什么共鸣，或者让您联想到什么往事？"
            ),
        }
        return templates_zh.get(theme, templates_zh["city_life_general"])

    templates_en = {
        "quake_alert": (
            f"Today's {city} headlines caught a dramatic moment: \"{headline}\" ({source}). "
            f"For your life chronicle—where were you when it happened, did you feel it, and who or what was your very first thought?"
        ),
        "cold_snow_weather": (
            f"Spotted in {city} news today: \"{headline}\" ({source}). "
            f"When weather like this rolls into {city}, how does it change the mood of your day—do you have a go-to comfort meal, cozy indoor ritual, or winter memory it brings back?"
        ),
        "food_culinary": (
            f"A tasty story popped up around {news_item['scope']}: \"{headline}\" ({source}). "
            f"Like a biographer mapping your personal taste—what local dish, hidden-gem spot in {city}, or family recipe deserves a permanent page in your story?"
        ),
        "festival_music_arts": (
            f"Cultural news making waves near {city}: \"{headline}\" ({source}). "
            f"It made me curious about your cultural soundtrack—what concert, festival, film, or local event has left the strongest mark on you?"
        ),
        "school_youth_campus": (
            f"People around {news_item['scope']} are talking about this headline today: \"{headline}\" ({source}). "
            f"Comparing today's campus and school world with your own growing-up years (or your family's experience), what contrast strikes you the most?"
        ),
        "tech_work_future": (
            f"In today's headlines: \"{headline}\" ({source}). "
            f"As someone living through this chapter in {city}, how do shifts like this show up in your own daily routine—exciting, overrated, or quietly useful?"
        ),
        "sports_outdoors_park": (
            f"Local buzz around {city} today: \"{headline}\" ({source}). "
            f"Speaking of local energy and getting outdoors—where is your favorite spot around {city} to clear your head, walk, or cheer something on?"
        ),
        "city_life_general": (
            f"Today's {news_item['scope']} news features \"{headline}\" ({source}). "
            f"If a biographer paired today's local headline with a snapshot of your real day in {city}, what's your personal take—or what was actually on your mind today?"
        ),
    }
    en_q = templates_en.get(theme, templates_en["city_life_general"])
    if pref == "en":
        return en_q

    # Bilingual mode: natural English biographer lead + succinct Chinese conversational hook
    zh_hooks = {
        "quake_alert": "你当时在做什么，有感觉到吗？",
        "cold_snow_weather": "遇到这种天气，你今天最想吃点什么热乎的或者怎么过？",
        "food_culinary": "如果写进你的个人美食传记，你最想记录哪道菜或哪家店的故事？",
        "festival_music_arts": "这让你想到自己哪次印象深刻的文化或音乐体验吗？",
        "school_youth_campus": "回想你自己的学生时代或家里孩子的经历，你有什么感触？",
        "tech_work_future": "这种变化在你平时的生活里感受明显吗？",
        "sports_outdoors_park": "在你的城市里，你平时最喜欢去哪个角落放松或走走？",
        "city_life_general": "看到今天身边这条新闻，你有什么想法或者今天自己身边发生了什么小故事？",
    }
    return f"{en_q} {zh_hooks.get(theme, zh_hooks['city_life_general'])}"


async def _craft_memory_followup_question(
    user: dict[str, Any],
    memories: list[dict[str, Any]],
    recent_interviewer_blob: str,
) -> tuple[str, dict[str, Any]] | None:
    """Act like an observant biographer reading the user's existing memos and asking for the story behind one."""
    if not memories:
        return None
    pref = user.get("preferred_lang", "bilingual")

    for mem in memories:
        raw_summary = mem["fact_summary"]
        parts = [p.strip() for p in raw_summary.split("||")]
        en_fact = parts[0]
        zh_fact = parts[1] if len(parts) > 1 else parts[0]
        if pref == "zh" and not _contains_cjk(zh_fact):
            zh_fact = await ai_engine.translate_text(zh_fact, "zh")
        elif pref == "en" and _contains_cjk(en_fact):
            en_fact = await ai_engine.translate_text(en_fact, "en")
        anchor_preview = (zh_fact if pref == "zh" else en_fact)[:48]

        # Skip if we literally just probed this exact memory snippet in recent turns
        if anchor_preview[:18] in recent_interviewer_blob:
            continue

        lower = raw_summary.lower()
        meta = {
            "lens": "memory_followup",
            "lens_label": "Biographer Follow-Up · 记忆深挖",
            "memory_snippet": anchor_preview + ("…" if len(en_fact) > 48 else ""),
        }

        if any(k in lower for k in ("chinese restaurant", "中餐厅", "restaurant", "火锅", "红烧排骨", "bakery", "coffee", "手冲咖啡")):
            if pref == "zh":
                q = (
                    f"翻看您之前的记录，您提到过「{zh_fact}」。"
                    f"像写人物传记一样把镜头拉近一点：当时餐桌上哪道菜或哪杯饮品最惊艳？席间聊起什么让您印象最深的一句话？"
                )
            elif pref == "en":
                q = (
                    f"In an earlier note you mentioned: \"{en_fact}.\" "
                    f"Let's paint the scene like a biographer—what dish or flavor stole the show, and what moment from that table do you most want to remember years from now?"
                )
            else:
                q = (
                    f"Earlier you shared: \"{en_fact}.\" "
                    f"Like a biographer zooming into that scene—what specific dish did you order, and what was the best part of the conversation at the table? 当时点了什么最难忘的菜，聊了什么开心的话题？"
                )
            return q, meta

        if any(k in lower for k in ("retired", "退休", "ex-colleague", "前同事", "roadmap", "work", "工作")):
            if pref == "zh":
                q = (
                    f"您之前记下一笔：「{zh_fact}」。"
                    f"作为您的生活记录者，我很想追问一句：那次交流里有没有哪句话触动了您对未来生活或事业新阶段的想象？"
                )
            elif pref == "en":
                q = (
                    f"Looking back at your note—\"{en_fact}\"—a biographer always wonders about the subtext: "
                    f"did that moment spark any reflection on how your own craft is evolving, or what a fulfilling next chapter looks like for you?"
                )
            else:
                q = (
                    f"Following up on your note—\"{en_fact}\"—what lingered with you most afterward? "
                    f"Did they share a story or piece of wisdom worth saving in your own life notes? 那次经历有没有哪句话或瞬间让你挺有感触的？"
                )
            return q, meta

        if any(k in lower for k in ("final exam", "期末", "christmas", "圣诞", "son", "儿子", "太极", "象棋")):
            if pref == "zh":
                q = (
                    f"顺着您之前提到的「{zh_fact}」继续往下聊："
                    f"在这段日子里，有没有哪个特别温馨或有趣的小插曲（比如一句玩笑话、一个小约定），值得我们单独记进回忆录里？"
                )
            elif pref == "en":
                q = (
                    f"You mentioned earlier: \"{en_fact}.\" "
                    f"If we capture the human story behind that headline—what small ritual, inside joke, or plan are you looking forward to most around it?"
                )
            else:
                q = (
                    f"Digging one layer deeper into what you shared earlier (\"{en_fact}\"): "
                    f"what is the one small moment or tradition around this that you're most looking forward to? 这件事背后有没有什么你特别期待的小约定或细节？"
                )
            return q, meta

        # General memory deep-dive fallback
        if pref == "zh":
            q = f"回看您之前记录的「{zh_fact}」，如果要给这段经历补上一个生动的细节——当时现场的气氛或您心里的感受是怎样的？"
        else:
            q = (
                f"Revisiting your note—\"{en_fact}\"—if a biographer asked you for one sensory detail or untold backstory behind that moment, what would you add?"
            )
        return q, meta

    return None


async def _gemini_biographer_question(
    user: dict[str, Any],
    chosen_lens: str,
    city: str,
    full_location: str,
    news_item: dict[str, Any] | None,
    memories: list[dict[str, Any]],
) -> str | None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    pref = user.get("preferred_lang", "bilingual")
    lang_instr = (
        "Mandarin Chinese"
        if pref == "zh"
        else "English"
        if pref == "en"
        else "English followed by a short natural Mandarin hook"
    )
    mem_context = "\n".join(f"- {m['fact_summary'].split('||')[0].strip()}" for m in memories[:4]) or "(None yet)"
    news_ctx = (
        f"Today's real local/regional headline in {full_location}: \"{news_item['headline']}\" ({news_item['source']}, {news_item['scope']})."
        if news_item
        else f"User lives in {full_location}."
    )
    prompt = (
        f"You are a warm, observant, creative personal biographer interviewing {user['display_name']} (living in {full_location}) "
        f"to capture vivid personal memories.\n"
        f"Interview lens: {chosen_lens}\n"
        f"{news_ctx}\n"
        f"Existing memories known about {user['display_name']}:\n{mem_context}\n\n"
        f"Write ONE specific, creative, non-generic 2-sentence interview question in {lang_instr}. "
        f"If a headline is provided, weave that real headline naturally into a personal question about their daily life, tastes, or memories. "
        f"Avoid generic 'How was your week?' clichés."
    )
    model = os.environ.get("VMT_GEMINI_MODEL", "gemini-2.5-flash")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(
                url,
                headers={"x-goog-api-key": api_key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.75},
                },
            )
            resp.raise_for_status()
            text = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
            return text if len(text) > 15 else None
    except Exception:
        return None


async def generate_biographer_checkin_prompt(
    user: dict[str, Any],
    lens: str = "auto",
    selected_news_id: str | None = None,
) -> dict[str, Any]:
    """Generate a creative biographer interview question grounded in:
    - Looped-back peer questions (priority in 'auto' mode),
    - Live nearby/city/state/country news headlines,
    - Deep-dive follow-ups on the user's existing memories,
    - Biographical chapters & micro-documentary daily scenes."""
    pending = db.list_pending_questions_for_owner(user["id"], status="PENDING")
    pref_lang = user.get("preferred_lang", "bilingual")
    loc = parse_location_parts(user)
    city = loc["city"]

    # 1. If in 'auto' mode (and user didn't explicitly click a news headline), honor pending peer questions first!
    if lens == "auto" and not selected_news_id and pending:
        pq = pending[0]
        asker = pq["asker_name"]
        tier_en = pq["asker_tier_snapshot"].replace("_", " ")
        tier_zh = {
            "family": "家人",
            "close_friend": "密友",
            "friend": "朋友",
            "colleague": "同事",
        }.get(pq["asker_tier_snapshot"], "亲友")

        q_text_display = pq["question_text"]
        if pref_lang == "zh" and not _contains_cjk(q_text_display):
            q_text_display = await ai_engine.translate_text(q_text_display, "zh")
        elif pref_lang == "en" and _contains_cjk(q_text_display):
            q_text_display = await ai_engine.translate_text(q_text_display, "en")

        if pref_lang == "zh":
            prompt_text = (
                f"作为您的生活传记访谈官，咱们先回应最关心您的人：您的{tier_zh} {asker} 之前找过您的分身，问了一个备忘里还没有答案的问题——"
                f"“{q_text_display}” 这件事最新进展如何，背后有什么细节要我一并记下来吗？"
            )
        elif pref_lang == "en":
            prompt_text = (
                f"A good biographer starts with the people asking after you: your {tier_en} {asker} asked your twin earlier, "
                f"\"{q_text_display}\" — what's the real story or latest update so I can record it properly?"
            )
        else:
            prompt_text = (
                f"Before we dive into today's chapter—your {tier_en} {asker} checked in with your twin and asked: "
                f"\"{q_text_display}\" —— 这件事最新情况怎么样？顺便跟我聊聊细节，我帮你记进备忘录！"
            )
        return {
            "prompt_text": prompt_text,
            "is_loopback": True,
            "pending_question": pq,
            "topic": "loopback",
            "meta": {
                "lens": "loopback",
                "lens_label": f"Looped-Back Question from {asker} · 亲友追问",
            },
        }

    recent_turns = db.list_checkin_turns(user["id"], limit=16)
    interviewer_turns = [t for t in recent_turns if t["role"] == "interviewer"]
    recent_blob = " ".join(t["content_text"] for t in interviewer_turns[-6:])
    memories = db.list_owner_memories(user["id"])
    news_topics = await fetch_area_news_topics(user)

    # 2. If user clicked a specific news headline card, interview them on that exact headline!
    chosen_news: dict[str, Any] | None = None
    if selected_news_id:
        chosen_news = next((n for n in news_topics if n["id"] == selected_news_id), None)
        effective_lens = "local_news"
    elif lens in ("local_news", "memory_followup", "sensory_daily", "life_story"):
        effective_lens = lens
    else:
        # 'auto' biographer rotation: Local News -> Memory Follow-up -> Sensory Scene -> Life Chapter
        cycle = ["local_news", "memory_followup", "sensory_daily", "life_story"]
        effective_lens = cycle[len(interviewer_turns) % len(cycle)]
        if effective_lens == "memory_followup" and not memories:
            effective_lens = "local_news"

    # Execute chosen Biographer Lens
    if effective_lens == "local_news" and news_topics:
        if chosen_news is None:
            # Pick a headline not yet quoted in recent interviewer turns
            chosen_news = next(
                (n for n in news_topics if n["headline"][:20] not in recent_blob),
                news_topics[len(interviewer_turns) % len(news_topics)],
            )
        gem_q = await _gemini_biographer_question(user, "local_news", city, loc["full"], chosen_news, memories)
        q_text = gem_q or _craft_news_biographer_question(user, chosen_news, city)
        return {
            "prompt_text": q_text,
            "is_loopback": False,
            "pending_question": None,
            "topic": chosen_news["theme"],
            "meta": {
                "lens": "local_news",
                "lens_label": f"Inspired by {chosen_news['scope']} News · 今日身边话题",
                "news_headline": chosen_news["headline"],
                "news_source": chosen_news["source"],
                "news_scope": chosen_news["scope"],
            },
        }

    if effective_lens == "memory_followup":
        followed = await _craft_memory_followup_question(user, memories, recent_blob)
        if followed:
            q_text, meta = followed
            return {
                "prompt_text": q_text,
                "is_loopback": False,
                "pending_question": None,
                "topic": "memory_followup",
                "meta": meta,
            }
        effective_lens = "sensory_daily"

    if effective_lens == "sensory_daily":
        idx = len(interviewer_turns) % len(SENSORY_DAILY_PROMPTS)
        item = SENSORY_DAILY_PROMPTS[idx]
        key = pref_lang if pref_lang in ("en", "zh", "bilingual") else "bilingual"
        q_text = item[key].format(city=city)
        return {
            "prompt_text": q_text,
            "is_loopback": False,
            "pending_question": None,
            "topic": "daily_life",
            "meta": {
                "lens": "sensory_daily",
                "lens_label": f"Biographer Scene · {item['chapter']}",
            },
        }

    # Default / 'life_story' lens
    idx = len(interviewer_turns) % len(BIOGRAPHER_LIFE_CHAPTERS)
    item = BIOGRAPHER_LIFE_CHAPTERS[idx]
    key = pref_lang if pref_lang in ("en", "zh", "bilingual") else "bilingual"
    q_text = item[key].format(city=city)
    return {
        "prompt_text": q_text,
        "is_loopback": False,
        "pending_question": None,
        "topic": "life_story",
        "meta": {
            "lens": "life_story",
            "lens_label": f"Biography Chapter · {item['chapter']}",
        },
    }
