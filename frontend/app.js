(() => {
  "use strict";

  const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const priceFormatters = new Map();

  const state = {
    user: null,
    services: [],
    providers: [],
    providerMeta: new Map(), // providerId -> { serviceIds: Set<number>, services: [], availability: [] }
    selectedProviderId: null,
    selectedServiceId: null,
    appointments: [],
    nextCursor: null,
    activeTab: "browse",
    pendingIdempotencyKey: null,
    pendingPayloadFingerprint: null,
  };

  const $ = (id) => document.getElementById(id);

  function h(tag, props = {}, ...children) {
    const el = document.createElement(tag);
    for (const [key, val] of Object.entries(props || {})) {
      if (val === null || val === undefined || val === false) continue;
      if (key === "className") el.className = val;
      else if (key === "text") el.textContent = String(val);
      else if (key.startsWith("on") && typeof val === "function") {
        el.addEventListener(key.slice(2).toLowerCase(), val);
      } else if (key in el) {
        el[key] = val;
      } else {
        el.setAttribute(key, String(val));
      }
    }
    for (const child of children.flat()) {
      if (child === null || child === undefined || child === false) continue;
      el.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return el;
  }

  function makeIdempotencyKey() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  }

  function formatPrice(cents, currency = "USD") {
    const code = (currency || "USD").toUpperCase();
    let fmt = priceFormatters.get(code);
    if (!fmt) {
      try {
        fmt = new Intl.NumberFormat(undefined, { style: "currency", currency: code });
      } catch {
        fmt = new Intl.NumberFormat(undefined, { style: "currency", currency: "USD" });
      }
      priceFormatters.set(code, fmt);
    }
    return fmt.format((Number(cents) || 0) / 100);
  }

  function formatTimeShort(t) {
    return typeof t === "string" ? t.slice(0, 5) : "";
  }

  function formatInZone(isoStr, timeZone) {
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return isoStr;
    try {
      return new Intl.DateTimeFormat("en-US", {
        timeZone,
        weekday: "short",
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      }).format(d);
    } catch {
      return d.toLocaleString();
    }
  }

  function formatUtcRange(startIso, endIso) {
    const s = new Date(startIso);
    const e = new Date(endIso);
    if (Number.isNaN(s.getTime()) || Number.isNaN(e.getTime())) return "";
    const hhmm = (d) => `${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")}`;
    return `${s.toISOString().slice(0, 10)} ${hhmm(s)}–${hhmm(e)} UTC`;
  }

  function toDatetimeLocalValue(isoStr) {
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return "";
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function nextWednesdayLocalInput() {
    const now = new Date();
    const daysAhead = (3 - now.getDay() + 7) % 7 || 7;
    const target = new Date(now.getFullYear(), now.getMonth(), now.getDate() + daysAhead, 10, 0);
    const pad = (n) => String(n).padStart(2, "0");
    return `${target.getFullYear()}-${pad(target.getMonth() + 1)}-${pad(target.getDate())}T${pad(target.getHours())}:${pad(target.getMinutes())}`;
  }

  function toOffsetIso(datetimeLocal) {
    if (!datetimeLocal) return "";
    const d = new Date(datetimeLocal);
    if (Number.isNaN(d.getTime())) return "";
    const offsetMin = -d.getTimezoneOffset();
    const sign = offsetMin >= 0 ? "+" : "-";
    const abs = Math.abs(offsetMin);
    const hh = String(Math.floor(abs / 60)).padStart(2, "0");
    const mm = String(abs % 60).padStart(2, "0");
    const base = datetimeLocal.length === 16 ? `${datetimeLocal}:00` : datetimeLocal;
    return `${base}${sign}${hh}:${mm}`;
  }

  function normalizeTimeInput(val) {
    if (!val) return "";
    return val.length === 5 ? `${val}:00` : val;
  }

  function extractError(payload, status) {
    if (payload && typeof payload === "object") {
      if (typeof payload.detail === "string") return payload.detail;
      if (Array.isArray(payload.detail)) {
        return payload.detail.map((item) => item.msg || JSON.stringify(item)).join("; ");
      }
    }
    return `Request failed (HTTP ${status}).`;
  }

  function showBanner(elId, message, type = "error") {
    const el = $(elId);
    if (!el) return;
    if (!message) {
      el.classList.add("hidden");
      el.textContent = "";
      return;
    }
    el.className = `banner banner-${type}`;
    el.textContent = message;
  }

  async function apiFetch(
    path,
    { method = "GET", json, form, headers: extraHeaders = {}, suppressAuthClear = false } = {}
  ) {
    const headers = { Accept: "application/json", ...extraHeaders };
    let body;

    if (json !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(json);
    } else if (form !== undefined) {
      headers["Content-Type"] = "application/x-www-form-urlencoded";
      body = new URLSearchParams(form).toString();
    }

    const res = await fetch(path, {
      method,
      headers,
      body,
      credentials: "same-origin",
    });
    const text = await res.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = { detail: text };
      }
    }

    if (!res.ok) {
      if (res.status === 401 && !suppressAuthClear && state.user) {
        clearLocalSession();
      }
      const err = new Error(extractError(data, res.status));
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function clearLocalSession() {
    state.user = null;
    state.appointments = [];
    state.nextCursor = null;
    renderAuthUI();
    if (state.activeTab !== "browse") switchTab("browse");
  }

  function getMyProvider() {
    if (!state.user) return null;
    return state.providers.find((p) => p.user_id === state.user.id) || null;
  }

  function canManage() {
    if (!state.user) return false;
    return state.user.role === "admin" || getMyProvider() !== null;
  }

  /* Tabs & Auth Modal */
  function switchTab(tab) {
    state.activeTab = tab;
    const isAppt = tab === "appointments";
    const isManage = tab === "manage";

    $("btnTabBrowse").classList.toggle("active", tab === "browse");
    $("btnTabAppointments").classList.toggle("active", isAppt);
    $("btnTabManage").classList.toggle("active", isManage);

    $("panelBrowse").classList.toggle("hidden", tab !== "browse");
    $("panelAppointments").classList.toggle("hidden", !isAppt);
    $("panelManage").classList.toggle("hidden", !isManage);

    if (isAppt && state.user) loadAppointments({ reset: true });
    if (isManage) renderManageForms();
  }

  function openAuthModal(mode = "login") {
    showBanner("authError", "");
    setAuthMode(mode);
    $("authModal").classList.remove("hidden");
  }

  function closeAuthModal() {
    $("authModal").classList.add("hidden");
    showBanner("authError", "");
  }

  function setAuthMode(mode) {
    const isLogin = mode === "login";
    $("authTabLogin").classList.toggle("active", isLogin);
    $("authTabRegister").classList.toggle("active", !isLogin);
    $("formLogin").classList.toggle("hidden", !isLogin);
    $("formRegister").classList.toggle("hidden", isLogin);
    showBanner("authError", "");
  }

  /* Health & User */
  async function checkHealth() {
    const dot = $("healthDot");
    const label = $("healthLabel");
    try {
      await apiFetch("/ready", { suppressAuthClear: true });
      dot.className = "dot ok";
      label.textContent = "API online";
    } catch {
      dot.className = "dot err";
      label.textContent = "API offline";
    }
  }

  async function restoreSession() {
    try {
      state.user = await apiFetch("/auth/me", { suppressAuthClear: true });
    } catch {
      state.user = null;
    }
    renderAuthUI();
  }

  function renderAuthUI() {
    const area = $("authArea");
    area.innerHTML = "";

    const signedIn = Boolean(state.user);
    $("btnTabAppointments").classList.toggle("hidden", !signedIn);
    $("btnTabManage").classList.toggle("hidden", !canManage());
    $("bookingSignInHint").classList.toggle("hidden", signedIn);

    if (!signedIn) {
      area.appendChild(
        h("button", { className: "btn btn-ghost", type: "button", text: "Register", onClick: () => openAuthModal("register") })
      );
      area.appendChild(
        h("button", { className: "btn btn-primary", type: "button", text: "Sign in", onClick: () => openAuthModal("login") })
      );
      return;
    }

    const displayRole = state.user.role;

    area.appendChild(
      h(
        "div",
        { className: "user-chip" },
        h("span", { text: state.user.full_name }),
        h("span", { className: `role-badge role-${displayRole}`, text: displayRole })
      )
    );
    area.appendChild(
      h("button", {
        className: "btn btn-ghost",
        type: "button",
        text: "Sign out",
        onClick: async () => {
          try {
            await apiFetch("/auth/logout", { method: "POST", suppressAuthClear: true });
          } catch {
            // Even if session already expired, clear local UI state
          }
          clearLocalSession();
          showBanner("globalBanner", "Signed out.", "success");
          setTimeout(() => showBanner("globalBanner", ""), 2500);
        },
      })
    );
  }

  /* Catalog */
  async function loadCatalog() {
    try {
      const [services, providers] = await Promise.all([
        apiFetch("/services", { suppressAuthClear: true }),
        apiFetch("/providers", { suppressAuthClear: true }),
      ]);
      state.services = Array.isArray(services) ? services : [];
      state.providers = Array.isArray(providers) ? providers : [];

      const metaEntries = await Promise.all(
        state.providers.map(async (p) => {
          const [svcRes, avRes] = await Promise.allSettled([
            apiFetch(`/providers/${p.id}/services`, { suppressAuthClear: true }),
            apiFetch(`/providers/${p.id}/availability`, { suppressAuthClear: true }),
          ]);
          const linked = svcRes.status === "fulfilled" && Array.isArray(svcRes.value) ? svcRes.value : [];
          const avail = avRes.status === "fulfilled" && Array.isArray(avRes.value) ? avRes.value : [];
          const serviceIds = new Set(linked.map((item) => item.id ?? item.service_id).filter((id) => id !== undefined));
          return [p.id, { serviceIds, services: linked, availability: avail }];
        })
      );
      state.providerMeta = new Map(metaEntries);

      if (!state.providers.some((p) => p.id === state.selectedProviderId)) {
        state.selectedProviderId = state.providers.find((p) => p.is_active)?.id ?? state.providers[0]?.id ?? null;
      }
      if (!state.services.some((s) => s.id === state.selectedServiceId)) {
        state.selectedServiceId = state.services.find((s) => s.is_active)?.id ?? state.services[0]?.id ?? null;
      }

      renderCatalog();
      renderBookingSelectors();
      renderAuthUI();
      if (state.activeTab === "manage") renderManageForms();
    } catch (err) {
      showBanner("globalBanner", `Could not load catalog: ${err.message}`, "error");
    }
  }

  function renderCatalog() {
    const svcBox = $("servicesList");
    svcBox.innerHTML = "";

    if (!state.services.length) {
      svcBox.appendChild(h("p", { className: "muted", text: "No services yet." }));
    } else {
      for (const s of state.services) {
        const cls = ["item-card", s.id === state.selectedServiceId ? "selected" : "", !s.is_active ? "inactive" : ""]
          .filter(Boolean)
          .join(" ");

        svcBox.appendChild(
          h(
            "div",
            {
              className: cls,
              onClick: () => {
                state.selectedServiceId = s.id;
                renderCatalog();
                renderBookingSelectors();
              },
            },
            h(
              "div",
              { className: "item-title-row" },
              h("h3", { className: "item-title", text: s.name }),
              h("span", { className: "item-price", text: formatPrice(s.price_cents, s.currency) })
            ),
            h("p", {
              className: "item-desc",
              text: s.description && s.description !== "string" ? s.description : "Standard appointment service",
            }),
            h(
              "div",
              { className: "chip-row" },
              h("span", { className: "chip", text: `${s.duration_minutes} min` }),
              h("span", { className: "chip", text: `#${s.id}` }),
              !s.is_active ? h("span", { className: "chip", text: "inactive" }) : null
            )
          )
        );
      }
    }

    const provBox = $("providersList");
    provBox.innerHTML = "";

    if (!state.providers.length) {
      provBox.appendChild(h("p", { className: "muted", text: "No providers yet." }));
    } else {
      for (const p of state.providers) {
        const meta = state.providerMeta.get(p.id) || { serviceIds: new Set(), availability: [] };
        const cls = ["item-card", p.id === state.selectedProviderId ? "selected" : "", !p.is_active ? "inactive" : ""]
          .filter(Boolean)
          .join(" ");

        const offeredChips = [...meta.serviceIds].map((sid) => {
          const svc = state.services.find((s) => s.id === sid);
          return h("span", { className: "chip", text: svc ? svc.name : `Service #${sid}` });
        });

        const activeRules = meta.availability
          .filter((r) => r.is_active !== false)
          .sort((a, b) => a.day_of_week - b.day_of_week || String(a.start_time).localeCompare(String(b.start_time)));

        const hoursList = activeRules.length
          ? h(
              "ul",
              { className: "hours-list" },
              activeRules.map((r) =>
                h("li", { text: `${WEEKDAYS[r.day_of_week] ?? `Day ${r.day_of_week}`}: ${formatTimeShort(r.start_time)}–${formatTimeShort(r.end_time)}` })
              )
            )
          : h("p", { className: "item-desc", text: "No weekly hours configured yet." });

        provBox.appendChild(
          h(
            "div",
            {
              className: cls,
              onClick: () => {
                state.selectedProviderId = p.id;
                renderCatalog();
                renderBookingSelectors();
              },
            },
            h(
              "div",
              { className: "item-title-row" },
              h("h3", { className: "item-title", text: `Provider #${p.id}` }),
              h("span", { className: "chip", text: p.timezone })
            ),
            h("p", { className: "item-desc", text: p.bio || "Service provider" }),
            offeredChips.length ? h("div", { className: "chip-row" }, offeredChips) : h("p", { className: "item-desc", text: "No services linked yet." }),
            hoursList
          )
        );
      }
    }
  }

  function renderBookingSelectors() {
    const pSel = $("bookProvider");
    const sSel = $("bookService");

    pSel.innerHTML = "";
    for (const p of state.providers) {
      pSel.appendChild(
        h("option", {
          value: String(p.id),
          text: `#${p.id} — ${p.bio || "Provider"} (${p.timezone})`,
          selected: p.id === state.selectedProviderId,
        })
      );
    }

    sSel.innerHTML = "";
    for (const s of state.services) {
      sSel.appendChild(
        h("option", {
          value: String(s.id),
          text: `${s.name} — ${s.duration_minutes} min · ${formatPrice(s.price_cents, s.currency)}`,
          selected: s.id === state.selectedServiceId,
        })
      );
    }

    updateBookingHints();
    loadSuggestedSlots();
  }

  function ensureSlotsContainer() {
    let box = $("suggestedSlots");
    if (!box) {
      const anchor = $("bookStartPreview");
      if (!anchor || !anchor.parentNode) return null;
      box = h("div", { id: "suggestedSlots", className: "chip-row" });
      anchor.parentNode.insertBefore(box, anchor.nextSibling);
    }
    return box;
  }

  async function loadSuggestedSlots() {
    const box = ensureSlotsContainer();
    if (!box) return;
    box.innerHTML = "";

    const pId = Number($("bookProvider").value);
    const sId = Number($("bookService").value);
    const dtVal = $("bookStartAt").value;
    if (!pId || !sId || !dtVal) return;

    const dateStr = dtVal.slice(0, 10);
    const meta = state.providerMeta.get(pId);
    if (meta && !meta.serviceIds.has(sId)) return;

    const provider = state.providers.find((p) => p.id === pId);
    const tz = provider ? provider.timezone : "UTC";

    try {
      const slots = await apiFetch(
        `/providers/${pId}/slots?service_id=${encodeURIComponent(sId)}&date=${encodeURIComponent(dateStr)}`,
        { suppressAuthClear: true }
      );
      if (!Array.isArray(slots) || !slots.length) {
        box.appendChild(h("span", { className: "field-hint", text: `No open slots on ${dateStr}.` }));
        return;
      }
      const visible = slots.slice(0, 12);
      for (const slot of visible) {
        box.appendChild(
          h("button", {
            type: "button",
            className: "chip",
            text: formatInZone(slot.start_at, tz).split(", ").slice(-1)[0],
            title: `${slot.local_start} (${tz})`,
            onClick: () => {
              $("bookStartAt").value = toDatetimeLocalValue(slot.start_at);
              updateBookingHints();
            },
          })
        );
      }
    } catch {
      // Quietly omit slot hints if endpoint returns a conflict
    }
  }

  function updateBookingHints() {
    const pId = Number($("bookProvider").value);
    const sId = Number($("bookService").value);
    const meta = state.providerMeta.get(pId);
    const provider = state.providers.find((p) => p.id === pId);
    const hint = $("serviceLinkHint");

    if (meta && sId && !meta.serviceIds.has(sId)) {
      hint.textContent = "Note: This provider is not currently linked to the selected service (booking will return 409).";
      hint.className = "field-hint warn";
    } else {
      hint.textContent = "";
      hint.className = "field-hint hidden";
    }

    const iso = toOffsetIso($("bookStartAt").value);
    if (iso) {
      const tzNote = provider ? ` • Evaluated in ${provider.timezone}: ${formatInZone(iso, provider.timezone)}` : "";
      $("bookStartPreview").textContent = `Sending: ${iso}${tzNote}`;
    } else {
      $("bookStartPreview").textContent = "";
    }
  }

  /* Appointments */
  async function loadAppointments({ reset = true } = {}) {
    const box = $("appointmentsList");
    if (reset) {
      state.appointments = [];
      state.nextCursor = null;
      box.innerHTML = "";
      box.appendChild(h("p", { className: "muted", text: "Loading appointments..." }));
    }
    showBanner("apptFeedback", "");

    const params = new URLSearchParams();
    const statusFilter = $("filterStatus").value;
    if (statusFilter) params.set("status", statusFilter);
    if (!reset && state.nextCursor) params.set("cursor", state.nextCursor);
    const qs = params.toString() ? `?${params.toString()}` : "";

    try {
      const data = await apiFetch(`/appointments${qs}`);
      const items = Array.isArray(data) ? data : (data?.items || []);
      state.nextCursor = Array.isArray(data) ? null : (data?.next_cursor || null);
      state.appointments = reset ? items : state.appointments.concat(items);
      renderAppointments();
    } catch (err) {
      if (reset) box.innerHTML = "";
      showBanner("apptFeedback", err.message, "error");
    }
  }

  function renderAppointments() {
    const box = $("appointmentsList");
    box.innerHTML = "";

    if (!state.appointments.length) {
      box.appendChild(h("p", { className: "muted", text: "No appointments match this filter." }));
      return;
    }

    const myProvider = getMyProvider();
    const isAdmin = state.user && state.user.role === "admin";

    for (const appt of state.appointments) {
      const svc = state.services.find((s) => s.id === appt.service_id);
      const prov = state.providers.find((p) => p.id === appt.provider_id);
      const tz = prov ? prov.timezone : "UTC";
      const canConfirmOrComplete = isAdmin || (myProvider && appt.provider_id === myProvider.id);

      const actions = [];
      if (appt.status === "pending" && canConfirmOrComplete) {
        actions.push(
          h("button", {
            className: "btn btn-success btn-sm",
            type: "button",
            text: "Confirm",
            onClick: () => updateAppointmentStatus(appt.id, "confirmed"),
          })
        );
      }
      if (appt.status === "confirmed" && canConfirmOrComplete) {
        actions.push(
          h("button", {
            className: "btn btn-success btn-sm",
            type: "button",
            text: "Complete",
            onClick: () => updateAppointmentStatus(appt.id, "completed"),
          })
        );
      }
      if (appt.status === "pending" || appt.status === "confirmed") {
        actions.push(
          h("button", {
            className: "btn btn-danger btn-sm",
            type: "button",
            text: "Cancel",
            onClick: () => updateAppointmentStatus(appt.id, "cancelled"),
          })
        );
      }

      box.appendChild(
        h(
          "div",
          { className: "appt-row" },
          h(
            "div",
            { className: "appt-main" },
            h(
              "div",
              { className: "appt-title" },
              h("span", { text: svc ? svc.name : `Service #${appt.service_id}` }),
              h("span", { className: `status-badge status-${appt.status}`, text: appt.status }),
              h("span", { className: "chip", text: formatPrice(appt.price_cents, appt.currency) })
            ),
            h("div", {
              className: "appt-meta",
              text: `${formatInZone(appt.start_at, tz)} (${tz}) • ${formatUtcRange(appt.start_at, appt.end_at)}`,
            }),
            h("div", {
              className: "appt-meta",
              text: `Appt #${appt.id} • Provider #${appt.provider_id} • Client #${appt.client_id}${appt.notes ? ` • "${appt.notes}"` : ""}`,
            })
          ),
          h("div", { className: "appt-actions" }, actions)
        )
      );
    }

    if (state.nextCursor) {
      box.appendChild(
        h("button", {
          className: "btn btn-ghost",
          type: "button",
          text: "Load more",
          onClick: () => loadAppointments({ reset: false }),
        })
      );
    }
  }

  async function updateAppointmentStatus(id, status) {
    showBanner("apptFeedback", "");
    try {
      await apiFetch(`/appointments/${id}/status`, { method: "PATCH", json: { status } });
      showBanner("apptFeedback", `Appointment #${id} updated to "${status}".`, "success");
      await loadAppointments({ reset: true });
    } catch (err) {
      showBanner("apptFeedback", `HTTP ${err.status || ""}: ${err.message}`, "error");
    }
  }

  /* Manage Panel */
  function renderManageForms() {
    const isAdmin = state.user && state.user.role === "admin";
    const myProvider = getMyProvider();
    $("adminOnlyForms").classList.toggle("hidden", !isAdmin);

    const editableProviders = isAdmin ? state.providers : myProvider ? [myProvider] : [];
    for (const selId of ["linkProviderId", "availProviderId"]) {
      const sel = $(selId);
      sel.innerHTML = "";
      for (const p of editableProviders) {
        sel.appendChild(h("option", { value: String(p.id), text: `#${p.id} — ${p.bio || "Provider"} (${p.timezone})` }));
      }
    }

    const svcSel = $("linkServiceId");
    svcSel.innerHTML = "";
    for (const s of state.services) {
      svcSel.appendChild(h("option", { value: String(s.id), text: `#${s.id} — ${s.name}` }));
    }
  }

  /* Event Bindings */
  function bindEvents() {
    $("btnTabBrowse").addEventListener("click", () => switchTab("browse"));
    $("btnTabAppointments").addEventListener("click", () => switchTab("appointments"));
    $("btnTabManage").addEventListener("click", () => switchTab("manage"));

    $("btnCloseModal").addEventListener("click", closeAuthModal);
    $("authTabLogin").addEventListener("click", () => setAuthMode("login"));
    $("authTabRegister").addEventListener("click", () => setAuthMode("register"));
    $("authModal").addEventListener("click", (e) => {
      if (e.target === $("authModal")) closeAuthModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeAuthModal();
    });

    $("bookProvider").addEventListener("change", (e) => {
      state.selectedProviderId = Number(e.target.value);
      renderCatalog();
      updateBookingHints();
      loadSuggestedSlots();
    });
    $("bookService").addEventListener("change", (e) => {
      state.selectedServiceId = Number(e.target.value);
      renderCatalog();
      updateBookingHints();
      loadSuggestedSlots();
    });
    $("bookStartAt").addEventListener("input", () => {
      updateBookingHints();
      loadSuggestedSlots();
    });

    $("filterStatus").addEventListener("change", () => loadAppointments({ reset: true }));
    $("btnRefreshAppts").addEventListener("click", () => loadAppointments({ reset: true }));

    $("formLogin").addEventListener("submit", async (e) => {
      e.preventDefault();
      showBanner("authError", "");
      try {
        await apiFetch("/auth/login", {
          method: "POST",
          suppressAuthClear: true,
          form: {
            username: $("loginEmail").value.trim(),
            password: $("loginPassword").value,
          },
        });
        state.user = await apiFetch("/auth/me", { suppressAuthClear: true });
        closeAuthModal();
        renderAuthUI();
        showBanner("globalBanner", `Signed in as ${state.user.email}.`, "success");
        setTimeout(() => showBanner("globalBanner", ""), 2500);
      } catch (err) {
        showBanner("authError", err.message, "error");
      }
    });

    $("formRegister").addEventListener("submit", async (e) => {
      e.preventDefault();
      showBanner("authError", "");
      const email = $("regEmail").value.trim();
      const password = $("regPassword").value;
      const full_name = $("regName").value.trim();
      try {
        await apiFetch("/auth/register", {
          method: "POST",
          suppressAuthClear: true,
          json: { email, full_name, password },
        });
        await apiFetch("/auth/login", {
          method: "POST",
          suppressAuthClear: true,
          form: { username: email, password },
        });
        state.user = await apiFetch("/auth/me", { suppressAuthClear: true });
        closeAuthModal();
        renderAuthUI();
        showBanner("globalBanner", `Account created and signed in as ${state.user.email}.`, "success");
        setTimeout(() => showBanner("globalBanner", ""), 3000);
      } catch (err) {
        showBanner("authError", err.message, "error");
      }
    });

    $("bookingForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      showBanner("bookingFeedback", "");
      if (!state.user) {
        openAuthModal("login");
        return;
      }

      const payload = {
        provider_id: Number($("bookProvider").value),
        service_id: Number($("bookService").value),
        start_at: toOffsetIso($("bookStartAt").value),
        notes: $("bookNotes").value.trim() || null,
      };
      const fingerprint = JSON.stringify(payload);
      if (state.pendingPayloadFingerprint !== fingerprint || !state.pendingIdempotencyKey) {
        state.pendingPayloadFingerprint = fingerprint;
        state.pendingIdempotencyKey = makeIdempotencyKey();
      }

      const btn = $("btnBookSubmit");
      btn.disabled = true;
      try {
        const created = await apiFetch("/appointments", {
          method: "POST",
          json: payload,
          headers: { "Idempotency-Key": state.pendingIdempotencyKey },
        });
        state.pendingIdempotencyKey = null;
        state.pendingPayloadFingerprint = null;
        showBanner(
          "bookingFeedback",
          `Booked #${created.id} (${created.status}) — ${formatPrice(created.price_cents, created.currency)}. Stored as ${created.start_at}.`,
          "success"
        );
        $("bookNotes").value = "";
        loadSuggestedSlots();
      } catch (err) {
        showBanner("bookingFeedback", `HTTP ${err.status || ""}: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
      }
    });

    $("formAddService").addEventListener("submit", async (e) => {
      e.preventDefault();
      showBanner("manageFeedback", "");
      const currencyEl = $("svcCurrency");
      try {
        const svc = await apiFetch("/services", {
          method: "POST",
          json: {
            name: $("svcName").value.trim(),
            description: $("svcDesc").value.trim() || null,
            duration_minutes: Number($("svcDuration").value),
            price_cents: Number($("svcPriceCents").value),
            currency: currencyEl ? currencyEl.value.trim().toUpperCase() || "USD" : "USD",
          },
        });
        showBanner("manageFeedback", `Service #${svc.id} ("${svc.name}") created.`, "success");
        e.target.reset();
        $("svcDuration").value = "30";
        $("svcPriceCents").value = "2500";
        await loadCatalog();
      } catch (err) {
        showBanner("manageFeedback", err.message, "error");
      }
    });

    $("formAddProvider").addEventListener("submit", async (e) => {
      e.preventDefault();
      showBanner("manageFeedback", "");
      try {
        const prov = await apiFetch("/providers", {
          method: "POST",
          json: {
            user_id: Number($("provUserId").value),
            bio: $("provBio").value.trim(),
            timezone: $("provTimezone").value.trim(),
          },
        });
        showBanner("manageFeedback", `Provider #${prov.id} created (${prov.timezone}).`, "success");
        e.target.reset();
        $("provTimezone").value = "Asia/Kolkata";
        await loadCatalog();
      } catch (err) {
        showBanner("manageFeedback", err.message, "error");
      }
    });

    $("formLinkService").addEventListener("submit", async (e) => {
      e.preventDefault();
      showBanner("manageFeedback", "");
      const pId = Number($("linkProviderId").value);
      const sId = Number($("linkServiceId").value);
      try {
        await apiFetch(`/providers/${pId}/services/${sId}`, { method: "POST" });
        showBanner("manageFeedback", `Linked service #${sId} to provider #${pId}.`, "success");
        await loadCatalog();
      } catch (err) {
        showBanner("manageFeedback", err.message, "error");
      }
    });

    $("formAddAvail").addEventListener("submit", async (e) => {
      e.preventDefault();
      showBanner("manageFeedback", "");
      const pId = Number($("availProviderId").value);
      try {
        await apiFetch(`/providers/${pId}/availability`, {
          method: "POST",
          json: {
            day_of_week: Number($("availDay").value),
            start_time: normalizeTimeInput($("availStart").value),
            end_time: normalizeTimeInput($("availEnd").value),
          },
        });
        showBanner("manageFeedback", `Availability rule added for provider #${pId}.`, "success");
        await loadCatalog();
      } catch (err) {
        showBanner("manageFeedback", err.message, "error");
      }
    });
  }

  async function init() {
    $("bookStartAt").value = nextWednesdayLocalInput();
    bindEvents();
    await checkHealth();
    await Promise.all([loadCatalog(), restoreSession()]);
    updateBookingHints();
    loadSuggestedSlots();
  }

  init();
})();