"""Seed the 4 core demo users (CJ, CJ's Dad, CJ's Son, and Jin) with asymmetric relationships,
enrolled bilingual voice profiles, group sharing rules, and realistic bilingual memories."""

from __future__ import annotations

from . import ai_engine, auth, db


def seed_if_empty(force_reset: bool = False) -> None:
    db.init_db()
    if force_reset:
        if db.active_storage_backend() == "firebase_firestore":
            from . import firestore_db

            firestore_db.clear_all_collections()
        else:
            with db.get_conn() as conn:
                for tbl in (
                    "reminder_deliveries",
                    "push_subscriptions",
                    "reminder_settings",
                    "chat_messages",
                    "checkin_turns",
                    "pending_questions",
                    "memories",
                    "group_policies",
                    "relationship_edges",
                    "connections",
                    "voice_profiles",
                    "users",
                ):
                    conn.execute(f"DELETE FROM {tbl};")

    if db.list_users():
        return

    default_pw_hash = auth.hash_password("1234")

    # 1. Create the 4 personas from the user's scenario
    cj = db.create_user(
        display_name="CJ",
        handle="cj",
        role_subtitle="San Francisco · UTC-8",
        location_area="San Francisco, California, USA",
        avatar_color="#B85D3B",
        timezone_str="America/Los_Angeles",
        preferred_lang="bilingual",
        gender_hint="female",
        matched_voice="zh-CN-XiaoxiaoMultilingualNeural",
        speaking_style={
            "en_family_opener": "Hey! Everything's warm and busy here — ",
            "zh_family_opener": "放心吧，我这边一切都挺好的！",
        },
        password_hash=default_pw_hash,
    )
    dad = db.create_user(
        display_name="CJ's Dad (老爸)",
        handle="dad",
        role_subtitle="Beijing · UTC+8",
        location_area="北京市, 中国",
        avatar_color="#4A6B5D",
        timezone_str="Asia/Shanghai",
        preferred_lang="zh",
        gender_hint="male",
        matched_voice="zh-CN-YunjianNeural",
        speaking_style={
            "en_family_opener": "Doing great here at home — ",
            "zh_family_opener": "闺女/乖孙，家里一切都好着呢！",
        },
        password_hash=default_pw_hash,
    )
    son = db.create_user(
        display_name="CJ's Son (Leo)",
        handle="son",
        role_subtitle="Boston Campus · UTC-5",
        location_area="Boston, Massachusetts, USA",
        avatar_color="#3D6B8E",
        timezone_str="America/New_York",
        preferred_lang="bilingual",
        gender_hint="male",
        matched_voice="zh-CN-YunxiNeural",
        password_hash=default_pw_hash,
    )
    jin = db.create_user(
        display_name="Jin",
        handle="jin",
        role_subtitle="Seattle · UTC-8",
        location_area="Seattle, Washington, USA",
        avatar_color="#8C5E3C",
        timezone_str="America/Los_Angeles",
        preferred_lang="bilingual",
        gender_hint="female",
        matched_voice="en-US-EmmaMultilingualNeural",
        password_hash=default_pw_hash,
    )

    # 2. Pre-enroll distinct calibrated voice profiles so voice replies work out of the box
    db.save_voice_profile(
        user_id=cj["id"],
        sample_wav_path=None,
        enrollment_phrase="Hi, I'm CJ! 很高兴在这里记录我的日常生活，随时和家人朋友分享近况。",
        pitch_hz=212.0,
        speaking_rate=1.02,
        gender_hint="female",
        matched_neural_voice="zh-CN-XiaoxiaoMultilingualNeural",
        pitch_adjust="+3Hz",
        rate_adjust="+2%",
    )
    db.save_voice_profile(
        user_id=dad["id"],
        sample_wav_path=None,
        enrollment_phrase="大家好，我是老爸。平时在北京逛公园打太极，孩子们随时都能找我聊聊。",
        pitch_hz=106.0,
        speaking_rate=0.93,
        gender_hint="male",
        matched_neural_voice="zh-CN-YunjianNeural",
        pitch_adjust="-5Hz",
        rate_adjust="-6%",
    )
    db.save_voice_profile(
        user_id=son["id"],
        sample_wav_path=None,
        enrollment_phrase="Hey everyone, I'm Leo! Busy with college classes right now, talk soon!",
        pitch_hz=142.0,
        speaking_rate=1.05,
        gender_hint="male",
        matched_neural_voice="zh-CN-YunxiNeural",
        pitch_adjust="+5Hz",
        rate_adjust="+4%",
    )
    db.save_voice_profile(
        user_id=jin["id"],
        sample_wav_path=None,
        enrollment_phrase="Hi, this is Jin in Seattle! Feel free to catch up with my virtual twin anytime.",
        pitch_hz=184.0,
        speaking_rate=1.0,
        gender_hint="female",
        matched_neural_voice="en-US-EmmaMultilingualNeural",
        pitch_adjust="-2Hz",
        rate_adjust="+0%",
    )

    # 2b. Seed Daily Check-In Reminder Schedules in each user's local timezone
    db.upsert_reminder_settings(cj["id"], True, "19:30", "auto", True, "America/Los_Angeles")
    db.upsert_reminder_settings(dad["id"], True, "20:00", "local_news", True, "Asia/Shanghai")
    db.upsert_reminder_settings(son["id"], True, "21:30", "auto", True, "America/New_York")
    db.upsert_reminder_settings(jin["id"], True, "18:30", "local_news", True, "America/Los_Angeles")

    # 3. Configure CJ's custom "Tell / Don't Tell" Group Policy notes
    db.update_group_policy(
        owner_user_id=cj["id"],
        tier="family",
        tell_notes="Family meals, my son's school & exams, Christmas homecoming plans, health & pleasant daily news",
        dont_tell_notes="Work overtime, late-night work stress, or office stress (对家人报喜不报忧，不要提加班和熬夜压力)",
        tone_style="Affectionate, reassuring, warm family tone (English or Mandarin)",
    )
    db.update_group_policy(
        owner_user_id=cj["id"],
        tier="close_friend",
        tell_notes="Daily work stories, lunches with retired ex-colleagues, cafes, weather, fun outings",
        dont_tell_notes="Family-only kid exam schedules unless explicitly shared",
        tone_style="Warm, candid, lively friend catch-up tone",
    )
    db.update_group_policy(
        owner_user_id=cj["id"],
        tier="colleague",
        tell_notes="Work progress, industry news, farewell lunches with retired colleagues, city weather",
        dont_tell_notes="My son, family exams, private holiday travel, personal stress",
        tone_style="Polite, professional, upbeat colleague tone",
    )

    # 4. Establish Connections & ASYMMETRIC Relationships
    # 4a. CJ <-> Dad (both view each other as 'family')
    c_dad = db.request_connection(
        cj["id"], dad["id"], "family", "My dad in Beijing (+16h ahead) — speak warmly and reassure him"
    )
    db.approve_connection(c_dad["id"], dad["id"], "family", "女儿在旧金山，关心她吃饭和休息")

    # 4b. CJ <-> Son (both view each other as 'family')
    c_son = db.request_connection(cj["id"], son["id"], "family", "My son Leo away at college")
    db.approve_connection(c_son["id"], son["id"], "family", "Mom in SF")

    # 4c. Dad <-> Son (both view each other as 'family')
    c_grand = db.request_connection(dad["id"], son["id"], "family", "大孙子在读大学")
    db.approve_connection(c_grand["id"], son["id"], "family", "Grandpa in Beijing")

    # 4d. ASYMMETRIC EDGE: CJ marks Jin as 'close_friend', while Jin approves CJ as 'colleague'!
    c_jin = db.request_connection(
        cj["id"],
        jin["id"],
        "close_friend",
        "Close friend I used to work closely with — love catching up!",
    )
    db.approve_connection(
        c_jin["id"],
        jin["id"],
        "colleague",
        "Former cross-team colleague — keep chat friendly, professional, and work/coffee focused",
    )

    # 5. Seed Memories demonstrating strict relationship-based responses
    # CJ's Family-Only Memo (Dad & Son hear this; Jin does NOT!)
    cj_fam_summary = (
        "I went to the best Chinese restaurant in town with my son — he is in final exam week currently and will come home during Christmas break"
        " || 这周刚和儿子去了城里最好吃的一家中餐厅，他现在正在期末考试周，考完圣诞节假期就会回家团聚"
    )
    db.add_memory(
        owner_user_id=cj["id"],
        fact_summary=cj_fam_summary,
        verbatim_quote="Went to the best Chinese restaurant with my son; he's in final exam week and coming home for Xmas break.",
        topic="family",
        allowed_tiers=["family"],
        keywords=ai_engine.extract_keywords(cj_fam_summary),
        source="checkin",
    )

    # CJ's Work / Ex-Colleague Lunch Memo (Jin hears this when asking CJ 'How are you recently?')
    cj_work_summary = (
        "Daily work has been busy in a good way this week, and I had a wonderful farewell lunch with an ex-colleague who just retired"
        " || 这周日常工作挺充实顺利的，中午还和一位刚光荣退休的前同事一起吃了顿很开心的午饭"
    )
    db.add_memory(
        owner_user_id=cj["id"],
        fact_summary=cj_work_summary,
        verbatim_quote="Daily work is going well and I had lunch with an ex-colleague who just retired.",
        topic="work",
        allowed_tiers=["family", "close_friend", "friend", "colleague"],
        keywords=ai_engine.extract_keywords(cj_work_summary),
        source="checkin",
    )

    # CJ's Weather & Cafe Memo
    cj_weather_summary = (
        "San Francisco weather has been crisp and sunny all week, so I took a nice afternoon walk along the bay with an oat latte"
        " || 旧金山这周天气晴朗清爽，下午忙完去海边散了会儿步，喝了杯热燕麦拿铁"
    )
    db.add_memory(
        owner_user_id=cj["id"],
        fact_summary=cj_weather_summary,
        verbatim_quote="Sunny crisp SF weather and a bay walk with coffee.",
        topic="weather_location",
        allowed_tiers=["family", "close_friend", "friend", "colleague"],
        keywords=ai_engine.extract_keywords(cj_weather_summary),
        source="checkin",
    )

    # Jin's Memories — proving Jin treats CJ strictly as 'colleague' even though CJ marked Jin 'close_friend'!
    jin_work_summary = (
        "I just wrapped up our Q1 product planning sprint in rainy Seattle and discovered a great pour-over coffee bar near our office"
        " || 西雅图这周一直在下小雨，我刚忙完团队 Q1 的产品规划，还在公司附近发现了一家很棒的手冲咖啡馆"
    )
    db.add_memory(
        owner_user_id=jin["id"],
        fact_summary=jin_work_summary,
        verbatim_quote="Finished Q1 planning sprint in rainy Seattle and found a great pour-over coffee bar.",
        topic="work",
        allowed_tiers=["family", "close_friend", "friend", "colleague"],
        keywords=ai_engine.extract_keywords(jin_work_summary),
        source="checkin",
    )

    jin_private_family_summary = (
        "My sister just got engaged and I'm secretly organizing a surprise family celebration in Maui next month"
        " || 我妹妹刚订婚，我正在悄悄帮家里筹备下个月去夏威夷毛伊岛的惊喜家庭聚会"
    )
    db.add_memory(
        owner_user_id=jin["id"],
        fact_summary=jin_private_family_summary,
        verbatim_quote="Sister got engaged; planning surprise Maui family trip (family & close friends only).",
        topic="family",
        allowed_tiers=["family", "close_friend"],  # CJ cannot see this because Jin classified CJ as 'colleague'!
        keywords=ai_engine.extract_keywords(jin_private_family_summary),
        source="checkin",
    )

    # Dad's Memories — for cross-timezone anytime family chat!
    dad_holiday_summary = (
        "Winter started getting chilly in Beijing, but the heating indoors is cozy! Your mom and I are doing great and already planning our Christmas & New Year family feast menu with braised ribs"
        " || 最近北京降温了不过屋里暖气特别足！我和你妈身体都挺硬朗，已经在琢磨圣诞和元旦你们回家时的团圆菜谱啦，准备做你们最爱吃的红烧排骨和手工饺子"
    )
    db.add_memory(
        owner_user_id=dad["id"],
        fact_summary=dad_holiday_summary,
        verbatim_quote="北京暖气很足身体挺好，正在准备圣诞元旦团圆饭红烧排骨和饺子。",
        topic="holiday_plan",
        allowed_tiers=["family"],
        keywords=ai_engine.extract_keywords(dad_holiday_summary),
        source="checkin",
    )

    dad_daily_summary = (
        "Every morning I practice Tai Chi in Chaoyang Park and played two fun games of Chinese chess with Uncle Wang yesterday"
        " || 我每天早上都去朝阳公园散步打太极，昨天下午还和隔壁老王下了两盘象棋，赢了一盘心情特别好"
    )
    db.add_memory(
        owner_user_id=dad["id"],
        fact_summary=dad_daily_summary,
        verbatim_quote="早上朝阳公园打太极，昨天和老王下象棋。",
        topic="fun_hobby",
        allowed_tiers=["family", "close_friend", "friend"],
        keywords=ai_engine.extract_keywords(dad_daily_summary),
        source="checkin",
    )

    # Son's Memories
    son_exam_summary = (
        "Finishing my last algorithms final exam on Thursday! Still thinking about that awesome Chinese dinner with Mom and super excited to fly home for Christmas break"
        " || 周四就考完最后一门算法期末考试啦！上次跟妈妈去吃的中餐厅太香了，已经在倒计时等圣诞假期回家"
    )
    db.add_memory(
        owner_user_id=son["id"],
        fact_summary=son_exam_summary,
        verbatim_quote="Algorithms final Thursday, loved dinner with Mom, excited for Xmas break at home.",
        topic="family",
        allowed_tiers=["family"],
        keywords=ai_engine.extract_keywords(son_exam_summary),
        source="checkin",
    )
