/* FinAI — Frontend SPA Controller */

function getLocalDate() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function getLocalMonth() {
  return getLocalDate().slice(0, 7);
}

function parseVndInput(raw) {
  let s = String(raw || "").trim().toLowerCase();
  if (!s) return 0;
  s = s.replace(/\s+/g, "").replace(/đ|vnd|vnđ/g, "");
  // Handle Vietnamese shortcuts: "3tr5" -> 3500000, "3.5tr" -> 3500000, "500k" -> 500000
  let m = s.match(/^(\d+)(?:tr|triệu|trieu|củ|cu)(\d+)$/);
  if (m) return Number(m[1]) * 1_000_000 + Number(m[2].padEnd(6, "0").slice(0, 6));
  m = s.match(/^(\d+(?:[.,]\d+)?)(?:tr|triệu|trieu|củ|cu)$/);
  if (m) return Math.round(Number(m[1].replace(",", ".")) * 1_000_000);
  m = s.match(/^(\d+(?:[.,]\d+)?)(?:k|ngàn|ngan|nghìn|nghin)$/);
  if (m) return Math.round(Number(m[1].replace(",", ".")) * 1_000);
  // Strip thousand separators (3.000.000 or 3,000,000)
  const digits = s.replace(/[.,_]/g, "");
  const n = Number(digits);
  return Number.isFinite(n) && n > 0 ? n : 0;
}

const state = {
  view: "dashboard",
  month: getLocalMonth(),
  wallet: "", // "" = Tất cả ví, or specific wallet name (e.g. "Ví gia đình")
  trendMode: "daily",
  config: null,
  categories: [],
  wallets: [],
  dashboard: null,
  transactions: [],
  integrations: { google_apps_script: "", supabase_schema: "", loaded: false },
  aiDrafts: [],
  lastSavedAi: [],
  voice: {
    recording: false,
    mediaRecorder: null,
    chunks: [],
    timerId: null,
    seconds: 0,
    base64: "",
    mime: "",
    objectUrl: "",
  },
  image: {
    base64: "",
    mime: "",
  },
  charts: {
    category: null,
    trend: null,
  },
  auth: {
    pinEnabled: false,
    pinEnvManaged: false,
    unlocked: true,
    pinBuffer: "",
    bootstrapped: false,
    hiddenAt: 0,
  },
};

const AUTO_LOCK_HIDDEN_MS = 60 * 1000; // Auto-lock if app is backgrounded/screen off for >= 60s
const TAB_UNLOCK_KEY = "finai_tab_unlocked";
const BIO_STORAGE_KEY = "finai_biometric_cred";

const VIEW_TITLES = {
  dashboard: "Tổng quan tài chính",
  "ai-input": "Nhập liệu thông minh bằng AI",
  transactions: "Sổ giao dịch thu chi",
  budgets: "Ngân sách tháng & Cảnh báo",
  settings: "Cài đặt AI & Đồng bộ Cloud",
};

const SOURCE_LABELS = {
  text: "✍️ Văn bản",
  voice: "🎙️ Giọng nói",
  image: "📷 Ảnh hóa đơn",
  manual: "✏️ Thủ công",
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function formatVND(amount) {
  const n = Math.round(Number(amount) || 0);
  return n.toLocaleString("vi-VN") + " đ";
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function toast(message, type = "info", duration = 3800) {
  const box = $("#toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  box.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transform = "translateY(8px)";
    el.style.transition = "all 0.2s ease";
    setTimeout(() => el.remove(), 220);
  }, duration);
}

async function api(path, options = {}) {
  const opts = {
    method: options.method || "GET",
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    credentials: "same-origin",
  };
  if (options.body !== undefined) {
    opts.body = JSON.stringify(options.body);
  }
  const resp = await fetch(path, opts);
  const data = await resp.json().catch(() => ({}));
  if (resp.status === 401 && data.locked && !path.startsWith("/api/auth/")) {
    showPinLockScreen();
  }
  if (!resp.ok) {
    throw new Error(data.error || `Lỗi HTTP ${resp.status}`);
  }
  return data;
}

function getCategoryMeta(name) {
  return (
    state.categories.find((c) => c.name === name) || {
      name,
      icon: "📦",
      color: "#64748b",
      type: "expense",
    }
  );
}

/* ==================== NAVIGATION & THEME ==================== */

function setView(viewName) {
  state.view = viewName;
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${viewName}`));
  $$(".nav-item, .bottom-item").forEach((b) => b.classList.toggle("active", b.dataset.view === viewName));
  $("#page-title").textContent = VIEW_TITLES[viewName] || "FinAI";

  if (viewName === "dashboard") loadDashboard();
  if (viewName === "transactions") loadTransactions();
  if (viewName === "budgets") loadDashboard();
  if (viewName === "settings") {
    renderSettingsForm();
    ensureIntegrationsLoaded();
  }
}

function shiftMonth(delta) {
  const [y, m] = state.month.split("-").map(Number);
  const d = new Date(y, m - 1 + delta, 1);
  state.month = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
  $("#month-input").value = state.month;
  refreshCurrentView();
}

function refreshCurrentView() {
  if (state.view === "transactions") {
    loadTransactions();
  } else {
    loadDashboard();
  }
}

function initTheme() {
  const saved = localStorage.getItem("finai-theme") || "light";
  document.documentElement.dataset.theme = saved;
  $("#btn-theme").textContent = saved === "dark" ? "☀️" : "🌙";
}

function toggleTheme() {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("finai-theme", next);
  $("#btn-theme").textContent = next === "dark" ? "☀️" : "🌙";
  if (state.dashboard) renderCharts(state.dashboard);
}

function getWalletMeta(name) {
  const n = name || "Ví cá nhân";
  return (
    state.wallets.find((w) => w.name === n) || {
      name: n,
      icon: "👛",
      color: "#4f46e5",
    }
  );
}

function setActiveWallet(walletName) {
  state.wallet = walletName || "";
  $("#wallet-switcher").value = state.wallet;
  $("#tx-filter-wallet").value = state.wallet;
  if (state.wallet && $("#ai-default-wallet")) {
    const exists = state.wallets.some((w) => w.name === state.wallet);
    if (exists) $("#ai-default-wallet").value = state.wallet;
  }
  refreshCurrentView();
}

function populateWalletSelects() {
  const list = state.wallets || [];
  const allOpt = `<option value="">🌐 Tất cả ví</option>`;
  const opts = list
    .map((w) => `<option value="${escapeHtml(w.name)}">${w.icon} ${escapeHtml(w.name)}</option>`)
    .join("");

  const switcher = $("#wallet-switcher");
  switcher.innerHTML = allOpt + opts;
  switcher.value = state.wallet;

  const txFilter = $("#tx-filter-wallet");
  txFilter.innerHTML = allOpt + opts;
  txFilter.value = state.wallet;

  const aiWallet = $("#ai-default-wallet");
  const prevAi = aiWallet.value;
  aiWallet.innerHTML = opts || `<option value="Ví cá nhân">👤 Ví cá nhân</option>`;
  if (state.wallet && list.some((w) => w.name === state.wallet)) {
    aiWallet.value = state.wallet;
  } else if (prevAi && list.some((w) => w.name === prevAi)) {
    aiWallet.value = prevAi;
  }

  const mWallet = $("#m-wallet");
  if (mWallet) {
    mWallet.innerHTML = opts || `<option value="Ví cá nhân">👤 Ví cá nhân</option>`;
  }

  const trFrom = $("#tr-from");
  const trTo = $("#tr-to");
  if (trFrom && trTo) {
    trFrom.innerHTML = opts;
    trTo.innerHTML = opts;
    if (list.length >= 2) {
      trFrom.value = list[0].name;
      trTo.value = list[1].name;
    }
  }
}

/* ==================== CONFIG & STATUS ==================== */

async function ensureIntegrationsLoaded() {
  if (state.integrations.loaded) return;
  try {
    const intRes = await api("/api/integrations");
    state.integrations = { ...intRes, loaded: true };
  } catch {
    // ignore until user clicks copy
  }
}

async function loadBootstrap() {
  const q = `month=${encodeURIComponent(state.month)}&wallet=${encodeURIComponent(state.wallet)}`;
  const res = await api(`/api/bootstrap?${q}`);
  state.config = res.config;
  state.categories = res.categories;
  state.wallets = res.wallets || res.dashboard?.wallets || [];
  state.dashboard = res.dashboard;

  populateCategorySelects();
  populateWalletSelects();
  updateStatusBadges();
  renderSettingsForm();
  if (res.dashboard) {
    renderDashboard(res.dashboard);
    renderBudgetsView(res.dashboard);
  }
}

function populateCategorySelects() {
  const filterCat = $("#tx-filter-cat");
  filterCat.innerHTML = `<option value="">Tất cả danh mục</option>` +
    state.categories.map((c) => `<option value="${escapeHtml(c.name)}">${c.icon} ${escapeHtml(c.name)}</option>`).join("");

  const budgetCat = $("#budget-category");
  const expenseCats = state.categories.filter((c) => c.type === "expense");
  budgetCat.innerHTML =
    `<option value="__TOTAL__">🎯 Tổng ngân sách cả tháng</option>` +
    expenseCats.map((c) => `<option value="${escapeHtml(c.name)}">${c.icon} ${escapeHtml(c.name)}</option>`).join("");

  populateModalCategories("expense");
}

function populateModalCategories(txType, selectedValue = "") {
  const sel = $("#m-category");
  const list = state.categories.filter((c) => c.type === txType);
  sel.innerHTML = list.map((c) => `<option value="${escapeHtml(c.name)}">${c.icon} ${escapeHtml(c.name)}</option>`).join("");
  if (selectedValue && list.some((c) => c.name === selectedValue)) {
    sel.value = selectedValue;
  }
}

function updateStatusBadges() {
  const c = state.config;
  if (!c) return;

  const hasAnyKey = c.gemini_api_key_set || c.openai_api_key_set;
  $("#api-setup-banner").classList.toggle("hidden", hasAnyKey);

  const aiPill = $("#sidebar-ai-pill");
  const isGemini = c.ai_provider !== "openai";
  const activeKeySet = isGemini ? c.gemini_api_key_set : c.openai_api_key_set;
  aiPill.classList.toggle("warn", !activeKeySet);
  $("#sidebar-ai-text").textContent = isGemini
    ? `Gemini (${c.gemini_model})`
    : `OpenAI (${c.openai_model})`;

  const storageLabels = {
    sqlite: "SQLite cục bộ",
    google_sheets: "Google Sheets",
    supabase: "Supabase Cloud",
  };
  $("#sidebar-storage-text").textContent = storageLabels[c.storage_provider] || "SQLite cục bộ";

  $("#ai-provider-override").value = c.ai_provider || "gemini";
  $("#toggle-auto-save").checked = Boolean(c.auto_save_ai);

  state.auth.pinEnabled = Boolean(c.pin_enabled);
  state.auth.pinEnvManaged = Boolean(c.pin_env_managed);
  $("#btn-lock-app").classList.toggle("hidden", !state.auth.pinEnabled);
}

/* ==================== PIN LOCK & SECURITY ==================== */

function renderPinDots() {
  const len = state.auth.pinBuffer.length;
  const totalDots = Math.max(4, Math.min(8, len > 4 ? len : 4));
  let html = "";
  for (let i = 0; i < totalDots; i++) {
    html += `<span class="pin-dot ${i < len ? "filled" : ""}"></span>`;
  }
  $("#pin-dots").innerHTML = html;
  $("#btn-pin-unlock").disabled = len < 4;
}

function showPinLockScreen(errorMsg = "") {
  state.auth.unlocked = false;
  state.auth.pinBuffer = "";
  renderPinDots();
  const errEl = $("#pin-error");
  if (errorMsg) {
    errEl.textContent = errorMsg;
    errEl.classList.remove("hidden");
  } else {
    errEl.classList.add("hidden");
  }
  const hasBio = Boolean(getSavedBiometric() && window.PublicKeyCredential);
  $("#btn-bio-unlock").classList.toggle("hidden", !hasBio);
  $("#pin-lock-screen").classList.remove("hidden");
}

function hidePinLockScreen() {
  state.auth.unlocked = true;
  state.auth.pinBuffer = "";
  $("#pin-lock-screen").classList.add("hidden");
  $("#pin-error").classList.add("hidden");
}

function appendPinDigit(digit) {
  if (state.auth.pinBuffer.length >= 8) return;
  state.auth.pinBuffer += String(digit);
  $("#pin-error").classList.add("hidden");
  renderPinDots();
}

function backspacePin() {
  state.auth.pinBuffer = state.auth.pinBuffer.slice(0, -1);
  renderPinDots();
}

function clearPinInput() {
  state.auth.pinBuffer = "";
  renderPinDots();
}

async function submitPinUnlock() {
  if (state.auth.pinBuffer.length < 4) return;
  const btn = $("#btn-pin-unlock");
  btn.disabled = true;
  try {
    await api("/api/auth/unlock", {
      method: "POST",
      body: { pin: state.auth.pinBuffer },
    });
    sessionStorage.setItem(TAB_UNLOCK_KEY, "1");
    hidePinLockScreen();
    toast("Đã mở khóa FinAI!", "success");
    if (!state.auth.bootstrapped) {
      await bootstrapAndLoad();
    } else {
      await refreshCurrentView();
    }
  } catch (err) {
    state.auth.pinBuffer = "";
    renderPinDots();
    const dots = $("#pin-dots");
    dots.classList.remove("shake");
    void dots.offsetWidth;
    dots.classList.add("shake");
    $("#pin-error").textContent = err.message;
    $("#pin-error").classList.remove("hidden");
  } finally {
    btn.disabled = state.auth.pinBuffer.length < 4;
  }
}

async function lockAppNow() {
  sessionStorage.removeItem(TAB_UNLOCK_KEY);
  try {
    await api("/api/auth/logout", { method: "POST" });
  } catch {
    // ignore network error and still lock locally
  }
  showPinLockScreen();
}

function renderPinSettingsSection() {
  const c = state.config;
  if (!c) return;
  const enabled = Boolean(c.pin_enabled);
  const envManaged = Boolean(c.pin_env_managed);

  const pill = $("#pin-status-pill");
  pill.textContent = enabled ? (envManaged ? "Đang bật (Cloud ENV)" : "Đang bật") : "Đang tắt";
  pill.className = "pill " + (enabled ? "ok" : "muted");

  $("#pin-env-notice").classList.toggle("hidden", !envManaged);
  $("#pin-settings-form").classList.toggle("hidden", envManaged);
  $("#pin-current-group").classList.toggle("hidden", !enabled);
  $("#btn-disable-pin").classList.toggle("hidden", !enabled || envManaged);
  $("#btn-lock-now-settings").classList.toggle("hidden", !enabled);
  $("#btn-save-pin").textContent = enabled ? "🔐 Đổi mã PIN" : "🔐 Bật khóa mã PIN";
  renderBiometricSettingsSection();
}

/* ==================== WEBAUTHN (FINGERPRINT / FACE ID) ==================== */

function bufToB64Url(buf) {
  const bytes = new Uint8Array(buf);
  let bin = "";
  for (let i = 0; i < bytes.byteLength; i++) bin += String.fromCharCode(bytes[i]);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function b64UrlToBuf(str) {
  const pad = "=".repeat((4 - (str.length % 4)) % 4);
  const bin = atob(str.replace(/-/g, "+").replace(/_/g, "/") + pad);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return bytes.buffer;
}

function getSavedBiometric() {
  try {
    const raw = localStorage.getItem(BIO_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return parsed && parsed.cert && parsed.credential_id ? parsed : null;
  } catch {
    return null;
  }
}

async function renderBiometricSettingsSection() {
  const pill = $("#bio-status-pill");
  const help = $("#bio-help-text");
  const regBtn = $("#btn-register-bio");
  const remBtn = $("#btn-remove-bio");
  const pinEnabled = Boolean(state.config?.pin_enabled);

  if (!window.PublicKeyCredential || !window.isSecureContext) {
    pill.textContent = "Cần HTTPS";
    pill.className = "pill muted";
    help.textContent = "Mở khóa bằng Vân tay / Face ID yêu cầu chạy trên HTTPS (như link onrender.com) hoặc localhost.";
    regBtn.disabled = true;
    remBtn.classList.add("hidden");
    return;
  }

  let platformAvail = true;
  try {
    if (PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable) {
      platformAvail = await PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable();
    }
  } catch {
    platformAvail = true;
  }

  if (!platformAvail) {
    pill.textContent = "Thiết bị không hỗ trợ";
    pill.className = "pill muted";
    help.textContent = "Thiết bị hoặc trình duyệt hiện tại chưa bật Vân tay / Face ID / Windows Hello.";
    regBtn.disabled = true;
    remBtn.classList.add("hidden");
    return;
  }

  const saved = getSavedBiometric();
  if (!pinEnabled) {
    pill.textContent = "Cần bật mã PIN trước";
    pill.className = "pill muted";
    regBtn.disabled = true;
    remBtn.classList.add("hidden");
    return;
  }

  regBtn.disabled = false;
  if (saved) {
    pill.textContent = "Đã bật trên máy này";
    pill.className = "pill ok";
    help.textContent = "Đã kích hoạt Vân tay / Face ID cho thiết bị này. Khi khóa hoặc mở lại app, chỉ cần chạm nút Vân tay để mở ngay!";
    regBtn.textContent = "🔄 Đăng ký lại Vân tay / Face ID";
    remBtn.classList.remove("hidden");
  } else {
    pill.textContent = "Chưa bật";
    pill.className = "pill muted";
    help.textContent = "Đăng ký vân tay / Face ID (hoặc Windows Hello) để mở khóa nhanh 1 chạm trên điện thoại này. Mã PIN vẫn luôn dùng làm phương án dự phòng.";
    regBtn.textContent = "👆 Đăng ký Vân tay / Face ID";
    remBtn.classList.add("hidden");
  }
}

async function registerBiometricOnThisDevice() {
  if (!window.PublicKeyCredential) {
    return toast("Trình duyệt không hỗ trợ WebAuthn / Vân tay.", "error");
  }
  const btn = $("#btn-register-bio");
  btn.disabled = true;
  try {
    const opts = await api("/api/auth/webauthn/register-options", { method: "POST", body: {} });
    const cred = await navigator.credentials.create({
      publicKey: {
        challenge: b64UrlToBuf(opts.challenge),
        rp: { name: opts.rp_name || "FinAI", id: opts.rp_id },
        user: {
          id: b64UrlToBuf(opts.user_id),
          name: opts.user_name || "FinAI Owner",
          displayName: "FinAI Tài chính",
        },
        pubKeyCredParams: [{ type: "public-key", alg: -7 }], // ES256 (P-256)
        authenticatorSelection: {
          authenticatorAttachment: "platform",
          userVerification: "required",
          residentKey: "preferred",
        },
        timeout: 60000,
        attestation: "none",
      },
    });

    if (!cred || !cred.response || !cred.response.getPublicKey) {
      throw new Error("Trình duyệt không trả về khóa công khai (hãy cập nhật Chrome/Safari mới nhất).");
    }
    const spki = cred.response.getPublicKey();
    if (!spki) {
      throw new Error("Không trích xuất được khóa công khai P-256 từ thiết bị.");
    }

    const verified = await api("/api/auth/webauthn/register-verify", {
      method: "POST",
      body: {
        credential_id: bufToB64Url(cred.rawId),
        client_data: bufToB64Url(cred.response.clientDataJSON),
        public_key_spki: bufToB64Url(spki),
        device_label: navigator.platform || "Mobile Device",
      },
    });

    localStorage.setItem(
      BIO_STORAGE_KEY,
      JSON.stringify({
        credential_id: verified.credential_id,
        cert: verified.cert,
        label: verified.label,
      })
    );
    toast(verified.message || "Đã bật mở khóa bằng Vân tay / Face ID!", "success");
    await renderBiometricSettingsSection();
  } catch (err) {
    const msg =
      err?.name === "NotAllowedError"
        ? "Bạn đã hủy xác thực vân tay / Face ID."
        : err?.message || "Không thể đăng ký vân tay.";
    toast(msg, "error", 5000);
  } finally {
    btn.disabled = false;
  }
}

async function unlockWithBiometric() {
  const saved = getSavedBiometric();
  if (!saved || !window.PublicKeyCredential) {
    return toast("Thiết bị này chưa đăng ký vân tay. Hãy nhập mã PIN.", "warning");
  }
  const btn = $("#btn-bio-unlock");
  btn.disabled = true;
  $("#pin-error").classList.add("hidden");
  try {
    const opts = await api("/api/auth/webauthn/login-options", {
      method: "POST",
      body: { cert: saved.cert },
    });
    const assertion = await navigator.credentials.get({
      publicKey: {
        challenge: b64UrlToBuf(opts.challenge),
        rpId: opts.rp_id,
        allowCredentials: [
          {
            type: "public-key",
            id: b64UrlToBuf(opts.credential_id),
            transports: ["internal"],
          },
        ],
        userVerification: "required",
        timeout: 60000,
      },
    });

    if (!assertion || !assertion.response) {
      throw new Error("Không nhận được phản hồi xác thực vân tay.");
    }

    await api("/api/auth/webauthn/login-verify", {
      method: "POST",
      body: {
        cert: saved.cert,
        credential_id: bufToB64Url(assertion.rawId),
        client_data: bufToB64Url(assertion.response.clientDataJSON),
        auth_data: bufToB64Url(assertion.response.authenticatorData),
        signature: bufToB64Url(assertion.response.signature),
      },
    });

    sessionStorage.setItem(TAB_UNLOCK_KEY, "1");
    hidePinLockScreen();
    toast("Đã mở khóa bằng Vân tay / Face ID!", "success");
    if (!state.auth.bootstrapped) {
      await bootstrapAndLoad();
    } else {
      await refreshCurrentView();
    }
  } catch (err) {
    const msg =
      err?.name === "NotAllowedError"
        ? "Đã hủy quét vân tay. Bạn có thể chạm lại hoặc nhập mã PIN."
        : err?.message || "Không thể mở khóa bằng vân tay.";
    $("#pin-error").textContent = msg;
    $("#pin-error").classList.remove("hidden");
  } finally {
    btn.disabled = false;
  }
}

/* ==================== DASHBOARD & BUDGETS ==================== */

async function loadDashboard() {
  try {
    const q = `month=${encodeURIComponent(state.month)}&wallet=${encodeURIComponent(state.wallet)}`;
    const data = await api(`/api/dashboard?${q}`);
    state.dashboard = data;
    if (data.wallets) {
      state.wallets = data.wallets;
      populateWalletSelects();
    }
    renderDashboard(data);
    renderBudgetsView(data);
  } catch (err) {
    toast(err.message, "error");
  }
}

function renderWalletsGrid(data) {
  const grid = $("#dashboard-wallets-grid");
  if (!grid) return;
  const wallets = data.wallets || state.wallets || [];
  const totalBal = data.summary?.total_wallet_balance ?? wallets.reduce((a, w) => a + Number(w.balance || 0), 0);

  const allCard = `
    <div class="wallet-card ${state.wallet === "" ? "active" : ""}" data-select-wallet="">
      <div class="wallet-card-top">
        <div class="wallet-card-name">
          <span class="wallet-card-icon" style="background:rgba(79,70,229,0.14)">🌐</span>
          <span>Tất cả ví (${wallets.length})</span>
        </div>
      </div>
      <div class="wallet-card-bal ${totalBal >= 0 ? "income" : "expense"}">${formatVND(totalBal)}</div>
      <div class="wallet-card-meta"><span>Tổng tài sản các ví</span></div>
    </div>`;

  const wCards = wallets
    .map((w) => {
      const isAct = state.wallet === w.name;
      const bal = Number(w.balance || 0);
      return `
        <div class="wallet-card ${isAct ? "active" : ""}" data-select-wallet="${escapeHtml(w.name)}">
          <div class="wallet-card-top">
            <div class="wallet-card-name">
              <span class="wallet-card-icon" style="background:${w.color}22">${w.icon}</span>
              <span>${escapeHtml(w.name)}</span>
            </div>
            <button type="button" class="wallet-edit-btn" data-edit-wallet="${escapeHtml(w.id)}" title="Sửa ví">✏️</button>
          </div>
          <div class="wallet-card-bal ${bal >= 0 ? "" : "expense"}">${formatVND(bal)}</div>
          <div class="wallet-card-meta">
            <span class="amount-income">+${formatVND(w.month_income || 0)}</span>
            <span class="amount-expense">-${formatVND(w.month_expense || 0)}</span>
          </div>
        </div>`;
    })
    .join("");

  const addCard = `
    <div class="wallet-card add-new" id="btn-card-add-wallet">
      <span style="font-size:1.4rem">＋</span>
      <span>Thêm ví mới</span>
    </div>`;

  grid.innerHTML = allCard + wCards + addCard;
}

function renderDashboard(data) {
  renderWalletsGrid(data);
  const s = data.summary;
  $("#kpi-income").textContent = formatVND(s.total_income);
  $("#kpi-expense").textContent = formatVND(s.total_expense);
  $("#kpi-tx-count").textContent = `${s.transaction_count} giao dịch trong tháng`;

  const balEl = $("#kpi-balance");
  balEl.textContent = (s.net_balance >= 0 ? "+" : "") + formatVND(s.net_balance);
  balEl.className = "kpi-value " + (s.net_balance >= 0 ? "income" : "expense");
  $("#kpi-savings").textContent =
    s.total_income > 0 ? `Tỷ lệ tiết kiệm: ${s.savings_rate}%` : "Chưa có thu nhập tháng này";

  // Overall budget KPI
  const bar = $("#kpi-budget-bar");
  if (s.overall_budget > 0) {
    $("#kpi-budget").textContent = `${s.overall_budget_percent}%`;
    bar.style.width = `${Math.min(100, s.overall_budget_percent)}%`;
    bar.className =
      "progress-fill " +
      (s.overall_budget_percent >= 100
        ? "exceeded"
        : s.overall_budget_percent >= (state.config?.budget_warn_percent || 80)
        ? "warning"
        : "");
    $("#kpi-budget-sub").textContent = `Hạn mức ${formatVND(s.overall_budget)}`;
  } else {
    $("#kpi-budget").textContent = "Chưa đặt";
    bar.style.width = "0%";
    bar.className = "progress-fill";
    $("#kpi-budget-sub").textContent = "Thiết lập ở mục Ngân sách";
  }

  // Alerts banner & sidebar badge
  const alerts = data.alerts || [];
  const badge = $("#sidebar-alert-badge");
  badge.textContent = String(alerts.length);
  badge.classList.toggle("hidden", alerts.length === 0);

  renderAlertsInto($("#dashboard-alerts"), alerts);
  renderCharts(data);
  renderRecentList(data.recent_transactions || []);
  renderMiniBudgets(data.budgets || []);
}

function renderAlertsInto(container, alerts) {
  if (!alerts.length) {
    container.classList.add("hidden");
    container.innerHTML = "";
    return;
  }
  container.classList.remove("hidden");
  container.innerHTML = alerts
    .map(
      (a) => `
      <div class="alert-item ${a.level}">
        <span>${a.level === "danger" ? "🚨" : "⚠️"}</span>
        <span>${escapeHtml(a.message)}</span>
      </div>`
    )
    .join("");
}

function renderCharts(data) {
  if (typeof Chart === "undefined") return;
  const isDark = document.documentElement.dataset.theme === "dark";
  const textColor = isDark ? "#cbd5e1" : "#475569";
  const gridColor = isDark ? "rgba(148,163,184,0.12)" : "rgba(15,23,42,0.07)";

  // 1. Category Doughnut Chart
  const cats = data.category_breakdown || [];
  $("#chart-cat-total").textContent = formatVND(data.summary.total_expense);
  $("#chart-category-empty").classList.toggle("hidden", cats.length > 0);

  if (state.charts.category) {
    state.charts.category.destroy();
    state.charts.category = null;
  }
  if (cats.length > 0) {
    state.charts.category = new Chart($("#chart-category"), {
      type: "doughnut",
      data: {
        labels: cats.map((c) => c.category),
        datasets: [
          {
            data: cats.map((c) => c.amount),
            backgroundColor: cats.map((c) => c.color),
            borderWidth: 2,
            borderColor: isDark ? "#111827" : "#ffffff",
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        cutout: "66%",
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              label: (ctx) => ` ${ctx.label}: ${formatVND(ctx.parsed)}`,
            },
          },
        },
      },
    });
  }

  $("#category-legend").innerHTML = cats
    .map(
      (c) => `
      <div class="legend-row">
        <div class="legend-left">
          <span class="color-dot" style="background:${c.color}"></span>
          <span>${c.icon} ${escapeHtml(c.category)}</span>
        </div>
        <div><strong>${formatVND(c.amount)}</strong> <span class="muted text-xs">(${c.percent}%)</span></div>
      </div>`
    )
    .join("");

  // 2. Trend Bar Chart (Daily vs 6-month)
  const series = state.trendMode === "monthly" ? data.monthly_series : data.daily_series;
  const hasTrend = series && series.some((s) => s.income > 0 || s.expense > 0);
  $("#chart-trend-empty").classList.toggle("hidden", Boolean(hasTrend));

  if (state.charts.trend) {
    state.charts.trend.destroy();
    state.charts.trend = null;
  }
  if (hasTrend) {
    const labels =
      state.trendMode === "monthly"
        ? series.map((s) => s.month)
        : series.map((s) => `Ng ${s.day}`);

    state.charts.trend = new Chart($("#chart-trend"), {
      type: "bar",
      data: {
        labels,
        datasets: [
          {
            label: "Thu nhập",
            data: series.map((s) => s.income),
            backgroundColor: "rgba(16, 185, 129, 0.85)",
            borderRadius: 6,
            maxBarThickness: 28,
          },
          {
            label: "Chi tiêu",
            data: series.map((s) => s.expense),
            backgroundColor: "rgba(239, 68, 68, 0.85)",
            borderRadius: 6,
            maxBarThickness: 28,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        scales: {
          x: { ticks: { color: textColor }, grid: { display: false } },
          y: {
            ticks: {
              color: textColor,
              callback: (v) => (v >= 1000000 ? (v / 1000000).toFixed(1) + "tr" : v >= 1000 ? v / 1000 + "k" : v),
            },
            grid: { color: gridColor },
          },
        },
        plugins: {
          legend: { labels: { color: textColor } },
          tooltip: {
            callbacks: {
              label: (ctx) => ` ${ctx.dataset.label}: ${formatVND(ctx.parsed.y)}`,
            },
          },
        },
      },
    });
  }
}

function renderRecentList(items) {
  const box = $("#dashboard-recent");
  if (!items.length) {
    box.innerHTML = `<div class="muted text-sm">Chưa có giao dịch nào trong tháng ${escapeHtml(state.month)}.</div>`;
    return;
  }
  box.innerHTML = items
    .map((tx) => {
      const meta = getCategoryMeta(tx.category);
      const isInc = tx.type === "income";
      return `
        <div class="recent-item">
          <div class="recent-left">
            <div class="cat-avatar" style="background:${meta.color}22">${meta.icon}</div>
            <div style="min-width:0">
              <div class="recent-title">${escapeHtml(tx.description || tx.category)}</div>
              <div class="recent-meta">${escapeHtml(tx.date)} • ${escapeHtml(tx.wallet || "Ví cá nhân")} • ${escapeHtml(tx.category)} • ${SOURCE_LABELS[tx.source] || ""}</div>
            </div>
          </div>
          <div class="${isInc ? "amount-income" : "amount-expense"}">
            ${isInc ? "+" : "-"}${formatVND(tx.amount)}
          </div>
        </div>`;
    })
    .join("");
}

function renderMiniBudgets(budgets) {
  const box = $("#dashboard-budgets");
  if (!budgets.length) {
    box.innerHTML = `<div class="muted text-sm">Chưa có hạn mức nào. Hãy đặt ngân sách để nhận cảnh báo khi chi tiêu vượt mức.</div>`;
    return;
  }
  box.innerHTML = budgets
    .slice(0, 5)
    .map(
      (b) => `
      <div>
        <div class="budget-mini-head">
          <span>${b.icon} ${escapeHtml(b.label)}</span>
          <span>${b.percent}%</span>
        </div>
        <div class="progress-track sm">
          <div class="progress-fill ${b.status}" style="width:${Math.min(100, b.percent)}%"></div>
        </div>
        <div class="muted text-xs">${formatVND(b.spent)} / ${formatVND(b.limit)}</div>
      </div>`
    )
    .join("");
}

function renderBudgetsView(data) {
  $("#budget-month-label").textContent = data.month;
  const wBadge = $("#budget-wallet-badge");
  if (wBadge) {
    if (state.wallet) {
      const wm = getWalletMeta(state.wallet);
      wBadge.textContent = `${wm.icon} ${wm.name}`;
    } else {
      wBadge.textContent = "🌐 Tất cả ví";
    }
  }
  renderAlertsInto($("#budgets-alerts"), data.alerts || []);

  const budgets = data.budgets || [];
  const grid = $("#budget-cards-grid");
  $("#budgets-empty").classList.toggle("hidden", budgets.length > 0);

  grid.innerHTML = budgets
    .map((b) => {
      const statusText =
        b.status === "exceeded"
          ? `🚨 Đã vượt ${formatVND(Math.abs(b.remaining))}`
          : b.status === "warning"
          ? `⚠️ Sắp chạm ngưỡng (còn ${formatVND(b.remaining)})`
          : `✅ Còn lại ${formatVND(b.remaining)}`;
      return `
        <div class="card budget-card">
          <div class="budget-card-top">
            <div class="budget-title"><span>${b.icon}</span><span>${escapeHtml(b.label)}</span></div>
            <button class="btn btn-danger btn-xs" data-del-budget="${escapeHtml(b.category)}">Xóa</button>
          </div>
          <div class="budget-nums">
            <span>Đã chi: <strong>${formatVND(b.spent)}</strong></span>
            <span>Hạn mức: <strong>${formatVND(b.limit)}</strong></span>
          </div>
          <div class="progress-track">
            <div class="progress-fill ${b.status}" style="width:${Math.min(100, b.percent)}%"></div>
          </div>
          <div class="budget-status-text ${b.status}">${statusText} (${b.percent}%)</div>
        </div>`;
    })
    .join("");
}

/* ==================== AI INPUT (TEXT / VOICE / IMAGE) ==================== */

function setAiMode(mode) {
  $$(".mode-tab").forEach((t) => t.classList.toggle("active", t.dataset.mode === mode));
  $$(".ai-panel").forEach((p) => p.classList.toggle("active", p.id === `ai-panel-${mode}`));
}

function setAiLoading(loading, text = "AI đang phân tích và phân loại chi tiêu của bạn...") {
  $("#ai-loading").classList.toggle("hidden", !loading);
  $("#ai-loading-text").textContent = text;
  $("#btn-parse-text").disabled = loading;
  $("#btn-parse-voice").disabled = loading || !state.voice.base64;
  $("#btn-parse-image").disabled = loading || !state.image.base64;
}

async function runAiParse(payload, loadingText) {
  setAiLoading(true, loadingText);
  $("#ai-saved-card").classList.add("hidden");
  try {
    const provider = $("#ai-provider-override").value;
    const auto_save = $("#toggle-auto-save").checked;
    const default_wallet = $("#ai-default-wallet").value || state.wallet || "Ví cá nhân";
    const result = await api("/api/ai/parse", {
      method: "POST",
      body: { ...payload, provider, auto_save, default_wallet, client_date: getLocalDate() },
    });

    if (!result.transactions || !result.transactions.length) {
      toast("AI không nhận diện được khoản thu/chi nào. Hãy thử nhập kèm số tiền rõ hơn (VD: Ăn trưa 55k).", "warning", 5000);
      renderAiReview(result);
      return;
    }

    if (result.auto_saved) {
      const saved = result.saved_transactions || [];
      state.lastSavedAi = saved;
      const savedMonths = [...new Set(saved.map((t) => String(t.date || "").slice(0, 7)).filter(Boolean))];
      const otherMonth = savedMonths.find((m) => m !== state.month);
      toast(
        otherMonth
          ? `Đã lưu ${saved.length} giao dịch (có khoản thuộc tháng ${otherMonth})!`
          : `Đã tự động lưu ${saved.length} giao dịch vào sổ!`,
        "success",
        4500
      );
      $("#ai-result-card").classList.add("hidden");
      renderAiSavedCard(result, saved);
      clearInputsAfterSave(payload.input_type);
      await loadDashboard();
    } else {
      renderAiReview(result);
    }
  } catch (err) {
    toast(err.message, "error", 5500);
  } finally {
    setAiLoading(false);
  }
}

function renderAiSavedCard(result, savedItems) {
  const card = $("#ai-saved-card");
  card.classList.remove("hidden");
  $("#ai-saved-summary").textContent = result.summary || `Đã lưu ${savedItems.length} giao dịch.`;
  $("#ai-saved-provider").textContent = result.provider || "";

  const tBox = $("#ai-saved-transcript");
  if (result.transcript) {
    tBox.classList.remove("hidden");
    $("#ai-saved-transcript-text").textContent = result.transcript;
  } else {
    tBox.classList.add("hidden");
  }

  $("#ai-saved-list").innerHTML = savedItems
    .map((tx) => {
      const meta = getCategoryMeta(tx.category);
      const isInc = tx.type === "income";
      return `
        <div class="recent-item">
          <div class="recent-left">
            <div class="cat-avatar" style="background:${meta.color}22">${meta.icon}</div>
            <div style="min-width:0">
              <div class="recent-title">${escapeHtml(tx.description || tx.category)}</div>
              <div class="recent-meta">${escapeHtml(tx.date)} • ${getWalletMeta(tx.wallet).icon} ${escapeHtml(tx.wallet || "Ví cá nhân")} • ${escapeHtml(tx.category)}${tx.merchant ? " • " + escapeHtml(tx.merchant) : ""}</div>
            </div>
          </div>
          <div style="display:flex;align-items:center;gap:8px;flex-shrink:0">
            <span class="${isInc ? "amount-income" : "amount-expense"}">${isInc ? "+" : "-"}${formatVND(tx.amount)}</span>
            <button type="button" class="btn btn-ghost btn-xs" data-saved-edit="${escapeHtml(tx.id)}">Sửa</button>
            <button type="button" class="btn btn-danger btn-xs" data-saved-undo="${escapeHtml(tx.id)}">Hoàn tác</button>
          </div>
        </div>`;
    })
    .join("");
  card.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function clearInputsAfterSave(type) {
  if (type === "text") $("#ai-text-input").value = "";
  if (type === "voice") clearVoiceRecording();
  if (type === "image") clearImageUpload();
}

function renderAiReview(result) {
  state.aiDrafts = (result.transactions || []).map((t) => ({ ...t }));
  const card = $("#ai-result-card");
  card.classList.remove("hidden");

  $("#ai-result-summary").textContent = result.summary || `Nhận diện được ${state.aiDrafts.length} giao dịch.`;
  $("#ai-result-provider").textContent = result.provider || "";

  const tBox = $("#ai-transcript-box");
  if (result.transcript) {
    tBox.classList.remove("hidden");
    $("#ai-transcript-text").textContent = result.transcript;
  } else {
    tBox.classList.add("hidden");
  }

  renderDraftRows();
  card.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function renderDraftRows() {
  const list = $("#ai-review-list");
  if (!state.aiDrafts.length) {
    list.innerHTML = `<div class="muted text-sm">AI không tìm thấy giao dịch rõ ràng nào. Bạn có thể bấm "+ Thêm dòng" để nhập thủ công.</div>`;
    return;
  }

  list.innerHTML = state.aiDrafts
    .map((tx, idx) => {
      const cats = state.categories.filter((c) => c.type === tx.type);
      const catOpts = cats
        .map(
          (c) =>
            `<option value="${escapeHtml(c.name)}" ${c.name === tx.category ? "selected" : ""}>${c.icon} ${escapeHtml(
              c.name
            )}</option>`
        )
        .join("");

      const walletOpts = (state.wallets || [{ name: "Ví cá nhân", icon: "👤" }])
        .map(
          (w) =>
            `<option value="${escapeHtml(w.name)}" ${w.name === (tx.wallet || "Ví cá nhân") ? "selected" : ""}>${w.icon} ${escapeHtml(w.name)}</option>`
        )
        .join("");

      return `
        <div class="review-row" data-idx="${idx}">
          <input type="date" data-field="date" value="${escapeHtml(tx.date)}" />
          <select data-field="type">
            <option value="expense" ${tx.type === "expense" ? "selected" : ""}>Chi tiêu</option>
            <option value="income" ${tx.type === "income" ? "selected" : ""}>Thu nhập</option>
          </select>
          <select data-field="category">${catOpts}</select>
          <input type="number" data-field="amount" value="${tx.amount}" min="0" step="any" placeholder="Số tiền" />
          <input type="text" data-field="description" value="${escapeHtml(tx.description)}" placeholder="Mô tả" />
          <button class="btn btn-danger btn-xs" type="button" data-remove-draft="${idx}" title="Xóa dòng">✕</button>
          <div class="review-row-extra" style="grid-template-columns:160px 1fr 1fr">
            <select data-field="wallet">${walletOpts}</select>
            <input type="text" data-field="merchant" value="${escapeHtml(tx.merchant || "")}" placeholder="Cửa hàng / Đối tác" />
            <input type="text" data-field="note" value="${escapeHtml(tx.note || "")}" placeholder="Ghi chú" />
          </div>
        </div>`;
    })
    .join("");
}

/* ---- Voice Recorder ---- */

async function toggleVoiceRecording() {
  if (state.voice.recording) {
    stopVoiceRecording();
    return;
  }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    toast("Trình duyệt không hỗ trợ ghi âm micro. Bạn vẫn có thể tải lên tệp ghi âm.", "warning");
    return;
  }

  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const mimeCandidates = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg"];
    const supportedMime = mimeCandidates.find((m) => MediaRecorder.isTypeSupported?.(m)) || "";

    const recorder = supportedMime ? new MediaRecorder(stream, { mimeType: supportedMime }) : new MediaRecorder(stream);
    state.voice.chunks = [];
    state.voice.mediaRecorder = recorder;
    state.voice.recording = true;
    state.voice.seconds = 0;

    recorder.ondataavailable = (e) => {
      if (e.data && e.data.size > 0) state.voice.chunks.push(e.data);
    };

    recorder.onstop = () => {
      stream.getTracks().forEach((t) => t.stop());
      const blob = new Blob(state.voice.chunks, { type: recorder.mimeType || "audio/webm" });
      loadVoiceBlob(blob);
    };

    recorder.start();
    $("#btn-record-voice").classList.add("recording");
    $("#voice-status").textContent = "Đang ghi âm... Nhấn lại để dừng";
    $("#voice-wave").classList.remove("hidden");
    $("#voice-timer").textContent = "00:00";

    state.voice.timerId = setInterval(() => {
      state.voice.seconds += 1;
      const mm = String(Math.floor(state.voice.seconds / 60)).padStart(2, "0");
      const ss = String(state.voice.seconds % 60).padStart(2, "0");
      $("#voice-timer").textContent = `${mm}:${ss}`;
    }, 1000);
  } catch (err) {
    toast("Không thể truy cập micro: " + err.message, "error");
  }
}

function stopVoiceRecording() {
  state.voice.recording = false;
  clearInterval(state.voice.timerId);
  $("#btn-record-voice").classList.remove("recording");
  $("#voice-wave").classList.add("hidden");
  $("#voice-status").textContent = "Đã ghi âm xong — nhấn 'Phân tích giọng nói' bên dưới";
  if (state.voice.mediaRecorder && state.voice.mediaRecorder.state !== "inactive") {
    state.voice.mediaRecorder.stop();
  }
}

function loadVoiceBlob(blob) {
  if (state.voice.objectUrl) URL.revokeObjectURL(state.voice.objectUrl);
  state.voice.objectUrl = URL.createObjectURL(blob);
  $("#voice-audio-player").src = state.voice.objectUrl;
  $("#voice-preview-wrap").classList.remove("hidden");

  const reader = new FileReader();
  reader.onload = () => {
    state.voice.base64 = String(reader.result || "");
    state.voice.mime = blob.type || "audio/webm";
    $("#btn-parse-voice").disabled = false;
  };
  reader.readAsDataURL(blob);
}

function clearVoiceRecording() {
  if (state.voice.objectUrl) URL.revokeObjectURL(state.voice.objectUrl);
  state.voice.base64 = "";
  state.voice.mime = "";
  state.voice.objectUrl = "";
  $("#voice-preview-wrap").classList.add("hidden");
  $("#voice-audio-player").src = "";
  $("#voice-timer").textContent = "00:00";
  $("#voice-status").textContent = "Nhấn nút micro để bắt đầu nói khoản thu/chi của bạn";
  $("#voice-extra-note").value = "";
  $("#voice-file-input").value = "";
  $("#btn-parse-voice").disabled = true;
}

/* ---- Image Upload / Paste / Compress ---- */

function handleImageFile(file) {
  if (!file || !file.type.startsWith("image/")) {
    toast("Vui lòng chọn tệp hình ảnh hợp lệ.", "warning");
    return;
  }
  const reader = new FileReader();
  reader.onload = () => {
    const img = new Image();
    img.onload = () => {
      const maxDim = 1600;
      let { width, height } = img;
      if (width > maxDim || height > maxDim) {
        const scale = Math.min(maxDim / width, maxDim / height);
        width = Math.round(width * scale);
        height = Math.round(height * scale);
      }
      const canvas = document.createElement("canvas");
      canvas.width = width;
      canvas.height = height;
      canvas.getContext("2d").drawImage(img, 0, 0, width, height);
      const dataUrl = canvas.toDataURL("image/jpeg", 0.86);

      state.image.base64 = dataUrl;
      state.image.mime = "image/jpeg";
      $("#image-preview-el").src = dataUrl;
      $("#image-dropzone-empty").classList.add("hidden");
      $("#image-preview-wrap").classList.remove("hidden");
      $("#btn-parse-image").disabled = false;
    };
    img.src = String(reader.result || "");
  };
  reader.readAsDataURL(file);
}

function clearImageUpload() {
  state.image.base64 = "";
  state.image.mime = "";
  $("#image-preview-el").src = "";
  $("#image-preview-wrap").classList.add("hidden");
  $("#image-dropzone-empty").classList.remove("hidden");
  $("#image-file-input").value = "";
  $("#image-camera-input").value = "";
  $("#image-extra-note").value = "";
  $("#btn-parse-image").disabled = true;
}

/* ==================== TRANSACTIONS VIEW ==================== */

async function loadTransactions() {
  try {
    const allTime = $("#tx-all-time").checked;
    const q = allTime ? "" : `?month=${encodeURIComponent(state.month)}`;
    const res = await api(`/api/transactions${q}`);
    state.transactions = res.transactions || [];
    renderTransactionsTable();
  } catch (err) {
    toast(err.message, "error");
  }
}

function renderTransactionsTable() {
  const kw = $("#tx-search").value.trim().toLowerCase();
  const fWallet = $("#tx-filter-wallet").value;
  const fType = $("#tx-filter-type").value;
  const fCat = $("#tx-filter-cat").value;
  const fSource = $("#tx-filter-source").value;

  const filtered = state.transactions.filter((tx) => {
    if (fWallet && (tx.wallet || "Ví cá nhân") !== fWallet) return false;
    if (fType && tx.type !== fType) return false;
    if (fCat && tx.category !== fCat) return false;
    if (fSource && tx.source !== fSource) return false;
    if (kw) {
      const hay = `${tx.description} ${tx.merchant} ${tx.note} ${tx.category} ${tx.wallet || ""}`.toLowerCase();
      if (!hay.includes(kw)) return false;
    }
    return true;
  });

  const sumInc = filtered.filter((t) => t.type === "income").reduce((a, b) => a + Number(b.amount || 0), 0);
  const sumExp = filtered.filter((t) => t.type === "expense").reduce((a, b) => a + Number(b.amount || 0), 0);
  const net = sumInc - sumExp;

  $("#tx-stats-grid").innerHTML = `
    <div class="tx-stat-box">
      <div class="tx-stat-label">Số giao dịch</div>
      <div class="tx-stat-val">${filtered.length}</div>
    </div>
    <div class="tx-stat-box">
      <div class="tx-stat-label">Tổng thu</div>
      <div class="tx-stat-val amount-income">+${formatVND(sumInc)}</div>
    </div>
    <div class="tx-stat-box">
      <div class="tx-stat-label">Tổng chi</div>
      <div class="tx-stat-val amount-expense">-${formatVND(sumExp)}</div>
    </div>
    <div class="tx-stat-box">
      <div class="tx-stat-label">Chênh lệch</div>
      <div class="tx-stat-val ${net >= 0 ? "amount-income" : "amount-expense"}">${net >= 0 ? "+" : ""}${formatVND(net)}</div>
    </div>
  `;

  // Category breakdown statistics for filtered expenses
  const expByCat = {};
  filtered
    .filter((t) => t.type === "expense")
    .forEach((t) => {
      expByCat[t.category] = (expByCat[t.category] || 0) + Number(t.amount || 0);
    });
  const catEntries = Object.entries(expByCat).sort((a, b) => b[1] - a[1]);
  const catStatsEl = $("#tx-cat-stats");
  if (catEntries.length > 0 && sumExp > 0) {
    catStatsEl.classList.remove("hidden");
    catStatsEl.innerHTML =
      `<span class="muted text-xs" style="font-weight:700">Thống kê chi theo danh mục:</span>` +
      catEntries
        .map(([cat, amt]) => {
          const meta = getCategoryMeta(cat);
          const pct = Math.round((amt / sumExp) * 1000) / 10;
          return `<span class="tx-cat-chip"><span class="color-dot" style="background:${meta.color}"></span>${meta.icon} ${escapeHtml(cat)}: <strong>${formatVND(amt)}</strong> <span class="muted">(${pct}%)</span></span>`;
        })
        .join("");
  } else {
    catStatsEl.classList.add("hidden");
    catStatsEl.innerHTML = "";
  }

  const tbody = $("#tx-table-body");
  $("#tx-empty").classList.toggle("hidden", filtered.length > 0);

  tbody.innerHTML = filtered
    .map((tx) => {
      const meta = getCategoryMeta(tx.category);
      const wMeta = getWalletMeta(tx.wallet);
      const isInc = tx.type === "income";
      return `
        <tr>
          <td><strong>${escapeHtml(tx.date)}</strong></td>
          <td><span class="pill" style="background:${wMeta.color}1a;color:${wMeta.color}">${wMeta.icon} ${escapeHtml(
        wMeta.name
      )}</span></td>
          <td><span class="pill" style="background:${meta.color}1f;color:${meta.color}">${meta.icon} ${escapeHtml(
        tx.category
      )}</span></td>
          <td>
            <div><strong>${escapeHtml(tx.description || tx.category)}</strong></div>
            <div class="muted text-xs">${[tx.merchant, tx.note].filter(Boolean).map(escapeHtml).join(" • ")}</div>
          </td>
          <td><span class="pill muted">${SOURCE_LABELS[tx.source] || "✏️ Thủ công"}</span></td>
          <td class="right ${isInc ? "amount-income" : "amount-expense"}">
            ${isInc ? "+" : "-"}${formatVND(tx.amount)}
          </td>
          <td class="right" style="white-space:nowrap">
            <button class="btn btn-ghost btn-xs" data-edit-tx="${escapeHtml(tx.id)}">Sửa</button>
            <button class="btn btn-danger btn-xs" data-del-tx="${escapeHtml(tx.id)}">Xóa</button>
          </td>
        </tr>`;
    })
    .join("");
}

function openTxModal(tx = null) {
  $("#tx-modal").classList.remove("hidden");
  $("#tx-modal-title").textContent = tx ? "Chỉnh sửa giao dịch" : "Thêm giao dịch thủ công";
  $("#m-id").value = tx ? tx.id : "";
  $("#m-wallet").value = tx ? tx.wallet || "Ví cá nhân" : state.wallet || state.wallets[0]?.name || "Ví cá nhân";
  $("#m-type").value = tx ? tx.type : "expense";
  $("#m-date").value = tx ? tx.date : getLocalDate();
  populateModalCategories($("#m-type").value, tx ? tx.category : "");
  $("#m-amount").value = tx ? tx.amount : "";
  $("#m-description").value = tx ? tx.description : "";
  $("#m-merchant").value = tx ? tx.merchant || "" : "";
  $("#m-note").value = tx ? tx.note || "" : "";
}

function closeTxModal() {
  $("#tx-modal").classList.add("hidden");
}

/* ==================== WALLET MODAL (CREATE / EDIT / TRANSFER) ==================== */

function setWalletModalTab(tab) {
  $$("#wallet-modal [data-wtab]").forEach((b) => b.classList.toggle("active", b.dataset.wtab === tab));
  $("#wallet-form").classList.toggle("hidden", tab !== "create");
  $("#transfer-form").classList.toggle("hidden", tab !== "transfer");
  $("#wallet-modal-title").textContent =
    tab === "transfer" ? "🔄 Chuyển tiền giữa các ví" : $("#w-id").value ? "✏️ Chỉnh sửa ví" : "＋ Tạo ví mới";
}

function openWalletModal(wallet = null, tab = "create") {
  $("#wallet-modal").classList.remove("hidden");
  $("#w-id").value = wallet ? wallet.id : "";
  $("#w-name").value = wallet ? wallet.name : "";
  const icon = wallet ? wallet.icon || "👛" : "👛";
  $("#w-icon").value = icon;
  $$("#w-emoji-picker .emoji-opt").forEach((b) => b.classList.toggle("active", b.dataset.emoji === icon));
  $("#w-color").value = wallet ? wallet.color || "#4f46e5" : "#4f46e5";
  $("#w-balance").value = wallet ? String(wallet.initial_balance || 0) : "0";
  $("#w-note").value = wallet ? wallet.note || "" : "";
  $("#btn-delete-wallet").classList.toggle("hidden", !wallet);

  $("#tr-date").value = getLocalDate();
  $("#tr-amount").value = "";
  $("#tr-note").value = "";
  populateWalletSelects();
  setWalletModalTab(tab);
}

function closeWalletModal() {
  $("#wallet-modal").classList.add("hidden");
}

/* ==================== SETTINGS VIEW ==================== */

function renderSettingsForm() {
  const c = state.config;
  if (!c) return;

  const aiRadio = $(`input[name="ai_provider"][value="${c.ai_provider || "gemini"}"]`);
  if (aiRadio) aiRadio.checked = true;
  $("#cfg-gemini-key").value = "";
  $("#cfg-gemini-model").value = c.gemini_model || "gemini-4-hydrogen";
  $("#gemini-key-status").textContent = c.gemini_api_key_set ? `Đã lưu (${c.gemini_api_key_masked})` : "Chưa lưu key";
  $("#gemini-key-status").className = "pill " + (c.gemini_api_key_set ? "ok" : "muted");

  $("#cfg-openai-key").value = "";
  $("#cfg-openai-model").value = c.openai_model || "gpt-4o-mini";
  $("#openai-key-status").textContent = c.openai_api_key_set ? `Đã lưu (${c.openai_api_key_masked})` : "Chưa lưu key";
  $("#openai-key-status").className = "pill " + (c.openai_api_key_set ? "ok" : "muted");

  const stRadio = $(`input[name="storage_provider"][value="${c.storage_provider || "sqlite"}"]`);
  if (stRadio) stRadio.checked = true;
  $("#cfg-gs-url").value = c.google_sheets_url || "";
  $("#cfg-gs-token").value = "";
  $("#cfg-sb-url").value = c.supabase_url || "";
  $("#cfg-sb-key").value = "";
  $("#sb-key-status").textContent = c.supabase_anon_key_set ? `Đã lưu (${c.supabase_anon_key_masked})` : "Chưa lưu";

  $("#cfg-warn-pct").value = c.budget_warn_percent || 80;
  $("#cfg-auto-save").checked = Boolean(c.auto_save_ai);

  toggleStoragePanels(c.storage_provider || "sqlite");
  renderPinSettingsSection();
}

function toggleStoragePanels(provider) {
  $("#storage-panel-google_sheets").classList.toggle("hidden", provider !== "google_sheets");
  $("#storage-panel-supabase").classList.toggle("hidden", provider !== "supabase");
}

async function saveConfigPatch(patch, successMsg = "Đã lưu cài đặt!") {
  try {
    const res = await api("/api/config", { method: "POST", body: patch });
    state.config = res.config;
    updateStatusBadges();
    renderSettingsForm();
    toast(successMsg, "success");
  } catch (err) {
    toast(err.message, "error");
  }
}

/* ==================== EVENT BINDINGS ==================== */

function bindEvents() {
  // Navigation
  $$(".nav-item, .bottom-item").forEach((btn) =>
    btn.addEventListener("click", () => setView(btn.dataset.view))
  );
  $$("[data-view-link]").forEach((btn) =>
    btn.addEventListener("click", () => setView(btn.dataset.viewLink))
  );
  $$("[data-jump-ai]").forEach((btn) =>
    btn.addEventListener("click", () => {
      setView("ai-input");
      setAiMode(btn.dataset.jumpAi);
    })
  );

  $("#sidebar-ai-pill").addEventListener("click", () => setView("settings"));
  $("#sidebar-storage-pill").addEventListener("click", () => setView("settings"));
  $("#btn-quick-ai").addEventListener("click", () => setView("ai-input"));
  $("#btn-banner-settings").addEventListener("click", () => setView("settings"));
  $("#btn-theme").addEventListener("click", toggleTheme);

  // Month picker
  $("#month-input").value = state.month;
  $("#month-input").addEventListener("change", (e) => {
    if (e.target.value) {
      state.month = e.target.value;
      refreshCurrentView();
    }
  });
  $("#btn-prev-month").addEventListener("click", () => shiftMonth(-1));
  $("#btn-next-month").addEventListener("click", () => shiftMonth(1));

  // Trend chart toggle
  $$(".seg-btn").forEach((btn) =>
    btn.addEventListener("click", () => {
      $$(".seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.trendMode = btn.dataset.trend;
      if (state.dashboard) renderCharts(state.dashboard);
    })
  );

  // Seed Demo Data
  const handleSeedDemo = async () => {
    try {
      const res = await api("/api/demo/seed", { method: "POST", body: { month: state.month } });
      toast(res.message, "success");
      await loadDashboard();
    } catch (err) {
      toast(err.message, "error");
    }
  };
  $("#btn-banner-demo").addEventListener("click", handleSeedDemo);
  $("#btn-seed-demo").addEventListener("click", handleSeedDemo);

  // AI Mode Tabs
  $$(".mode-tab").forEach((tab) =>
    tab.addEventListener("click", () => setAiMode(tab.dataset.mode))
  );

  // AI Text
  $$(".example-chip").forEach((chip) =>
    chip.addEventListener("click", () => {
      $("#ai-text-input").value = chip.dataset.sample;
      $("#ai-text-input").focus();
    })
  );
  $("#ai-text-input").addEventListener("keydown", (e) => {
    if (e.ctrlKey && e.key === "Enter") $("#btn-parse-text").click();
  });
  $("#btn-parse-text").addEventListener("click", () => {
    const text = $("#ai-text-input").value.trim();
    if (!text) return toast("Hãy nhập nội dung chi tiêu trước.", "warning");
    runAiParse({ input_type: "text", text }, "AI đang đọc và phân loại văn bản...");
  });

  // AI Voice
  $("#btn-record-voice").addEventListener("click", toggleVoiceRecording);
  $("#btn-clear-voice").addEventListener("click", clearVoiceRecording);
  $("#voice-file-input").addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    if (file) {
      $("#voice-status").textContent = `Đã chọn tệp: ${file.name}`;
      loadVoiceBlob(file);
    }
  });
  $("#btn-parse-voice").addEventListener("click", () => {
    if (!state.voice.base64) return toast("Chưa có dữ liệu ghi âm.", "warning");
    runAiParse(
      {
        input_type: "voice",
        media_base64: state.voice.base64,
        media_mime: state.voice.mime,
        text: $("#voice-extra-note").value.trim(),
      },
      "AI đang nghe giọng nói và bóc tách chi tiêu..."
    );
  });

  // AI Image (upload, camera, drag-drop, Ctrl+V paste)
  $("#image-file-input").addEventListener("change", (e) => handleImageFile(e.target.files?.[0]));
  $("#image-camera-input").addEventListener("change", (e) => handleImageFile(e.target.files?.[0]));
  $("#btn-clear-image").addEventListener("click", clearImageUpload);

  const dropzone = $("#image-dropzone");
  dropzone.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropzone.classList.add("dragover");
  });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
    handleImageFile(e.dataTransfer?.files?.[0]);
  });
  document.addEventListener("paste", (e) => {
    if (state.view !== "ai-input") return;
    const item = Array.from(e.clipboardData?.items || []).find((i) => i.type.startsWith("image/"));
    if (item) {
      setAiMode("image");
      handleImageFile(item.getAsFile());
      toast("Đã dán ảnh từ clipboard!", "success");
    }
  });
  $("#btn-parse-image").addEventListener("click", () => {
    if (!state.image.base64) return toast("Chưa có ảnh hóa đơn.", "warning");
    runAiParse(
      {
        input_type: "image",
        media_base64: state.image.base64,
        media_mime: state.image.mime,
        text: $("#image-extra-note").value.trim(),
      },
      "AI đang quét ảnh hóa đơn và phân loại..."
    );
  });

  // AI Auto-Saved card actions
  $("#btn-ai-saved-goto-tx").addEventListener("click", () => setView("transactions"));
  $("#btn-ai-saved-close").addEventListener("click", () => $("#ai-saved-card").classList.add("hidden"));
  $("#ai-saved-list").addEventListener("click", async (e) => {
    const editBtn = e.target.closest("[data-saved-edit]");
    if (editBtn) {
      const tx = state.lastSavedAi.find((t) => t.id === editBtn.dataset.savedEdit);
      if (tx) openTxModal(tx);
      return;
    }
    const undoBtn = e.target.closest("[data-saved-undo]");
    if (undoBtn) {
      const id = undoBtn.dataset.savedUndo;
      try {
        await api(`/api/transactions/${encodeURIComponent(id)}`, { method: "DELETE" });
        state.lastSavedAi = state.lastSavedAi.filter((t) => t.id !== id);
        if (!state.lastSavedAi.length) {
          $("#ai-saved-card").classList.add("hidden");
        } else {
          renderAiSavedCard({ summary: `Còn ${state.lastSavedAi.length} giao dịch đã lưu.` }, state.lastSavedAi);
        }
        toast("Đã hoàn tác (xóa) giao dịch vừa lưu.", "success");
        await loadDashboard();
      } catch (err) {
        toast(err.message, "error");
      }
    }
  });

  // AI Review table events
  const syncDraftField = (e) => {
    const row = e.target.closest(".review-row");
    if (!row) return;
    const idx = Number(row.dataset.idx);
    const field = e.target.dataset.field;
    if (!field || !state.aiDrafts[idx]) return;
    state.aiDrafts[idx][field] = field === "amount" ? Number(e.target.value) : e.target.value;
  };
  $("#ai-review-list").addEventListener("input", syncDraftField);
  $("#ai-review-list").addEventListener("change", (e) => {
    syncDraftField(e);
    const row = e.target.closest(".review-row");
    if (!row) return;
    const idx = Number(row.dataset.idx);
    if (e.target.dataset.field === "type") {
      state.aiDrafts[idx].type = e.target.value;
      const firstCat = state.categories.find((c) => c.type === e.target.value);
      state.aiDrafts[idx].category = firstCat ? firstCat.name : "Chi tiêu khác";
      renderDraftRows();
    }
  });
  $("#ai-review-list").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-remove-draft]");
    if (!btn) return;
    state.aiDrafts.splice(Number(btn.dataset.removeDraft), 1);
    renderDraftRows();
  });
  $("#btn-ai-add-row").addEventListener("click", () => {
    state.aiDrafts.push({
      date: getLocalDate(),
      type: "expense",
      category: "Ăn uống",
      amount: 0,
      description: "",
      merchant: "",
      note: "",
      source: "text",
      ai_provider: $("#ai-provider-override").value,
    });
    renderDraftRows();
  });
  $("#btn-ai-discard").addEventListener("click", () => {
    state.aiDrafts = [];
    $("#ai-result-card").classList.add("hidden");
  });
  $("#btn-ai-save-all").addEventListener("click", async () => {
    if (!state.aiDrafts.length) return toast("Không có giao dịch nào để lưu.", "warning");
    const btn = $("#btn-ai-save-all");
    btn.disabled = true;
    try {
      await api("/api/transactions", { method: "POST", body: { transactions: state.aiDrafts } });
      toast(`Đã lưu ${state.aiDrafts.length} giao dịch thành công!`, "success");
      const src = state.aiDrafts[0]?.source;
      state.aiDrafts = [];
      $("#ai-result-card").classList.add("hidden");
      clearInputsAfterSave(src);
      await loadDashboard();
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  // Wallet switcher, cards & modal events
  $("#wallet-switcher").addEventListener("change", (e) => setActiveWallet(e.target.value));
  $("#btn-open-wallet-modal").addEventListener("click", () => openWalletModal(null, "create"));
  $("#btn-dash-add-wallet").addEventListener("click", () => openWalletModal(null, "create"));
  $("#btn-open-transfer").addEventListener("click", () => openWalletModal(null, "transfer"));
  $("#wallet-modal-close").addEventListener("click", closeWalletModal);
  $("#wallet-modal-cancel").addEventListener("click", closeWalletModal);
  $("#transfer-cancel").addEventListener("click", closeWalletModal);
  $("#wallet-modal-backdrop").addEventListener("click", closeWalletModal);
  $$("#wallet-modal [data-wtab]").forEach((btn) =>
    btn.addEventListener("click", () => setWalletModalTab(btn.dataset.wtab))
  );
  $$("#w-emoji-picker .emoji-opt").forEach((btn) =>
    btn.addEventListener("click", () => {
      $$("#w-emoji-picker .emoji-opt").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      $("#w-icon").value = btn.dataset.emoji;
    })
  );

  $("#dashboard-wallets-grid").addEventListener("click", (e) => {
    if (e.target.closest("#btn-card-add-wallet")) {
      openWalletModal(null, "create");
      return;
    }
    const editBtn = e.target.closest("[data-edit-wallet]");
    if (editBtn) {
      e.stopPropagation();
      const w = state.wallets.find((x) => x.id === editBtn.dataset.editWallet);
      if (w) openWalletModal(w, "create");
      return;
    }
    const card = e.target.closest("[data-select-wallet]");
    if (card) {
      setActiveWallet(card.dataset.selectWallet);
    }
  });

  $("#wallet-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = $("#w-id").value.trim();
    const name = $("#w-name").value.trim();
    if (!name) return toast("Vui lòng nhập tên ví.", "warning");
    const balRaw = $("#w-balance").value.trim();
    const initial_balance = balRaw === "" || balRaw === "0" ? 0 : parseVndInput(balRaw);
    const btn = $("#btn-save-wallet");
    btn.disabled = true;
    try {
      const res = await api("/api/wallets", {
        method: "POST",
        body: {
          id: id || undefined,
          name,
          icon: $("#w-icon").value || "👛",
          color: $("#w-color").value || "#4f46e5",
          initial_balance,
          note: $("#w-note").value.trim(),
        },
      });
      state.wallets = res.wallets || state.wallets;
      populateWalletSelects();
      closeWalletModal();
      toast(id ? `Đã cập nhật ví "${name}"!` : `Đã tạo ví mới "${name}"!`, "success");
      await loadDashboard();
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  $("#btn-delete-wallet").addEventListener("click", async () => {
    const id = $("#w-id").value.trim();
    const name = $("#w-name").value.trim();
    if (!id) return;
    if (!confirm(`Xóa ví "${name}"? Các giao dịch cũ của ví này sẽ tự động chuyển về ví còn lại.`)) return;
    try {
      const res = await api(`/api/wallets/${encodeURIComponent(id)}`, { method: "DELETE" });
      state.wallets = res.wallets || [];
      if (state.wallet === name) state.wallet = "";
      populateWalletSelects();
      closeWalletModal();
      toast(`Đã xóa ví "${name}".`, "success");
      await loadDashboard();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  $("#transfer-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const from_wallet = $("#tr-from").value;
    const to_wallet = $("#tr-to").value;
    const amount = parseVndInput($("#tr-amount").value);
    if (!amount || amount <= 0) return toast("Vui lòng nhập số tiền chuyển hợp lệ (VD: 2tr, 500k).", "warning");
    if (from_wallet === to_wallet) return toast("Ví nguồn và ví đích phải khác nhau.", "warning");
    const btn = $("#btn-submit-transfer");
    btn.disabled = true;
    try {
      const res = await api("/api/wallets/transfer", {
        method: "POST",
        body: {
          from_wallet,
          to_wallet,
          amount,
          date: $("#tr-date").value || getLocalDate(),
          note: $("#tr-note").value.trim(),
        },
      });
      closeWalletModal();
      toast(res.message || "Đã chuyển tiền giữa ví thành công!", "success");
      await loadDashboard();
      if (state.view === "transactions") await loadTransactions();
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  // Transactions filters & CRUD
  ["#tx-search", "#tx-filter-wallet", "#tx-filter-type", "#tx-filter-cat", "#tx-filter-source"].forEach((sel) =>
    $(sel).addEventListener("input", renderTransactionsTable)
  );
  $("#tx-all-time").addEventListener("change", loadTransactions);
  $("#btn-add-manual").addEventListener("click", () => openTxModal(null));
  $("#btn-export-csv").addEventListener("click", () => {
    const allTime = $("#tx-all-time").checked;
    const params = new URLSearchParams();
    if (!allTime) params.set("month", state.month);
    const fw = $("#tx-filter-wallet").value || state.wallet;
    if (fw) params.set("wallet", fw);
    const qs = params.toString();
    window.location.href = qs ? `/api/export/csv?${qs}` : "/api/export/csv";
  });

  $("#tx-table-body").addEventListener("click", async (e) => {
    const editBtn = e.target.closest("[data-edit-tx]");
    if (editBtn) {
      const tx = state.transactions.find((t) => t.id === editBtn.dataset.editTx);
      if (tx) openTxModal(tx);
      return;
    }
    const delBtn = e.target.closest("[data-del-tx]");
    if (delBtn) {
      if (!confirm("Bạn có chắc muốn xóa giao dịch này?")) return;
      try {
        await api(`/api/transactions/${encodeURIComponent(delBtn.dataset.delTx)}`, { method: "DELETE" });
        toast("Đã xóa giao dịch.", "success");
        await loadTransactions();
      } catch (err) {
        toast(err.message, "error");
      }
    }
  });

  // Modal events
  $("#m-type").addEventListener("change", (e) => populateModalCategories(e.target.value));
  $("#tx-modal-close").addEventListener("click", closeTxModal);
  $("#tx-modal-cancel").addEventListener("click", closeTxModal);
  $(".modal-backdrop").addEventListener("click", closeTxModal);
  $("#tx-modal-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = $("#m-id").value;
    const payload = {
      wallet: $("#m-wallet").value || "Ví cá nhân",
      type: $("#m-type").value,
      date: $("#m-date").value,
      category: $("#m-category").value,
      amount: Number($("#m-amount").value),
      description: $("#m-description").value.trim(),
      merchant: $("#m-merchant").value.trim(),
      note: $("#m-note").value.trim(),
      source: "manual",
    };
    try {
      if (id) {
        await api(`/api/transactions/${encodeURIComponent(id)}`, { method: "PUT", body: payload });
        toast("Đã cập nhật giao dịch.", "success");
      } else {
        await api("/api/transactions", { method: "POST", body: payload });
        toast("Đã thêm giao dịch mới.", "success");
      }
      closeTxModal();
      await loadTransactions();
      await loadDashboard();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Budgets events
  $("#budget-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const category = $("#budget-category").value;
    const amount = parseVndInput($("#budget-amount").value);
    if (!amount || amount <= 0) {
      return toast("Vui lòng nhập số tiền hợp lệ (VD: 3000000, 3.000.000 hoặc 3tr).", "warning");
    }
    const btn = $("#btn-save-budget");
    btn.disabled = true;
    btn.textContent = "Đang lưu...";
    try {
      await api("/api/budgets", {
        method: "POST",
        body: { month: state.month, wallet: state.wallet, category, amount },
      });
      $("#budget-amount").value = "";
      toast(`Đã lưu hạn mức ${formatVND(amount)} cho tháng ${state.month}!`, "success");
      await loadDashboard();
    } catch (err) {
      toast("Đặt ngân sách thất bại: " + err.message, "error", 5500);
    } finally {
      btn.disabled = false;
      btn.textContent = "Lưu hạn mức";
    }
  });

  $("#budget-cards-grid").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-del-budget]");
    if (!btn) return;
    const category = btn.dataset.delBudget;
    if (!confirm("Xóa hạn mức ngân sách này?")) return;
    try {
      await api(
        `/api/budgets?month=${encodeURIComponent(state.month)}&category=${encodeURIComponent(category)}&wallet=${encodeURIComponent(state.wallet)}`,
        { method: "DELETE" }
      );
      toast("Đã xóa hạn mức.", "success");
      await loadDashboard();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  $("#btn-copy-prev-budget").addEventListener("click", async () => {
    try {
      const res = await api("/api/budgets/copy-prev", { method: "POST", body: { month: state.month } });
      toast(`Đã sao chép ${res.copied} hạn mức từ tháng trước!`, "success");
      await loadDashboard();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Settings events
  $$('input[name="storage_provider"]').forEach((r) =>
    r.addEventListener("change", () => toggleStoragePanels(r.value))
  );

  $("#btn-save-ai-cfg").addEventListener("click", () => {
    const provider = $('input[name="ai_provider"]:checked')?.value || "gemini";
    const gKey = $("#cfg-gemini-key").value.trim();
    const oKey = $("#cfg-openai-key").value.trim();
    saveConfigPatch(
      {
        ai_provider: provider,
        gemini_api_key: gKey ? gKey : "__KEEP__",
        gemini_model: $("#cfg-gemini-model").value,
        openai_api_key: oKey ? oKey : "__KEEP__",
        openai_model: $("#cfg-openai-model").value,
      },
      "Đã lưu cài đặt AI API!"
    );
  });

  const testAi = async (provider) => {
    toast(`Đang kiểm tra kết nối ${provider}...`, "info");
    try {
      const res = await api("/api/ai/test", { method: "POST", body: { provider } });
      toast(res.message, "success", 5000);
    } catch (err) {
      toast(err.message, "error", 5500);
    }
  };
  $("#btn-test-gemini").addEventListener("click", () => testAi("gemini"));
  $("#btn-test-openai").addEventListener("click", () => testAi("openai"));

  $("#btn-save-storage-cfg").addEventListener("click", () => {
    const storage_provider = $('input[name="storage_provider"]:checked')?.value || "sqlite";
    const gsToken = $("#cfg-gs-token").value.trim();
    const sbKey = $("#cfg-sb-key").value.trim();
    saveConfigPatch(
      {
        storage_provider,
        google_sheets_url: $("#cfg-gs-url").value.trim(),
        google_sheets_token: gsToken ? gsToken : "__KEEP__",
        supabase_url: $("#cfg-sb-url").value.trim(),
        supabase_anon_key: sbKey ? sbKey : "__KEEP__",
      },
      "Đã lưu cấu hình lưu trữ!"
    );
  });

  $("#btn-test-storage").addEventListener("click", async () => {
    toast("Đang kiểm tra kết nối lưu trữ...", "info");
    try {
      const res = await api("/api/storage/test", { method: "POST" });
      toast(res.message, "success", 5000);
    } catch (err) {
      toast(err.message, "error", 5500);
    }
  });

  $("#btn-sync-cloud").addEventListener("click", async () => {
    toast("Đang đồng bộ dữ liệu từ máy lên Cloud...", "info");
    try {
      const res = await api("/api/storage/sync-local-to-cloud", { method: "POST" });
      toast(res.message, "success", 5000);
    } catch (err) {
      toast(err.message, "error", 5500);
    }
  });

  $("#btn-save-general-cfg").addEventListener("click", () => {
    saveConfigPatch(
      {
        budget_warn_percent: Number($("#cfg-warn-pct").value) || 80,
        auto_save_ai: $("#cfg-auto-save").checked,
      },
      "Đã lưu tùy chọn chung!"
    );
  });

  const copyCode = async (text, label) => {
    try {
      await navigator.clipboard.writeText(text);
      toast(`Đã copy ${label} vào clipboard!`, "success");
    } catch {
      toast("Trình duyệt không cho phép copy tự động.", "warning");
    }
  };
  $("#btn-copy-gs").addEventListener("click", async () => {
    await ensureIntegrationsLoaded();
    copyCode(state.integrations.google_apps_script, "mã Google Apps Script");
  });
  $("#btn-copy-sql").addEventListener("click", async () => {
    await ensureIntegrationsLoaded();
    copyCode(state.integrations.supabase_schema, "mã SQL Supabase");
  });

  // PIN Lock & Biometric Settings events
  $("#btn-lock-app").addEventListener("click", lockAppNow);
  $("#btn-lock-now-settings").addEventListener("click", lockAppNow);
  $("#btn-bio-unlock").addEventListener("click", unlockWithBiometric);
  $("#btn-register-bio").addEventListener("click", registerBiometricOnThisDevice);
  $("#btn-remove-bio").addEventListener("click", () => {
    localStorage.removeItem(BIO_STORAGE_KEY);
    toast("Đã hủy đăng ký Vân tay / Face ID trên thiết bị này.", "success");
    renderBiometricSettingsSection();
  });
  $$(".pin-key[data-digit]").forEach((btn) =>
    btn.addEventListener("click", () => appendPinDigit(btn.dataset.digit))
  );
  $("#pin-key-back").addEventListener("click", backspacePin);
  $("#pin-key-clear").addEventListener("click", clearPinInput);
  $("#btn-pin-unlock").addEventListener("click", submitPinUnlock);

  document.addEventListener("keydown", (e) => {
    if ($("#pin-lock-screen").classList.contains("hidden")) return;
    if (/^[0-9]$/.test(e.key)) {
      e.preventDefault();
      appendPinDigit(e.key);
    } else if (e.key === "Backspace") {
      e.preventDefault();
      backspacePin();
    } else if (e.key === "Escape") {
      e.preventDefault();
      clearPinInput();
    } else if (e.key === "Enter") {
      e.preventDefault();
      submitPinUnlock();
    }
  });

  $("#pin-settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const current_pin = $("#cfg-pin-current").value.trim();
    const new_pin = $("#cfg-pin-new").value.trim();
    const confirm_pin = $("#cfg-pin-confirm").value.trim();
    if (!/^\d{4,8}$/.test(new_pin)) {
      return toast("Mã PIN mới phải gồm từ 4 đến 8 chữ số.", "warning");
    }
    if (new_pin !== confirm_pin) {
      return toast("Mã PIN xác nhận không khớp.", "warning");
    }
    try {
      const res = await api("/api/auth/pin", {
        method: "POST",
        body: { action: "set", current_pin, new_pin },
      });
      sessionStorage.setItem(TAB_UNLOCK_KEY, "1");
      state.config = res.config;
      $("#cfg-pin-current").value = "";
      $("#cfg-pin-new").value = "";
      $("#cfg-pin-confirm").value = "";
      updateStatusBadges();
      renderPinSettingsSection();
      toast(res.message || "Đã bật khóa mã PIN!", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  $("#btn-disable-pin").addEventListener("click", async () => {
    const current_pin = $("#cfg-pin-current").value.trim();
    if (!current_pin) {
      $("#cfg-pin-current").focus();
      return toast("Hãy nhập mã PIN hiện tại để tắt khóa PIN.", "warning");
    }
    try {
      const res = await api("/api/auth/pin", {
        method: "POST",
        body: { action: "disable", current_pin },
      });
      state.config = res.config;
      $("#cfg-pin-current").value = "";
      updateStatusBadges();
      renderPinSettingsSection();
      toast(res.message || "Đã tắt khóa mã PIN.", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });
}

/* ==================== INIT ==================== */

function setStartupBanner(visible, text = "Đang tải dữ liệu tài chính...") {
  const el = $("#startup-loading-bar");
  if (!el) return;
  el.classList.toggle("hidden", !visible);
  $("#startup-loading-text").textContent = text;
}

async function bootstrapAndLoad() {
  setStartupBanner(true, "Đang tải dữ liệu tài chính...");
  try {
    await loadBootstrap();
    state.auth.bootstrapped = true;
  } finally {
    setStartupBanner(false);
  }
}

document.addEventListener("visibilitychange", () => {
  if (!state.auth.pinEnabled || !state.auth.unlocked) return;
  if (document.hidden) {
    state.auth.hiddenAt = Date.now();
  } else if (state.auth.hiddenAt && Date.now() - state.auth.hiddenAt >= AUTO_LOCK_HIDDEN_MS) {
    state.auth.hiddenAt = 0;
    lockAppNow();
  }
});

document.addEventListener("DOMContentLoaded", async () => {
  initTheme();
  bindEvents();
  const slowTimer = setTimeout(() => {
    setStartupBanner(true, "Máy chủ Cloud đang thức dậy (mất vài giây ở lần mở đầu)...");
  }, 1800);
  try {
    const authStatus = await api("/api/auth/status");
    clearTimeout(slowTimer);
    setStartupBanner(false);
    state.auth.pinEnabled = Boolean(authStatus.pin_enabled);
    state.auth.pinEnvManaged = Boolean(authStatus.pin_env_managed);
    state.auth.unlocked = Boolean(authStatus.unlocked);
    $("#btn-lock-app").classList.toggle("hidden", !state.auth.pinEnabled);

    // Require PIN whenever opening a fresh app/tab session even if browser kept a cookie
    const unlockedThisTab = sessionStorage.getItem(TAB_UNLOCK_KEY) === "1";
    if (state.auth.pinEnabled && (!state.auth.unlocked || !unlockedThisTab)) {
      if (state.auth.unlocked && !unlockedThisTab) {
        await api("/api/auth/logout", { method: "POST" }).catch(() => {});
      }
      showPinLockScreen();
      return;
    }
    await bootstrapAndLoad();
  } catch (err) {
    clearTimeout(slowTimer);
    setStartupBanner(false);
    toast("Không thể kết nối máy chủ FinAI: " + err.message, "error");
  }
});
