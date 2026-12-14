/* KinVoice Frontend Controller — Vanilla JS */
(() => {
  const TIER_LABELS = {
    family: "Family · 家人",
    close_friend: "Close Friend · 密友",
    friend: "Friend · 朋友",
    colleague: "Colleague · 同事",
    private: "Only Me · 私密",
  };

  const TOKEN_STORAGE_KEY = "kinvoice_session_token";

  function readStoredToken() {
    try {
      return window.localStorage.getItem(TOKEN_STORAGE_KEY) || "";
    } catch (_) {
      return "";
    }
  }

  const state = {
    sessionToken: readStoredToken(),
    currentUser: null,
    voiceCatalog: [],
    biographerLenses: [
      { id: "auto", label: "Auto Biographer · 智能传记混搭" },
      { id: "local_news", label: "Nearby News · 身边今日头条" },
      { id: "memory_followup", label: "Story Follow-Up · 顺着记忆追问" },
      { id: "sensory_daily", label: "Today's Scene · 生活切片" },
      { id: "life_story", label: "Life Chapters · 人生篇章" },
    ],
    selectedLens: "auto",
    areaNewsTopics: [],
    graph: { approved: [], incoming_pending: [], outgoing_pending: [], discoverable: [] },
    directoryResults: [],
    directoryQuery: "",
    selectedPeerId: null,
    activePendingQuestionId: null,
    activeRecorder: null,
    activeRecordingTarget: null,
  };

  function setSessionToken(token) {
    state.sessionToken = token || "";
    try {
      if (state.sessionToken) {
        window.localStorage.setItem(TOKEN_STORAGE_KEY, state.sessionToken);
      } else {
        window.localStorage.removeItem(TOKEN_STORAGE_KEY);
      }
    } catch (_) {}
  }

  function showAuthGate() {
    if (state.reminderEventSource) {
      try {
        state.reminderEventSource.close();
      } catch (_) {}
      state.reminderEventSource = null;
    }
    document.getElementById("header-user-controls").classList.add("hidden");
    document.getElementById("main-nav-strip").classList.add("hidden");
    document.getElementById("main-workspace").classList.add("hidden");
    document.getElementById("auth-gate-screen").classList.remove("hidden");
  }

  function showWorkspace() {
    document.getElementById("auth-gate-screen").classList.add("hidden");
    document.getElementById("header-user-controls").classList.remove("hidden");
    document.getElementById("main-nav-strip").classList.remove("hidden");
    document.getElementById("main-workspace").classList.remove("hidden");
  }

  const audioEl = document.getElementById("shared-audio-player");

  function showToast(msg) {
    const el = document.getElementById("toast-banner");
    el.textContent = msg;
    el.classList.add("visible");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.remove("visible"), 3600);
  }

  async function apiFetch(url, options = {}) {
    const headers = new Headers(options.headers || {});
    if (state.sessionToken && !headers.has("Authorization")) {
      headers.set("Authorization", `Bearer ${state.sessionToken}`);
    }
    const res = await fetch(url, { ...options, headers });
    if (res.status === 401 && !url.startsWith("/api/auth/")) {
      setSessionToken("");
      state.currentUser = null;
      showAuthGate();
    }
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const body = await res.json();
        detail = body.detail || detail;
      } catch (_) {}
      throw new Error(detail);
    }
    return res.json();
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatBilingualSummary(raw) {
    return String(raw || "").replace(/\s*\|\|\s*/g, " · ");
  }

  function initials(name) {
    const clean = String(name || "?").trim();
    const paren = clean.match(/\(([^)]+)\)/);
    if (paren && paren[1]) {
      const inner = paren[1].trim();
      return /[\u4e00-\u9fff]/.test(inner) ? inner.slice(-1) : inner.slice(0, 2).toUpperCase();
    }
    return clean.slice(0, 2).toUpperCase();
  }

  function playAudioUrl(audioUrl, fallbackText = "", speakerProfile = null) {
    if (audioUrl) {
      audioEl.src = audioUrl;
      audioEl.play().catch(() => {
        if (fallbackText) speakFallbackBrowser(fallbackText, speakerProfile);
      });
    } else if (fallbackText) {
      speakFallbackBrowser(fallbackText, speakerProfile);
    }
  }

  function speakFallbackBrowser(text, speakerProfile = null) {
    if (!("speechSynthesis" in window)) return;
    window.speechSynthesis.cancel();
    const utter = new SpeechSynthesisUtterance(text);
    const isZh = /[\u4e00-\u9fff]/.test(text);
    utter.lang = isZh ? "zh-CN" : "en-US";
    if (speakerProfile) {
      const hz = Number(speakerProfile.pitch_hz || 175);
      utter.pitch = Math.max(0.65, Math.min(1.4, hz / 165.0));
      utter.rate = Math.max(0.82, Math.min(1.2, Number(speakerProfile.speaking_rate || 1.0)));
      const wantsMale = speakerProfile.gender_hint === "male" || hz < 155;
      if (wantsMale) {
        const voices = window.speechSynthesis.getVoices() || [];
        const langPrefix = isZh ? "zh" : "en";
        const maleVoice = voices.find(
          (v) =>
            v.lang &&
            v.lang.toLowerCase().startsWith(langPrefix) &&
            /(male|daniel|alex|aaron|fred|reed|yunjian|yunxi|kangkang|sinji|rocko|eddy)/i.test(v.name)
        );
        if (maleVoice) utter.voice = maleVoice;
      }
    }
    window.speechSynthesis.speak(utter);
  }

  /* ---------- Bootstrap, Service Worker & One-Tap Magic Deep-Link ---------- */

  function activateTab(tabId) {
    const tab = document.getElementById(tabId);
    if (!tab) return;
    document.querySelectorAll(".nav-tab").forEach((t) => t.classList.remove("active"));
    document.querySelectorAll(".view-panel").forEach((v) => v.classList.remove("active"));
    tab.classList.add("active");
    document.getElementById(tab.dataset.view).classList.add("active");
  }

  async function registerPwaServiceWorker() {
    if (!("serviceWorker" in navigator)) return null;
    try {
      const reg = await navigator.serviceWorker.register("/sw.js", { scope: "/" });
      navigator.serviceWorker.addEventListener("message", (ev) => {
        if (ev.data && ev.data.type === "KINVOICE_DEEP_LINK" && ev.data.url) {
          const qIndex = ev.data.url.indexOf("?");
          if (qIndex !== -1) {
            resolveDeepLinkQuery(ev.data.url.slice(qIndex));
          } else {
            activateTab("tab-checkin");
          }
        }
      });
      state.swRegistration = reg;
      return reg;
    } catch (_) {
      return null;
    }
  }

  async function resolveDeepLinkQuery(queryString) {
    const params = new URLSearchParams(queryString || "");
    const magicToken = params.get("magic");
    const targetView = params.get("view");

    if (magicToken) {
      try {
        const resolved = await apiFetch(`/api/reminders/resolve-magic?token=${encodeURIComponent(magicToken)}`);
        if (resolved.token) {
          setSessionToken(resolved.token);
        }
        state.highlightedTurnId = resolved.checkin_turn_id || null;
        await enterAuthenticatedSession(resolved.user);
        activateTab("tab-checkin");
        if (window.history && window.history.replaceState) {
          window.history.replaceState({}, document.title, "/");
        }
        const inputEl = document.getElementById("checkin-input");
        if (inputEl) inputEl.focus();
        showToast(`Opened ${resolved.user.display_name}'s Check-In directly via reminder link!`);
        return true;
      } catch (err) {
        showToast(`Reminder link error: ${err.message}`);
      }
    } else if (targetView === "checkin") {
      activateTab("tab-checkin");
    }
    return false;
  }

  async function boot() {
    bindStaticEvents();
    registerPwaServiceWorker();

    const status = await apiFetch("/api/status");
    const shortMode =
      status.ai_engine.mode === "gemini_api" ? "Gemini Bilingual · SQL ACL" : "Zero-Key EN/中文 · SQL ACL";
    document.getElementById("ai-engine-status").textContent = shortMode;
    state.voiceCatalog = status.voice_catalog || [];
    if (status.biographer_lenses && status.biographer_lenses.length) {
      state.biographerLenses = status.biographer_lenses;
    }

    populateVoiceSelect();
    renderBiographerLensBar();

    // 1. Check if opened from a One-Tap Reminder Notification (?magic=...)
    const handledMagic = await resolveDeepLinkQuery(window.location.search);
    if (!handledMagic) {
      if (status.current_user) {
        await enterAuthenticatedSession(status.current_user);
      } else {
        showAuthGate();
      }
    }
  }

  function populateVoiceSelect() {
    const sel = document.getElementById("voice-select-override");
    sel.innerHTML = state.voiceCatalog
      .map((v) => `<option value="${escapeHtml(v.id)}">${escapeHtml(v.label)}</option>`)
      .join("");
  }

  function renderHeaderUser() {
    const pill = document.getElementById("auth-user-pill");
    const langSel = document.getElementById("user-lang-select");
    const u = state.currentUser;
    if (!pill || !u) return;
    pill.innerHTML = `
      <span class="auth-user-dot" style="background:${escapeHtml(u.avatar_color)}"></span>
      <span>${escapeHtml(u.display_name)}</span>
      <span style="color:var(--ink-tertiary); font-weight:500;">@${escapeHtml(u.handle)}</span>
    `;
    if (langSel) {
      langSel.value = u.preferred_lang || "bilingual";
    }
  }

  function connectLiveReminderStream(userId) {
    if (state.reminderEventSource) {
      try {
        state.reminderEventSource.close();
      } catch (_) {}
      state.reminderEventSource = null;
    }
    if (!("EventSource" in window) || !userId) return;
    try {
      const tokenQ = state.sessionToken ? `?token=${encodeURIComponent(state.sessionToken)}` : "";
      const es = new EventSource(`/api/users/${encodeURIComponent(userId)}/reminders/stream${tokenQ}`);
      es.onmessage = async (ev) => {
        if (!ev.data) return;
        try {
          const delivery = JSON.parse(ev.data);
          showInteractivePushBanner(delivery);
          await Promise.all([loadCheckinState(), loadReminderSettings({ skipAutoBanner: true })]);
        } catch (_) {}
      };
      state.reminderEventSource = es;
    } catch (_) {}
  }

  async function enterAuthenticatedSession(user) {
    state.currentUser = user;
    state.selectedPeerId = null;
    showWorkspace();
    renderHeaderUser();
    connectLiveReminderStream(state.currentUser.id);

    await Promise.all([
      loadSocialGraph(),
      loadDirectory(state.directoryQuery || ""),
      loadCheckinState(),
      loadReminderSettings(),
      loadMemoriesAndPolicies(),
    ]);
    renderVoiceStudio();
  }

  /* ---------- View 1: Social Circle & Virtual Twin Chat ---------- */

  async function loadSocialGraph() {
    if (!state.currentUser) return;
    state.graph = await apiFetch(`/api/users/${state.currentUser.id}/graph`);

    // Badge for incoming invites
    const invBadge = document.getElementById("pending-invite-badge");
    const invCount = state.graph.incoming_pending.length;
    invBadge.textContent = String(invCount);
    invBadge.style.display = invCount > 0 ? "inline-flex" : "none";

    const approved = state.graph.approved;
    if (!approved.some((item) => item.peer.id === state.selectedPeerId)) {
      state.selectedPeerId = approved.length > 0 ? approved[0].peer.id : null;
    }

    renderConnectedPeersSidebar();
    renderRelationshipsManager();
    if (state.selectedPeerId) {
      await loadTwinChatThread(state.selectedPeerId);
    } else {
      renderEmptyTwinChat();
    }
  }

  function renderConnectedPeersSidebar() {
    const listEl = document.getElementById("connected-peers-list");
    if (state.graph.approved.length === 0) {
      listEl.innerHTML = `<p class="panel-desc">No approved connections yet. Open <strong>Voice &amp; Circle</strong> to connect!</p>`;
      return;
    }

    listEl.innerHTML = state.graph.approved
      .map((item) => {
        const p = item.peer;
        const selected = p.id === state.selectedPeerId;
        const myTier = item.my_tier_for_peer || "friend";
        return `
          <button
            type="button"
            id="peer-select-${escapeHtml(p.handle)}"
            class="peer-item ${selected ? "selected" : ""}"
            data-peerid="${escapeHtml(p.id)}"
          >
            <span class="avatar-circle" style="background:${escapeHtml(p.avatar_color)}">${escapeHtml(initials(p.display_name))}</span>
            <div class="peer-item-body">
              <div class="peer-item-name">
                <span>${escapeHtml(p.display_name)}</span>
              </div>
              <div class="peer-item-meta">${escapeHtml(p.role_subtitle || p.timezone)}</div>
              <div class="asymmetry-line">
                <span class="tier-tag tier-${escapeHtml(myTier)}" title="How you classify them">You view them: ${escapeHtml(myTier.replace("_", " "))}</span>
              </div>
            </div>
          </button>
        `;
      })
      .join("");

    listEl.querySelectorAll(".peer-item").forEach((btn) => {
      btn.addEventListener("click", async () => {
        state.selectedPeerId = btn.dataset.peerid;
        renderConnectedPeersSidebar();
        await loadTwinChatThread(state.selectedPeerId);
      });
    });
  }

  function renderEmptyTwinChat() {
    document.getElementById("chat-peer-title").textContent = "No active connection selected";
    document.getElementById("chat-peer-subtitle").textContent = "Connect with family, friends, or colleagues first.";
    document.getElementById("chat-acl-badge").textContent = "No Peer";
    document.getElementById("twin-chat-stream").innerHTML = "";
    document.getElementById("twin-quick-prompts").innerHTML = "";
  }

  async function loadTwinChatThread(targetOwnerId) {
    if (!state.currentUser || !targetOwnerId) return;
    const data = await apiFetch(`/api/users/${state.currentUser.id}/twin-chat/${targetOwnerId}`);
    const owner = data.owner;
    const tier = data.owner_view_of_querier.tier;

    const av = document.getElementById("chat-peer-avatar");
    av.style.background = owner.avatar_color;
    av.textContent = initials(owner.display_name);

    document.getElementById("chat-peer-title").textContent = `${owner.display_name}'s Virtual Twin (声音分身)`;
    document.getElementById("chat-peer-subtitle").textContent =
      `${owner.role_subtitle} · Voice: ${owner.matched_neural_voice.replace("Neural", "")}`;

    document.getElementById("chat-acl-badge").innerHTML =
      `${escapeHtml(owner.display_name)} classifies you as <span class="tier-tag tier-${escapeHtml(tier)}">${escapeHtml(TIER_LABELS[tier] || tier)}</span> · ` +
      `<strong>${data.permitted_memory_count}/${data.total_owner_memory_count}</strong> memos accessible`;

    // Show newly answered loopback updates if any!
    const banner = document.getElementById("loopback-answered-banner");
    if (data.answered_loopbacks && data.answered_loopbacks.length > 0) {
      const latest = data.answered_loopbacks[0];
      banner.style.display = "block";
      banner.innerHTML =
        `<strong>Update from real ${escapeHtml(owner.display_name)}'s Daily Check-In:</strong> ` +
        `Answered your earlier question <em>"${escapeHtml(latest.question_text)}"</em> → ` +
        `“${escapeHtml(latest.answer_text || latest.fact_summary || "")}”`;
    } else {
      banner.style.display = "none";
    }

    renderTwinMessages(data.messages, owner);
    renderQuickPrompts(owner, tier);
  }

  function renderTwinMessages(messages, owner) {
    const stream = document.getElementById("twin-chat-stream");
    if (!messages || messages.length === 0) {
      stream.innerHTML = `
        <div style="margin: auto; text-align: center; max-width: 440px; color: var(--ink-secondary);">
          <p style="font-weight: 600; color: var(--ink-primary); margin-bottom: 0.35rem;">
            Start an asynchronous chat with ${escapeHtml(owner.display_name)}'s Virtual Twin
          </p>
          <p style="font-size: 0.85rem; margin: 0;">
            ${escapeHtml(owner.display_name)} doesn't need to be awake or online. Their twin answers in their voice and relationship tone using only memories permitted for your relationship tier.
          </p>
        </div>
      `;
      return;
    }

    stream.innerHTML = messages
      .map((m) => {
        const isOut = m.sender_role === "querier";
        const audioBtn =
          !isOut && m.audio_url
            ? `<button type="button" class="audio-play-btn" data-audiourl="${escapeHtml(m.audio_url)}" data-text="${escapeHtml(m.content_text)}">▶ Play ${escapeHtml(owner.display_name)}'s Voice</button>`
            : !isOut
            ? `<button type="button" class="audio-play-btn" data-audiourl="" data-text="${escapeHtml(m.content_text)}">▶ Speak</button>`
            : "";
        const loopbackBadge = m.queued_question_id
          ? `<span class="loopback-tag">Queued for ${escapeHtml(owner.display_name)}'s Next Daily Check-In</span>`
          : "";
        const memCount =
          !isOut && m.used_memory_ids && m.used_memory_ids.length > 0
            ? `<span>Grounded in ${m.used_memory_ids.length} permitted memo(s)</span>`
            : "";
        return `
          <div class="msg-row ${isOut ? "outgoing" : "incoming"}">
            <div class="msg-bubble">${escapeHtml(m.content_text)}</div>
            <div class="msg-footer">
              ${audioBtn}
              ${memCount}
              ${loopbackBadge}
            </div>
          </div>
        `;
      })
      .join("");

    stream.querySelectorAll(".audio-play-btn").forEach((btn) => {
      btn.addEventListener("click", () => playAudioUrl(btn.dataset.audiourl, btn.dataset.text));
    });
    stream.scrollTop = stream.scrollHeight;
  }

  function renderQuickPrompts(owner, resolvedTier) {
    const strip = document.getElementById("twin-quick-prompts");
    const suggestions = [
      "How are you recently?",
      "最近怎么样？都在忙些什么？",
    ];
    if (owner.handle === "cj") {
      suggestions.push("圣诞节回家的机票买好了吗？");
      suggestions.push("How is your son doing with exams?");
    } else if (owner.handle === "jin") {
      suggestions.push("Any surprise family trip plans next month?");
      suggestions.push("How is work and coffee in Seattle lately?");
    } else if (owner.handle === "dad") {
      suggestions.push("老爸最近北京天气怎么样？圣诞元旦准备做什么好吃的？");
    } else {
      suggestions.push("Any holiday or weekend plans coming up?");
    }

    strip.innerHTML =
      `<span style="font-size:0.75rem; color:var(--ink-tertiary); font-weight:600; white-space:nowrap;">Try asking:</span>` +
      suggestions
        .map(
          (q) =>
            `<button type="button" class="prompt-pill" data-prompt="${escapeHtml(q)}">${escapeHtml(q)}</button>`
        )
        .join("");

    strip.querySelectorAll(".prompt-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.getElementById("twin-chat-input").value = btn.dataset.prompt;
        document.getElementById("twin-chat-form").requestSubmit();
      });
    });
  }

  async function handleSendTwinMessage(e) {
    e.preventDefault();
    if (!state.currentUser || !state.selectedPeerId) return;
    const input = document.getElementById("twin-chat-input");
    const text = input.value.trim();
    if (!text) return;

    const sendBtn = document.getElementById("twin-send-btn");
    sendBtn.disabled = true;
    input.value = "";

    try {
      const resp = await apiFetch(
        `/api/users/${state.currentUser.id}/twin-chat/${state.selectedPeerId}`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message_text: text, synthesize_audio: true }),
        }
      );
      await loadTwinChatThread(state.selectedPeerId);
      if (resp.dispatched_owner_reminder) {
        showInteractivePushBanner(resp.dispatched_owner_reminder);
      } else if (resp.queued_question) {
        showToast("Question wasn't in memory — queued into their next Daily Check-In!");
      }
      if (document.getElementById("autoplay-voice-toggle").checked && resp.twin_message) {
        playAudioUrl(resp.twin_message.audio_url, resp.twin_message.content_text);
      }
    } catch (err) {
      showToast(`Chat error: ${err.message}`);
    } finally {
      sendBtn.disabled = false;
    }
  }

  /* ---------- Daily Reminders, VAPID Web Push & Interactive Notification Banner ---------- */

  function urlBase64ToUint8Array(base64String) {
    const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
    const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
    const rawData = window.atob(base64);
    const outputArray = new Uint8Array(rawData.length);
    for (let i = 0; i < rawData.length; ++i) {
      outputArray[i] = rawData.charCodeAt(i);
    }
    return outputArray;
  }

  async function loadReminderSettings(opts = {}) {
    if (!state.currentUser) return;
    const data = await apiFetch(`/api/users/${state.currentUser.id}/reminders`);
    state.vapidPublicKey = data.vapid_public_key;
    const s = data.settings;

    document.getElementById("reminder-enabled-chk").checked = Boolean(s.enabled);
    document.getElementById("reminder-time-input").value = s.preferred_local_time || "20:00";

    const tzSel = document.getElementById("reminder-tz-select");
    if (data.timezone && !Array.from(tzSel.options).some((o) => o.value === data.timezone)) {
      const opt = document.createElement("option");
      opt.value = data.timezone;
      opt.textContent = data.timezone;
      tzSel.appendChild(opt);
    }
    tzSel.value = data.timezone || "America/Los_Angeles";

    const badge = document.getElementById("web-push-status-badge");
    if (s.push_subscription_count > 0) {
      badge.className = "tier-tag tier-close_friend";
      badge.textContent = `Push Active (${s.push_subscription_count})`;
    } else if ("Notification" in window && Notification.permission === "granted") {
      badge.className = "tier-tag tier-close_friend";
      badge.textContent = "Browser Alerts On";
    } else {
      badge.className = "tier-tag tier-colleague";
      badge.textContent = s.enabled ? `Daily ${s.preferred_local_time}` : "Daily Paused · Peer 24/7";
    }

    renderReminderDeliveries(data.deliveries || []);

    // Surface any unopened looped-back peer question notification received while this user was offline!
    if (!opts.skipAutoBanner && data.unopened_peer_nudges && data.unopened_peer_nudges.length > 0) {
      showInteractivePushBanner(data.unopened_peer_nudges[0]);
    }
  }

  function renderReminderDeliveries(deliveries) {
    const wrap = document.getElementById("reminder-deliveries-list");
    if (!wrap) return;
    if (!deliveries.length) {
      wrap.innerHTML = "";
      return;
    }
    wrap.innerHTML = deliveries
      .slice(0, 3)
      .map(
        (d) => `
        <div class="delivery-row">
          <div style="display:flex; justify-content:space-between; gap:0.4rem; font-weight:600;">
            <span>${escapeHtml(d.title)}</span>
            <span style="font-size:0.72rem; color:var(--ink-tertiary);">${d.opened_at ? "✓ Answered/Opened" : "Sent"}</span>
          </div>
          <div style="color:var(--ink-secondary); font-size:0.77rem;">${escapeHtml(d.body_preview.slice(0, 96))}…</div>
          <div style="display:flex; gap:0.4rem;">
            <button type="button" class="btn btn-secondary btn-sm open-magic-btn" data-path="${escapeHtml(d.deep_link_path)}">
              Open 1-Tap Link
            </button>
            <button type="button" class="btn btn-secondary btn-sm copy-magic-btn" data-path="${escapeHtml(d.deep_link_path)}">
              Copy Link
            </button>
          </div>
        </div>
      `
      )
      .join("");

    wrap.querySelectorAll(".open-magic-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const path = btn.dataset.path || "";
        const qIdx = path.indexOf("?");
        if (qIdx !== -1) resolveDeepLinkQuery(path.slice(qIdx));
      });
    });

    wrap.querySelectorAll(".copy-magic-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const fullUrl = new URL(btn.dataset.path, window.location.origin).href;
        try {
          await navigator.clipboard.writeText(fullUrl);
          showToast("Copied 1-tap magic check-in link to clipboard!");
        } catch (_) {
          showToast(`1-Tap Link: ${fullUrl}`);
        }
      });
    });
  }

  function showInteractivePushBanner(delivery) {
    if (!delivery) return;
    state.activePushBannerDelivery = delivery;
    document.getElementById("push-card-app-line").textContent =
      delivery.kind === "peer_question_nudge"
        ? "KINVOICE · INSTANT PEER QUESTION REMINDER"
        : "KINVOICE · DAILY BIOGRAPHER REMINDER";
    document.getElementById("push-card-title").textContent = delivery.title;
    document.getElementById("push-card-body").textContent = delivery.body_preview;
    document.getElementById("push-notification-card").classList.add("visible");

    // Also fire native OS Browser / Service Worker Notification if permission is already granted!
    if ("Notification" in window && Notification.permission === "granted") {
      if (state.swRegistration && state.swRegistration.showNotification) {
        state.swRegistration
          .showNotification(delivery.title, {
            body: delivery.body_preview,
            tag: delivery.id,
            data: { url: delivery.deep_link_path },
          })
          .catch(() => {});
      } else {
        try {
          const n = new Notification(delivery.title, { body: delivery.body_preview });
          n.onclick = () => {
            const qIdx = delivery.deep_link_path.indexOf("?");
            if (qIdx !== -1) resolveDeepLinkQuery(delivery.deep_link_path.slice(qIdx));
          };
        } catch (_) {}
      }
    }
  }

  async function enableBrowserWebPush() {
    if (!state.currentUser) return;
    if (!("Notification" in window)) {
      showToast("This browser view doesn't expose the OS Notification API — use the in-app push card & 1-tap magic links!");
      return;
    }
    try {
      const perm = await Notification.requestPermission();
      if (perm !== "granted") {
        showToast("Notification permission not granted — you can still test 1-tap reminders via the preview push card!");
        return;
      }
      const reg = state.swRegistration || (await registerPwaServiceWorker());
      if (reg && reg.pushManager && state.vapidPublicKey) {
        const sub = await reg.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: urlBase64ToUint8Array(state.vapidPublicKey),
        });
        const subJson = sub.toJSON();
        await apiFetch(`/api/users/${state.currentUser.id}/reminders/push-subscribe`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            endpoint: subJson.endpoint,
            keys: subJson.keys,
          }),
        });
        await loadReminderSettings();
        showToast("Browser Web Push subscribed! Daily reminders will arrive on this device.");
      } else {
        await loadReminderSettings();
        showToast("Browser notifications enabled!");
      }
    } catch (err) {
      await loadReminderSettings();
      showToast(`Browser notifications enabled (local mode: ${err.message})`);
    }
  }

  /* ---------- View 2: Personal Biographer Daily Check-In & Local News ---------- */

  function renderBiographerLensBar() {
    const bar = document.getElementById("biographer-lens-bar");
    if (!bar) return;
    bar.innerHTML = state.biographerLenses
      .map(
        (l) => `
        <button
          type="button"
          id="lens-btn-${escapeHtml(l.id)}"
          class="lens-chip ${state.selectedLens === l.id ? "active" : ""}"
          data-lens="${escapeHtml(l.id)}"
        >
          ${escapeHtml(l.label)}
        </button>
      `
      )
      .join("");

    bar.querySelectorAll(".lens-chip").forEach((btn) => {
      btn.addEventListener("click", async () => {
        state.selectedLens = btn.dataset.lens;
        renderBiographerLensBar();
        if (!state.currentUser) return;
        await requestNextBiographerQuestion({ lens: state.selectedLens });
      });
    });
  }

  async function requestNextBiographerQuestion(opts = {}) {
    if (!state.currentUser) return;
    const payload = {
      lens: opts.lens || state.selectedLens || "auto",
      selected_news_id: opts.selected_news_id || null,
      refresh_news: Boolean(opts.refresh_news),
    };
    await apiFetch(`/api/users/${state.currentUser.id}/checkin/next-question`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    await loadCheckinState();
  }

  async function loadCheckinState() {
    if (!state.currentUser) return;
    const data = await apiFetch(`/api/users/${state.currentUser.id}/checkin`);
    state.activePendingQuestionId = data.active_pending_question_id || null;
    state.areaNewsTopics = data.area_news_topics || [];

    const locInput = document.getElementById("checkin-location-input");
    if (locInput) {
      locInput.value = data.location_area || state.currentUser.location_area || "";
    }

    const badge = document.getElementById("pending-loopback-badge");
    const pCount = (data.pending_questions || []).length;
    badge.textContent = String(pCount);
    badge.style.display = pCount > 0 ? "inline-flex" : "none";

    renderCheckinTurns(data.turns || []);
    renderAreaNewsTopics(state.areaNewsTopics);
    renderPendingLoopbackSidebar(data.pending_questions || []);
  }

  function renderCheckinTurns(turns) {
    const stream = document.getElementById("checkin-chat-stream");
    stream.innerHTML = turns
      .map((t) => {
        const isUser = t.role === "user";
        const isHighlighted = state.highlightedTurnId && t.id === state.highlightedTurnId;
        const meta = t.meta || {};
        let metaPill = "";
        if (!isUser && meta.lens_label) {
          const extraSource = meta.news_source ? ` · ${meta.news_source}` : "";
          metaPill = `<div class="interviewer-meta-pill">${escapeHtml(meta.lens_label + extraSource)}</div>`;
        }
        const audioBtn = !isUser
          ? `<button type="button" class="audio-play-btn" data-audiourl="${escapeHtml(t.audio_url || "")}" data-text="${escapeHtml(t.content_text)}">▶ Listen</button>`
          : "";
        const loopTag =
          !isUser && t.linked_pending_question_id
            ? `<span class="loopback-tag">Looped-back Peer Question</span>`
            : "";
        const savedCount =
          isUser && t.extracted_memory_ids && t.extracted_memory_ids.length > 0
            ? `<span>Auto-saved ${t.extracted_memory_ids.length} memo(s)</span>`
            : "";
        return `
          <div id="checkin-turn-${escapeHtml(t.id)}" class="msg-row ${isUser ? "outgoing" : "incoming"}">
            ${metaPill}
            <div class="msg-bubble ${isHighlighted ? "deep-link-highlight" : ""}">${escapeHtml(t.content_text)}</div>
            <div class="msg-footer">${audioBtn}${loopTag}${savedCount}</div>
          </div>
        `;
      })
      .join("");

    stream.querySelectorAll(".audio-play-btn").forEach((btn) => {
      btn.addEventListener("click", () => playAudioUrl(btn.dataset.audiourl, btn.dataset.text));
    });

    if (state.highlightedTurnId) {
      const targetRow = document.getElementById(`checkin-turn-${state.highlightedTurnId}`);
      if (targetRow) {
        targetRow.scrollIntoView({ behavior: "smooth", block: "center" });
      }
      state.highlightedTurnId = null;
    } else {
      stream.scrollTop = stream.scrollHeight;
    }
  }

  function renderAreaNewsTopics(newsList) {
    const wrap = document.getElementById("area-news-topics-list");
    if (!wrap) return;
    if (!newsList || !newsList.length) {
      wrap.innerHTML = `<p class="panel-desc">No local headlines loaded yet — click Refresh above.</p>`;
      return;
    }
    wrap.innerHTML = newsList
      .map(
        (n) => `
        <article class="news-topic-card">
          <div class="news-topic-meta">
            <span class="news-scope-tag">${escapeHtml(n.scope)}</span>
            <span>${escapeHtml(n.source)}</span>
          </div>
          <p class="news-headline-text">${escapeHtml(n.headline)}</p>
          <div>
            <button
              type="button"
              class="btn btn-secondary btn-sm news-interview-btn"
              data-newsid="${escapeHtml(n.id)}"
            >
              Interview Me on This · 聊聊这条
            </button>
          </div>
        </article>
      `
      )
      .join("");

    wrap.querySelectorAll(".news-interview-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        state.selectedLens = "local_news";
        renderBiographerLensBar();
        await requestNextBiographerQuestion({
          lens: "local_news",
          selected_news_id: btn.dataset.newsid,
        });
        showToast("Biographer crafted a personal prompt from that local story!");
      });
    });
  }

  function renderPendingLoopbackSidebar(pendingList) {
    const wrap = document.getElementById("checkin-pending-list");
    if (!pendingList.length) {
      wrap.innerHTML = `<p class="panel-desc">No unanswered peer questions waiting right now.</p>`;
      return;
    }
    wrap.innerHTML = pendingList
      .map(
        (pq) => `
        <div class="memo-item">
          <div class="memo-top">
            <span>From <strong>${escapeHtml(pq.asker_name)}</strong></span>
            <span class="tier-tag tier-${escapeHtml(pq.asker_tier_snapshot)}">${escapeHtml(pq.asker_tier_snapshot)}</span>
          </div>
          <p class="memo-summary">“${escapeHtml(pq.question_text)}”</p>
        </div>
      `
      )
      .join("");
  }

  async function handleCheckinSubmit(e) {
    e.preventDefault();
    if (!state.currentUser) return;
    const input = document.getElementById("checkin-input");
    const text = input.value.trim();
    if (!text) return;

    const btn = document.getElementById("checkin-send-btn");
    btn.disabled = true;
    input.value = "";

    try {
      const resp = await apiFetch(`/api/users/${state.currentUser.id}/checkin/answer`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          answer_text: text,
          linked_pending_question_id: state.activePendingQuestionId,
          preferred_lens: state.selectedLens,
        }),
      });

      renderExtractedCardsPreview(resp.extracted_memories || []);
      await Promise.all([loadCheckinState(), loadMemoriesAndPolicies()]);
      showToast(`Saved ${resp.extracted_memories.length} memo(s) into your biography!`);
    } catch (err) {
      showToast(`Check-in error: ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  }

  function formatMemoEventDate(isoStr) {
    if (!isoStr) return "";
    try {
      const dt = new Date(isoStr);
      if (Number.isNaN(dt.getTime())) return isoStr.slice(0, 10);
      const tz = (state.currentUser && state.currentUser.timezone) || undefined;
      return dt.toLocaleDateString(undefined, {
        weekday: "short",
        month: "short",
        day: "numeric",
        year: "numeric",
        timeZone: tz,
      });
    } catch (_) {
      return String(isoStr).slice(0, 10);
    }
  }

  function renderExtractedCardsPreview(memories) {
    const el = document.getElementById("checkin-recent-extracted");
    if (!memories.length) return;
    el.innerHTML = memories
      .map(
        (m) => `
        <div class="memo-item">
          <div class="memo-top">
            <span class="memo-topic">${escapeHtml(m.topic)}</span>
            <span>${escapeHtml(formatMemoEventDate(m.occurred_at))} · Auto-approved</span>
          </div>
          <p class="memo-summary">${escapeHtml(formatBilingualSummary(m.fact_summary))}</p>
          <div class="tier-toggle-row">
            ${m.allowed_tiers
              .map((t) => `<span class="tier-tag tier-${escapeHtml(t)}">${escapeHtml(TIER_LABELS[t] || t)}</span>`)
              .join("")}
          </div>
        </div>
      `
      )
      .join("");
  }

  /* ---------- View 3: Memory Vault & Group "Tell / Don't Tell" Rules ---------- */

  async function loadMemoriesAndPolicies() {
    if (!state.currentUser) return;
    const data = await apiFetch(`/api/users/${state.currentUser.id}/memories`);
    renderMemoryVault(data.memories || []);
    renderGroupPolicies(data.policies || []);
  }

  function renderMemoryVault(memories) {
    const listEl = document.getElementById("memory-vault-list");
    if (!memories.length) {
      listEl.innerHTML = `<p class="panel-desc">No memories recorded yet. Do a quick Daily Check-In or add one above!</p>`;
      return;
    }
    const allTiers = ["family", "close_friend", "friend", "colleague"];
    listEl.innerHTML = memories
      .map((m) => {
        const toggles = allTiers
          .map((t) => {
            const on = m.allowed_tiers.includes(t);
            return `
              <button
                type="button"
                class="tier-toggle-btn ${on ? "enabled" : ""}"
                data-memid="${escapeHtml(m.id)}"
                data-tier="${escapeHtml(t)}"
              >
                ${on ? "✓ " : ""}${escapeHtml(t.replace("_", " "))}
              </button>
            `;
          })
          .join("");
        const privateTag = m.allowed_tiers.includes("private")
          ? `<span class="tier-tag tier-private">Only Me (Hidden from all tiers)</span>`
          : "";
        return `
          <article class="memo-item">
            <div class="memo-top">
              <span class="memo-topic">${escapeHtml(m.topic)} · ${escapeHtml(formatMemoEventDate(m.occurred_at))} · ${escapeHtml(m.source)}</span>
              <button type="button" class="btn btn-secondary btn-sm memo-del-btn" data-memid="${escapeHtml(m.id)}">Delete</button>
            </div>
            <p class="memo-summary">${escapeHtml(formatBilingualSummary(m.fact_summary))}</p>
            <div class="tier-toggle-row">
              ${toggles}
              ${privateTag}
            </div>
          </article>
        `;
      })
      .join("");

    // Bind tier toggle clicks
    listEl.querySelectorAll(".tier-toggle-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const mem = memories.find((x) => x.id === btn.dataset.memid);
        if (!mem) return;
        const tier = btn.dataset.tier;
        const current = mem.allowed_tiers.filter((t) => t !== "private");
        const next = current.includes(tier) ? current.filter((t) => t !== tier) : [...current, tier];
        await apiFetch(`/api/users/${state.currentUser.id}/memories/${mem.id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ allowed_tiers: next.length ? next : ["private"] }),
        });
        await loadMemoriesAndPolicies();
        showToast("Updated memo visibility tiers.");
      });
    });

    listEl.querySelectorAll(".memo-del-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await apiFetch(`/api/users/${state.currentUser.id}/memories/${btn.dataset.memid}`, {
          method: "DELETE",
        });
        await loadMemoriesAndPolicies();
        showToast("Deleted memo.");
      });
    });
  }

  function renderGroupPolicies(policies) {
    const wrap = document.getElementById("group-policies-list");
    wrap.innerHTML = policies
      .map(
        (p) => `
        <div class="policy-block" data-tier="${escapeHtml(p.tier)}">
          <div class="policy-block-head">
            <span class="tier-tag tier-${escapeHtml(p.tier)}">${escapeHtml(TIER_LABELS[p.tier] || p.tier)}</span>
            <button type="button" class="btn btn-secondary btn-sm save-policy-btn" data-tier="${escapeHtml(p.tier)}">
              Save &amp; Re-Classify
            </button>
          </div>
          <div class="field-group">
            <label class="field-label">What TO Tell / Share (告知内容)</label>
            <input type="text" class="text-input pol-tell" value="${escapeHtml(p.tell_notes)}" placeholder="e.g. Meals, holiday plans, daily fun…" />
          </div>
          <div class="field-group">
            <label class="field-label">What NOT to Tell (禁忌/不告知内容 — strictly stripped)</label>
            <input type="text" class="text-input pol-dont" value="${escapeHtml(p.dont_tell_notes)}" placeholder="e.g. Work overtime, late-night stress, kids' exams…" />
          </div>
          <div class="field-group" style="margin-bottom:0;">
            <label class="field-label">Conversation Tone Style (语气风格)</label>
            <input type="text" class="text-input pol-tone" value="${escapeHtml(p.tone_style)}" />
          </div>
        </div>
      `
      )
      .join("");

    wrap.querySelectorAll(".save-policy-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const tier = btn.dataset.tier;
        const block = wrap.querySelector(`.policy-block[data-tier="${tier}"]`);
        const tell_notes = block.querySelector(".pol-tell").value;
        const dont_tell_notes = block.querySelector(".pol-dont").value;
        const tone_style = block.querySelector(".pol-tone").value;

        const resp = await apiFetch(`/api/users/${state.currentUser.id}/policies/${tier}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            tell_notes,
            dont_tell_notes,
            tone_style,
            reapply_to_existing: true,
          }),
        });
        renderMemoryVault(resp.memories || []);
        showToast(`Saved ${tier} rules & re-evaluated your memories!`);
      });
    });
  }

  /* ---------- View 4: Voice Studio & Asymmetric Social Circle ---------- */

  function renderVoiceStudio() {
    const u = state.currentUser;
    if (!u) return;
    const badge = document.getElementById("voice-enrolled-badge");
    badge.textContent = u.is_enrolled ? (u.has_sample_wav ? "Mic WAV Enrolled" : "Calibrated Voice Ready") : "Not Enrolled";
    document.getElementById("metric-pitch").textContent = `${Math.round(u.pitch_hz || 185)} Hz (${u.pitch_adjust || "+0Hz"})`;
    document.getElementById("metric-rate").textContent = `${Number(u.speaking_rate || 1.0).toFixed(2)}x (${u.rate_adjust || "+0%"})`;
    document.getElementById("metric-voice-id").textContent = (u.matched_neural_voice || "").replace("Neural", "");

    const sel = document.getElementById("voice-select-override");
    if (u.matched_neural_voice) {
      sel.value = u.matched_neural_voice;
    }
  }

  function renderRelationshipsManager() {
    // 1. Incoming pending requests
    const incSec = document.getElementById("incoming-requests-section");
    const incList = document.getElementById("incoming-requests-list");
    if (state.graph.incoming_pending.length > 0) {
      incSec.style.display = "block";
      incList.innerHTML = state.graph.incoming_pending
        .map(
          (item) => `
          <div class="connection-row">
            <div>
              <strong>${escapeHtml(item.peer.display_name)}</strong> invited you to connect
              <div style="font-size:0.77rem; color:var(--ink-secondary);">Choose how YOU classify ${escapeHtml(item.peer.display_name)}:</div>
            </div>
            <div style="display:flex; gap:0.45rem; align-items:center;">
              <select class="select-input approve-tier-sel" style="width:auto;">
                <option value="family">Family · 家人</option>
                <option value="close_friend">Close Friend · 密友</option>
                <option value="friend" selected>Friend · 朋友</option>
                <option value="colleague">Colleague · 同事</option>
              </select>
              <button type="button" class="btn btn-primary btn-sm approve-conn-btn" data-connid="${escapeHtml(item.connection_id)}">
                Approve
              </button>
            </div>
          </div>
        `
        )
        .join("");

      incList.querySelectorAll(".approve-conn-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const row = btn.closest(".connection-row");
          const my_tier_for_peer = row.querySelector(".approve-tier-sel").value;
          await apiFetch(`/api/users/${state.currentUser.id}/connections/${btn.dataset.connid}/approve`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ my_tier_for_peer }),
          });
          await loadSocialGraph();
          showToast("Connection approved with your relationship tier!");
        });
      });
    } else {
      incSec.style.display = "none";
    }

    // 2. Existing connections (edit asymmetric tier & custom note)
    const relList = document.getElementById("relationships-manage-list");
    if (!state.graph.approved.length) {
      relList.innerHTML = `<p class="panel-desc">No active connections yet.</p>`;
    } else {
      relList.innerHTML = state.graph.approved
        .map((item) => {
          const p = item.peer;
          const opts = ["family", "close_friend", "friend", "colleague"]
            .map(
              (t) =>
                `<option value="${t}" ${item.my_tier_for_peer === t ? "selected" : ""}>${escapeHtml(TIER_LABELS[t])}</option>`
            )
            .join("");
          return `
            <div class="connection-row" data-peerid="${escapeHtml(p.id)}">
              <div style="flex:1; min-width:190px;">
                <div style="font-weight:700;">${escapeHtml(p.display_name)}</div>
                <div style="font-size:0.75rem; color:var(--ink-secondary); margin-bottom:0.35rem;">
                  @${escapeHtml(p.handle)} · ${escapeHtml(p.role_subtitle || p.timezone || "")}
                </div>
                <input
                  type="text"
                  class="text-input edge-note-input"
                  value="${escapeHtml(item.my_note_for_peer)}"
                  placeholder="Personal note for how your twin talks to them…"
                  style="font-size:0.82rem; padding:0.4rem 0.6rem;"
                />
              </div>
              <div style="display:flex; gap:0.45rem; align-items:center;">
                <select class="select-input edge-tier-sel" style="width:auto;">${opts}</select>
                <button type="button" class="btn btn-secondary btn-sm update-edge-btn" data-peerid="${escapeHtml(p.id)}">
                  Save
                </button>
              </div>
            </div>
          `;
        })
        .join("");

      relList.querySelectorAll(".update-edge-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const row = btn.closest(".connection-row");
          const my_tier_for_peer = row.querySelector(".edge-tier-sel").value;
          const custom_note = row.querySelector(".edge-note-input").value;
          await apiFetch(`/api/users/${state.currentUser.id}/relationships/${btn.dataset.peerid}`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ my_tier_for_peer, custom_note }),
          });
          await loadSocialGraph();
          showToast("Updated your relationship classification!");
        });
      });
    }

    // 3. Directory search + outgoing pending
    renderDirectoryResults();
  }

  async function loadDirectory(query = "") {
    if (!state.currentUser) return;
    state.directoryQuery = query;
    const resp = await apiFetch(`/api/directory?q=${encodeURIComponent(query)}`);
    state.directoryResults = resp.users || [];
    renderDirectoryResults();
  }

  function renderDirectoryResults() {
    const discList = document.getElementById("discover-users-list");
    if (!discList) return;
    const pendingOutHtml = (state.graph.outgoing_pending || [])
      .map(
        (item) => `
        <div class="connection-row">
          <span><strong>${escapeHtml(item.peer.display_name)}</strong> · Waiting for their approval</span>
          <span class="tier-tag tier-${escapeHtml(item.my_tier_for_peer)}">You chose: ${escapeHtml(item.my_tier_for_peer)}</span>
        </div>
      `
      )
      .join("");

    const connectable = (state.directoryResults || []).filter(
      (u) => u.connection_status === "NONE" || u.connection_status === "PENDING_IN"
    );

    const discHtml = connectable
      .map((u) => {
        if (u.connection_status === "PENDING_IN") {
          return `
            <div class="connection-row">
              <div>
                <strong>${escapeHtml(u.display_name)}</strong> <span style="font-size:0.76rem; color:var(--ink-tertiary);">@${escapeHtml(u.handle)}</span>
                <div style="font-size:0.76rem; color:var(--ink-secondary);">${escapeHtml(u.location_area || u.role_subtitle || "")}</div>
              </div>
              <span class="tier-tag tier-family">Invited you (approve above)</span>
            </div>
          `;
        }
        return `
          <div class="connection-row">
            <div>
              <strong>${escapeHtml(u.display_name)}</strong> <span style="font-size:0.76rem; color:var(--ink-tertiary);">@${escapeHtml(u.handle)}</span>
              <div style="font-size:0.76rem; color:var(--ink-secondary);">${escapeHtml(u.location_area || u.role_subtitle || "")}</div>
            </div>
            <div style="display:flex; gap:0.45rem; align-items:center;">
              <select class="select-input req-tier-sel" style="width:auto;">
                <option value="family">Family · 家人</option>
                <option value="close_friend">Close Friend · 密友</option>
                <option value="friend" selected>Friend · 朋友</option>
                <option value="colleague">Colleague · 同事</option>
              </select>
              <button type="button" class="btn btn-primary btn-sm send-req-btn" data-peerid="${escapeHtml(u.id)}">
                Connect
              </button>
            </div>
          </div>
        `;
      })
      .join("");

    discList.innerHTML =
      pendingOutHtml + discHtml || `<p class="panel-desc">No matching unconnected people found.</p>`;

    discList.querySelectorAll(".send-req-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const row = btn.closest(".connection-row");
        const my_tier_for_peer = row.querySelector(".req-tier-sel").value;
        await apiFetch(`/api/users/${state.currentUser.id}/connections/request`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ addressee_id: btn.dataset.peerid, my_tier_for_peer }),
        });
        await Promise.all([loadSocialGraph(), loadDirectory(state.directoryQuery || "")]);
        showToast("Connection invite sent!");
      });
    });
  }

  /* ---------- Browser Microphone Recording (Enrollment + STT) ---------- */

  async function toggleMicRecording(buttonEl, onAudioBlobReady) {
    if (state.activeRecorder && state.activeRecorder.state === "recording") {
      state.activeRecorder.stop();
      return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showToast("Browser microphone API not available in this view — use text input or voice timbre selector.");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const chunks = [];
      const recorder = new MediaRecorder(stream);
      state.activeRecorder = recorder;
      const origLabel = buttonEl.textContent;
      buttonEl.classList.add("recording");
      buttonEl.textContent = "■ Stop";

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) chunks.push(ev.data);
      };
      recorder.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        buttonEl.classList.remove("recording");
        buttonEl.textContent = origLabel;
        state.activeRecorder = null;
        const blob = new Blob(chunks, { type: recorder.mimeType || "audio/webm" });
        if (blob.size > 200) {
          await onAudioBlobReady(blob);
        }
      };
      recorder.start();
    } catch (err) {
      showToast(`Microphone permission error: ${err.message}`);
    }
  }

  async function transcribeBlobToInput(blob, inputEl) {
    showToast("Transcribing bilingual speech (faster-whisper)…");
    const fd = new FormData();
    fd.append("audio", blob, "speech.webm");
    try {
      const res = await apiFetch("/api/stt", { method: "POST", body: fd });
      if (res.text) {
        inputEl.value = (inputEl.value ? inputEl.value + " " : "") + res.text;
        inputEl.focus();
      } else {
        showToast("No speech detected in clip.");
      }
    } catch (err) {
      showToast(`STT error: ${err.message}`);
    }
  }

  /* ---------- Event Wiring ---------- */

  function bindStaticEvents() {
    // Tab Switching
    document.querySelectorAll(".nav-tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        document.querySelectorAll(".nav-tab").forEach((t) => t.classList.remove("active"));
        document.querySelectorAll(".view-panel").forEach((v) => v.classList.remove("active"));
        tab.classList.add("active");
        document.getElementById(tab.dataset.view).classList.add("active");
      });
    });

    // Twin chat form & mic
    document.getElementById("twin-chat-form").addEventListener("submit", handleSendTwinMessage);
    document.getElementById("twin-mic-btn").addEventListener("click", (e) =>
      toggleMicRecording(e.currentTarget, (blob) =>
        transcribeBlobToInput(blob, document.getElementById("twin-chat-input"))
      )
    );

    // Daily Check-in form, next question & mic
    document.getElementById("checkin-form").addEventListener("submit", handleCheckinSubmit);
    document.getElementById("checkin-mic-btn").addEventListener("click", (e) =>
      toggleMicRecording(e.currentTarget, (blob) =>
        transcribeBlobToInput(blob, document.getElementById("checkin-input"))
      )
    );
    document.getElementById("checkin-next-q-btn").addEventListener("click", async () => {
      await requestNextBiographerQuestion({ lens: state.selectedLens });
    });

    document.getElementById("checkin-location-save-btn").addEventListener("click", async () => {
      if (!state.currentUser) return;
      const locVal = document.getElementById("checkin-location-input").value.trim();
      if (!locVal) return;
      try {
        const resp = await apiFetch(`/api/users/${state.currentUser.id}/location`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ location_area: locVal }),
        });
        state.currentUser = resp.user;
        state.areaNewsTopics = resp.area_news_topics || [];
        renderAreaNewsTopics(state.areaNewsTopics);
        await requestNextBiographerQuestion({ lens: "local_news" });
        showToast(`Updated location to ${locVal} & fetched fresh local news!`);
      } catch (err) {
        showToast(`Location update error: ${err.message}`);
      }
    });

    document.getElementById("refresh-area-news-btn").addEventListener("click", async () => {
      if (!state.currentUser) return;
      showToast("Refreshing nearby & regional headlines…");
      await requestNextBiographerQuestion({ lens: "local_news", refresh_news: true });
    });

    // Manual memo form
    document.getElementById("manual-memo-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!state.currentUser) return;
      const inp = document.getElementById("manual-memo-input");
      const val = inp.value.trim();
      if (!val) return;
      inp.value = "";
      await apiFetch(`/api/users/${state.currentUser.id}/memories`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ fact_summary: val }),
      });
      await loadMemoriesAndPolicies();
      showToast("Memo added & auto-tiered by your group rules!");
    });

    // Voice Enrollment Recording
    document.getElementById("voice-record-btn").addEventListener("click", (e) => {
      const timerEl = document.getElementById("voice-record-timer");
      let secs = 0;
      const iv = setInterval(() => {
        secs += 1;
        timerEl.textContent = `Recording… ${secs}s`;
      }, 1000);

      toggleMicRecording(e.currentTarget, async (blob) => {
        clearInterval(iv);
        timerEl.textContent = "Analyzing voice pitch & pace…";
        const fd = new FormData();
        fd.append("audio", blob, "enroll.webm");
        fd.append("enrollment_phrase", document.getElementById("voice-script-prompt").textContent.trim());
        fd.append("preferred_voice_id", document.getElementById("voice-select-override").value);
        try {
          const resp = await apiFetch(`/api/users/${state.currentUser.id}/voice/enroll-audio`, {
            method: "POST",
            body: fd,
          });
          state.currentUser = resp.user;
          renderVoiceStudio();
          timerEl.textContent = `Enrolled (${resp.acoustic_analysis.duration_sec}s WAV saved)`;
          showToast("Voice registered & bilingual twin voice calibrated!");
          if (resp.preview_audio_url) playAudioUrl(resp.preview_audio_url, resp.preview_text);
        } catch (err) {
          timerEl.textContent = "";
          showToast(`Enrollment error: ${err.message}`);
        }
      });
    });

    // Voice Timbre Apply & Preview
    document.getElementById("voice-save-calibrate-btn").addEventListener("click", async () => {
      if (!state.currentUser) return;
      const chosenVoice = document.getElementById("voice-select-override").value;
      const cat = state.voiceCatalog.find((v) => v.id === chosenVoice);
      const resp = await apiFetch(`/api/users/${state.currentUser.id}/voice/calibrate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          gender_hint: cat ? cat.gender : "female",
          pitch_hz: cat ? cat.base_pitch_hz : 190,
          speaking_rate: 1.0,
          preferred_voice_id: chosenVoice,
        }),
      });
      state.currentUser = resp.user;
      renderVoiceStudio();
      showToast("Updated bilingual voice timbre!");
      if (resp.preview_audio_url) playAudioUrl(resp.preview_audio_url, resp.preview_text);
    });

    document.getElementById("voice-test-btn").addEventListener("click", async () => {
      if (!state.currentUser) return;
      const text = document.getElementById("voice-preview-input").value.trim();
      if (!text) return;
      const resp = await apiFetch(`/api/users/${state.currentUser.id}/voice/preview`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text }),
      });
      playAudioUrl(resp.audio_url, text);
    });

    // Auth Tabs, Sign In, Register, Sign Out & Directory Search
    const authTabLogin = document.getElementById("auth-tab-login");
    const authTabReg = document.getElementById("auth-tab-register");
    const loginForm = document.getElementById("login-form");
    const regForm = document.getElementById("register-form");
    const loginErr = document.getElementById("login-error");
    const regErr = document.getElementById("register-error");

    authTabLogin.addEventListener("click", () => {
      authTabLogin.classList.add("active");
      authTabReg.classList.remove("active");
      loginForm.classList.remove("hidden");
      regForm.classList.add("hidden");
      loginErr.classList.add("hidden");
    });

    authTabReg.addEventListener("click", () => {
      authTabReg.classList.add("active");
      authTabLogin.classList.remove("active");
      regForm.classList.remove("hidden");
      loginForm.classList.add("hidden");
      regErr.classList.add("hidden");
    });

    loginForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      loginErr.classList.add("hidden");
      const handle = document.getElementById("login-handle").value.trim();
      const password = document.getElementById("login-password").value;
      try {
        const resp = await apiFetch("/api/auth/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ handle, password }),
        });
        setSessionToken(resp.token);
        e.target.reset();
        await enterAuthenticatedSession(resp.user);
        showToast(`Signed in as ${resp.user.display_name}!`);
      } catch (err) {
        loginErr.textContent = err.message;
        loginErr.classList.remove("hidden");
      }
    });

    regForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      regErr.classList.add("hidden");
      const payload = {
        display_name: document.getElementById("reg-display-name").value.trim(),
        handle: document.getElementById("reg-handle").value.trim(),
        password: document.getElementById("reg-password").value,
        location_area: document.getElementById("reg-location").value.trim() || "San Francisco Bay Area, CA",
        preferred_lang: document.getElementById("reg-lang").value,
        timezone_str: document.getElementById("reg-timezone").value,
        gender_hint: document.getElementById("reg-gender").value,
      };
      try {
        const resp = await apiFetch("/api/auth/register", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        setSessionToken(resp.token);
        e.target.reset();
        await enterAuthenticatedSession(resp.user);
        showToast(`Welcome, ${resp.user.display_name}!`);
      } catch (err) {
        regErr.textContent = err.message;
        regErr.classList.remove("hidden");
      }
    });

    document.getElementById("logout-btn").addEventListener("click", async () => {
      try {
        await apiFetch("/api/auth/logout", { method: "POST" });
      } catch (_) {}
      setSessionToken("");
      state.currentUser = null;
      document.getElementById("push-notification-card").classList.remove("visible");
      showAuthGate();
      showToast("Signed out.");
    });

    const dirSearchInput = document.getElementById("directory-search-input");
    if (dirSearchInput) {
      let dirTimer = null;
      dirSearchInput.addEventListener("input", () => {
        clearTimeout(dirTimer);
        dirTimer = setTimeout(() => loadDirectory(dirSearchInput.value.trim()), 220);
      });
    }

    const userLangSel = document.getElementById("user-lang-select");
    if (userLangSel) {
      userLangSel.addEventListener("change", async () => {
        if (!state.currentUser) return;
        const preferred_lang = userLangSel.value;
        try {
          const resp = await apiFetch(`/api/users/${state.currentUser.id}/language`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ preferred_lang }),
          });
          state.currentUser = resp.user;
          state.areaNewsTopics = resp.area_news_topics || [];
          renderAreaNewsTopics(state.areaNewsTopics);
          await loadCheckinState();
          if (state.selectedPeerId) {
            await loadTwinChatThread(state.selectedPeerId);
          }
          const label = preferred_lang === "zh" ? "中文 (Mandarin)" : preferred_lang === "en" ? "English" : "Bilingual (EN + 中文)";
          showToast(`Language preference updated to ${label}!`);
        } catch (err) {
          showToast(`Language update error: ${err.message}`);
        }
      });
    }

    // Daily Reminder Schedule, Web Push & Interactive Notification Card
    document.getElementById("save-reminder-settings-btn").addEventListener("click", async () => {
      if (!state.currentUser) return;
      const payload = {
        enabled: document.getElementById("reminder-enabled-chk").checked,
        notify_on_peer_question: true,
        preferred_local_time: document.getElementById("reminder-time-input").value || "20:00",
        preferred_lens: state.selectedLens || "auto",
        timezone_str: document.getElementById("reminder-tz-select").value,
      };
      const resp = await apiFetch(`/api/users/${state.currentUser.id}/reminders`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      state.currentUser = resp.user;
      await loadReminderSettings({ skipAutoBanner: true });
      showToast(`Saved daily schedule (${payload.preferred_local_time} ${payload.timezone_str}) · Peer alerts always 24/7!`);
    });

    document.getElementById("enable-web-push-btn").addEventListener("click", enableBrowserWebPush);

    document.getElementById("send-test-reminder-btn").addEventListener("click", async () => {
      if (!state.currentUser) return;
      const btn = document.getElementById("send-test-reminder-btn");
      btn.disabled = true;
      try {
        const resp = await apiFetch(`/api/users/${state.currentUser.id}/reminders/test-send`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ lens: state.selectedLens }),
        });
        renderReminderDeliveries(resp.deliveries || []);
        await loadCheckinState();
        showInteractivePushBanner(resp.delivery);
      } catch (err) {
        showToast(`Reminder send error: ${err.message}`);
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById("push-card-close-btn").addEventListener("click", async () => {
      document.getElementById("push-notification-card").classList.remove("visible");
      const d = state.activePushBannerDelivery;
      if (d && d.id && state.currentUser && d.user_id === state.currentUser.id) {
        try {
          await apiFetch(`/api/reminders/${encodeURIComponent(d.id)}/ack`, { method: "POST" });
        } catch (_) {}
      }
    });

    document.getElementById("push-card-open-btn").addEventListener("click", async () => {
      document.getElementById("push-notification-card").classList.remove("visible");
      const d = state.activePushBannerDelivery;
      if (!d || !d.deep_link_path) return;
      const qIdx = d.deep_link_path.indexOf("?");
      if (qIdx !== -1) {
        await resolveDeepLinkQuery(d.deep_link_path.slice(qIdx));
      }
    });
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
