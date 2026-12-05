const $ = (selector) => document.querySelector(selector);
const MAX_MESSAGES = 500;
const messages = [];
const topicCounts = new Map();
let subscriptions = [];
let paused = false;
let socket;
let socketGeneration = 0;
let reconnectTimer;
let reconnectDelay = 1000;
let profiles = [];
let authActive = false;
let appStarted = false;
let status = { state: "disconnected", metrics: {}, subscriptions: [] };

function showAuth(mode = "login") {
  authActive = false;
  appStarted = false;
  socketGeneration++;
  clearTimeout(reconnectTimer);
  if (socket && socket.readyState < WebSocket.CLOSING) socket.close();
  messages.length = 0;
  topicCounts.clear();
  subscriptions = [];
  profiles = [];
  for (const form of ["#connection-form", "#publish-form", "#subscribe-form", "#user-create-form"]) {
    $(form).reset();
  }
  syncTlsOptions();
  $("#auth-password").value = "";
  $("#message-filter").value = "";
  $("#profile-select").replaceChildren(new Option("Seleccionar perfil", ""));
  $(".publisher").open = false;
  $("#toast-region").replaceChildren();
  $("#users-list").replaceChildren();
  $("#current-user").textContent = "";
  renderMessages();
  setStatus({ state: "disconnected", host: null, port: null, metrics: {}, subscriptions: [], sys_restricted: false, last_error: null });
  for (const dialog of [$("#connection-dialog"), $("#users-dialog")]) {
    if (dialog.open) dialog.close();
  }
  $("#app-screen").hidden = true;
  $("#auth-screen").hidden = false;
  const setup = mode === "setup";
  $("#auth-eyebrow").textContent = setup ? "CONFIGURACIÓN INICIAL" : "ACCESO PROTEGIDO";
  $("#auth-title").textContent = setup ? "Crear administrador" : "Iniciar sesión";
  $("#auth-description").textContent = setup
    ? "Todavía no hay cuentas. Crea la cuenta administradora para proteger y gestionar este monitor."
    : "Ingresa con tu cuenta para abrir el monitor MQTT.";
  $("#auth-submit").textContent = setup ? "Crear administrador" : "Iniciar sesión";
  $("#auth-password").autocomplete = setup ? "new-password" : "current-password";
  $("#auth-password").minLength = setup ? 12 : 1;
  $("#password-hint").hidden = !setup;
}

async function startApplication(user) {
  authActive = true;
  $("#auth-screen").hidden = true;
  $("#app-screen").hidden = false;
  $("#current-user").textContent = user.username;
  $("#users-open").hidden = user.role !== "admin";
  if (appStarted) return;
  appStarted = true;
  newClientId();
  try {
    setStatus(await api("/api/status"));
    await loadProfiles();
  } catch (error) {
    toast(error.message, true);
  }
  connectSocket();
}

function toast(message, error = false) {
  const item = document.createElement("div");
  item.className = `toast${error ? " toast-error" : ""}`;
  item.textContent = message;
  $("#toast-region").append(item);
  setTimeout(() => item.remove(), 4800);
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const body = await response.json().catch(() => ({}));
  if (response.status === 401 && !path.includes("/api/auth/login") && !path.includes("/api/auth/setup")) {
    showAuth("login");
  }
  const detail = Array.isArray(body.detail)
    ? body.detail.map((item) => item.msg.replace(/^Value error, /, "")).join("; ")
    : body.detail;
  if (!response.ok) throw new Error(detail || `Error HTTP ${response.status}`);
  return body;
}

function setStatus(next) {
  status = { ...status, ...next };
  subscriptions = status.subscriptions || [];
  const pill = $("#status-pill");
  const label = {
    connected: "Conectado",
    connecting: "Conectando",
    reconnecting: "Reconectando",
    error: "Error de conexión",
    disconnected: "Desconectado",
  }[status.state] || status.state;
  pill.className = `status-pill status-${status.state}`;
  pill.querySelector("span").textContent = label;
  $("#broker-address").textContent = status.host
    ? `${status.host}:${status.port}`
    : "Sin broker conectado";
  $("#stream-state").textContent = status.state === "connected" ? "RECIBIENDO" : label.toUpperCase();
  $("#sys-notice").hidden = !status.sys_restricted;
  $("#connection-error").textContent = status.last_error || "";
  $("#connection-error").hidden = !status.last_error;
  $("#subscription-count").textContent = status.subscriptions?.length || 0;
  renderSubscriptions(status.subscriptions || []);
  renderMetrics(status.metrics || {});
  $("#saved-connect").disabled = status.state === "connecting" || !$("#profile-select").value;
  $("#disconnect-button").disabled = !["connected", "connecting", "reconnecting"].includes(status.state);
}

function renderMetrics(metrics) {
  $("#metric-uptime").textContent = metrics.uptime || "—";
  $("#metric-clients").textContent = metrics["clients/connected"] || "—";
  $("#metric-received").textContent = metrics["messages/received"] || "—";
  $("#metric-sent").textContent = metrics["messages/sent"] || "—";
  $("#broker-version").textContent = `Versión: ${metrics.version || "—"}`;
}

function renderSubscriptions(items) {
  const target = $("#subscriptions");
  if (!items.length) {
    target.innerHTML = '<p class="empty-note">Conéctate y agrega un tópico para comenzar.</p>';
    return;
  }
  target.replaceChildren(...items.map(({ topic, qos }) => {
    const item = document.createElement("div");
    item.className = "subscription-item";
    const info = document.createElement("div");
    info.className = "subscription-info";
    const name = document.createElement("div");
    name.className = "subscription-topic";
    name.textContent = topic;
    const meta = document.createElement("div");
    meta.className = "subscription-meta";
    meta.textContent = `QoS ${qos} · ${topicCounts.get(topic) || 0} mensajes`;
    info.append(name, meta);
    const remove = document.createElement("button");
    remove.className = "remove-subscription";
    remove.type = "button";
    remove.setAttribute("aria-label", `Cancelar ${topic}`);
    remove.textContent = "×";
    remove.addEventListener("click", () => unsubscribe(topic));
    item.append(info, remove);
    return item;
  }));
}

function escapeHtml(text) {
  return text.replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

function prettyPayload(message) {
  let text = message.payload;
  if (message.is_json) {
    try { text = JSON.stringify(JSON.parse(text), null, 2); } catch { /* Keep original text. */ }
  }
  const safe = escapeHtml(text);
  if (!message.is_json) return safe;
  return safe.replace(
    /("(?:\\.|[^"\\])*"\s*:)|("(?:\\.|[^"\\])*")|(-?\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|\b(true|false|null)\b/g,
    (token) => {
      const className = token.startsWith('"') ? (/:\s*$/.test(token) ? "json-key" : "json-string")
        : /^(true|false|null)$/.test(token) ? "json-literal" : "json-number";
      return `<span class="${className}">${token}</span>`;
    },
  );
}

function renderMessages() {
  const target = $("#message-list");
  const previousScrollTop = target.scrollTop;
  const query = $("#message-filter").value.trim().toLowerCase();
  const filtered = messages.filter((message) =>
    `${message.topic} ${message.payload}`.toLowerCase().includes(query));
  target.replaceChildren();
  if (!filtered.length) {
    const empty = document.createElement("div");
    empty.className = "console-empty";
    empty.innerHTML = '<span class="empty-orbit">⌁</span><strong>Sin mensajes para mostrar</strong><p>Prueba otro filtro o espera nuevo tráfico.</p>';
    target.append(empty);
  } else {
    for (const message of filtered) {
      const row = document.createElement("article");
      row.className = "message-row";
      const time = document.createElement("time");
      time.className = "message-time";
      time.textContent = new Date(message.timestamp).toLocaleTimeString("es", {
        hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit",
        fractionalSecondDigits: 3,
      });
      const topic = document.createElement("div");
      topic.innerHTML = `<div class="message-topic">${escapeHtml(message.topic)}</div>`;
      const tags = document.createElement("div");
      tags.className = "message-tags";
      const qos = document.createElement("span");
      qos.className = "tag";
      qos.textContent = `QoS ${message.qos}`;
      tags.append(qos);
      if (message.retain) {
        const retained = document.createElement("span");
        retained.className = "tag tag-retained";
        retained.textContent = "RETAINED";
        tags.append(retained);
      }
      topic.append(tags);
      const payload = document.createElement("pre");
      payload.className = "message-payload";
      payload.innerHTML = prettyPayload(message);
      const copy = document.createElement("button");
      copy.className = "copy-button";
      copy.type = "button";
      copy.title = "Copiar payload";
      copy.setAttribute("aria-label", "Copiar payload");
      copy.textContent = "▢";
      copy.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(message.payload);
          toast("Payload copiado.");
        } catch {
          toast("No se pudo acceder al portapapeles.", true);
        }
      });
      row.append(time, topic, payload, copy);
      target.append(row);
    }
  }
  $("#message-count").textContent = messages.length;
  target.scrollTop = paused ? previousScrollTop : target.scrollHeight;
}

function receiveMessage(message) {
  messages.push(message);
  if (messages.length > MAX_MESSAGES) messages.shift();
  for (const { topic } of subscriptions) {
    if (topicMatches(topic, message.topic)) {
      topicCounts.set(topic, (topicCounts.get(topic) || 0) + 1);
    }
  }
  renderSubscriptions(subscriptions);
  renderMessages();
}

function topicMatches(filter, topic) {
  if (topic.startsWith("$") && !filter.startsWith("$")) return false;
  const pattern = filter.split("/");
  const levels = topic.split("/");
  for (let i = 0; i < pattern.length; i++) {
    if (pattern[i] === "#") return true;
    if (i >= levels.length || (pattern[i] !== "+" && pattern[i] !== levels[i])) return false;
  }
  return pattern.length === levels.length;
}

function connectSocket() {
  if (!authActive) return;
  const generation = ++socketGeneration;
  const scheme = location.protocol === "https:" ? "wss:" : "ws:";
  socket = new WebSocket(`${scheme}//${location.host}/ws/stream`);
  socket.addEventListener("open", () => {
    if (!authActive || generation !== socketGeneration) return;
    reconnectDelay = 1000;
    api("/api/status").then(setStatus).catch((error) => toast(error.message, true));
  });
  socket.addEventListener("message", (event) => {
    if (!authActive || generation !== socketGeneration) return;
    const item = JSON.parse(event.data);
    if (item.type === "mqtt_message") receiveMessage(item.data);
    if (item.type === "connection_status") setStatus(item.data);
    if (item.type === "sys_metric") {
      const prefix = "$SYS/broker/";
      if (item.data.topic.startsWith(prefix)) {
        status.metrics[item.data.topic.slice(prefix.length)] = item.data.value;
        renderMetrics(status.metrics);
      }
    }
    if (item.type === "error") {
      const code = item.data.code;
      toast(Number.isInteger(code) ? `${item.data.message} (CONNACK ${code})` : item.data.message, true);
    }
  });
  socket.addEventListener("close", (event) => {
    if (generation !== socketGeneration) return;
    if (event.code === 4401 && authActive) {
      showAuth("login");
      return;
    }
    if (!authActive) return;
    reconnectTimer = setTimeout(connectSocket, reconnectDelay);
    reconnectDelay = Math.min(reconnectDelay * 2, 15000);
  });
}

function newClientId() {
  const suffix = Math.random().toString(16).slice(2, 6);
  $("#client-id").value = `mosquitto-monitor-${suffix}`;
}

async function loadUsers() {
  const users = await api("/api/auth/users");
  const currentUser = $("#current-user").textContent;
  const list = $("#users-list");
  list.replaceChildren();
  for (const user of users) {
    const row = document.createElement("div");
    row.className = "user-row";
    const username = document.createElement("strong");
    username.textContent = user.username === currentUser ? `${user.username} (tú)` : user.username;
    const role = document.createElement("select");
    role.setAttribute("aria-label", `Rol de ${user.username}`);
    for (const [value, label] of [["user", "Usuario"], ["admin", "Administrador"]]) {
      const option = new Option(label, value);
      option.selected = user.role === value;
      role.add(option);
    }
    const actions = document.createElement("div");
    actions.className = "user-row-actions";
    const updateRole = document.createElement("button");
    updateRole.className = "button button-muted";
    updateRole.type = "button";
    updateRole.textContent = "Guardar rol";
    updateRole.addEventListener("click", async () => {
      try {
        await api(`/api/auth/users/${user.id}`, {
          method: "PATCH", body: JSON.stringify({ role: role.value }),
        });
        await loadUsers();
        toast("Rol actualizado.");
      } catch (error) { toast(error.message, true); }
    });
    const remove = document.createElement("button");
    remove.className = "button button-muted";
    remove.type = "button";
    remove.textContent = "Eliminar";
    remove.disabled = user.username === currentUser;
    remove.addEventListener("click", async () => {
      if (!confirm(`¿Eliminar la cuenta ${user.username}?`)) return;
      try {
        await api(`/api/auth/users/${user.id}`, { method: "DELETE" });
        await loadUsers();
        toast("Cuenta eliminada.");
      } catch (error) { toast(error.message, true); }
    });
    actions.append(updateRole, remove);
    const passwordRow = document.createElement("div");
    passwordRow.className = "user-password-row";
    const password = document.createElement("input");
    password.type = "password";
    password.minLength = 12;
    password.maxLength = 256;
    password.placeholder = "Nueva contraseña (mín. 12 caracteres)";
    password.autocomplete = "new-password";
    const reset = document.createElement("button");
    reset.className = "button button-muted";
    reset.type = "button";
    reset.textContent = "Restablecer contraseña";
    reset.addEventListener("click", async () => {
      if (password.value.length < 12) return toast("La contraseña debe tener al menos 12 caracteres.", true);
      try {
        await api(`/api/auth/users/${user.id}/password`, {
          method: "PUT", body: JSON.stringify({ password: password.value }),
        });
        password.value = "";
        toast("Contraseña restablecida; se cerraron las sesiones de esa cuenta.");
        if (user.username === currentUser) {
          appStarted = false;
          $("#users-dialog").close();
          showAuth("login");
        }
      } catch (error) { toast(error.message, true); }
    });
    passwordRow.append(password, reset);
    row.append(username, role, actions, passwordRow);
    list.append(row);
  }
}

async function loadProfiles() {
  profiles = await api("/api/profiles");
  const select = $("#profile-select");
  select.replaceChildren(new Option("Seleccionar perfil", ""));
  profiles.forEach((profile) => select.add(new Option(profile.name, profile.id)));
}

function connectionPayload() {
  return {
    host: $("#host").value.trim(),
    port: Number($("#port").value),
    username: $("#username").value.trim() || null,
    password: $("#password").value || null,
    client_id: $("#client-id").value.trim(),
    protocol_version: $("#protocol-version").value,
    subscribe_sys: $("#subscribe-sys").checked,
    use_tls: $("#use-tls").checked,
    tls_insecure: $("#tls-insecure").checked,
  };
}

function syncTlsOptions() {
  const insecure = $("#tls-insecure");
  insecure.disabled = !$("#use-tls").checked;
  if (insecure.disabled) insecure.checked = false;
}

$("#use-tls").addEventListener("change", syncTlsOptions);
syncTlsOptions();

async function connectToBroker(payload) {
  await api("/api/connect", { method: "POST", body: JSON.stringify(payload) });
  $("#password").value = "";
  setStatus(await api("/api/status"));
  toast("Intentando conectar con el broker…");
}

async function unsubscribe(topic) {
  try {
    await api("/api/unsubscribe", { method: "POST", body: JSON.stringify({ topic }) });
    topicCounts.delete(topic);
    toast(`Suscripción cancelada: ${topic}`);
  } catch (error) {
    toast(error.message, true);
  }
}

function connectionFeedback(message, error = false) {
  const feedback = $("#connection-feedback");
  feedback.textContent = message;
  feedback.classList.toggle("feedback-error", error);
  feedback.hidden = !message;
}

$("#connection-open").addEventListener("click", () => {
  if (!$("#client-id").value) newClientId();
  connectionFeedback("");
  $("#connection-dialog").showModal();
});
$("#dialog-close").addEventListener("click", () => $("#connection-dialog").close());
$("#connection-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  connectionFeedback("");
  try {
    await connectToBroker(connectionPayload());
    $("#connection-dialog").close();
  } catch (error) {
    connectionFeedback(error.message, true);
  }
});
$("#save-profile").addEventListener("click", async () => {
  const name = $("#profile-name").value.trim();
  if (!name) {
    connectionFeedback("Escribe un nombre para guardar el perfil.", true);
    $("#profile-name").focus();
    return;
  }
  if (!$("#connection-form").reportValidity()) {
    connectionFeedback("Completa los campos obligatorios y revisa el puerto.", true);
    return;
  }
  connectionFeedback("");
  try {
    const saved = await api("/api/profiles", {
      method: "POST",
      body: JSON.stringify({ ...connectionPayload(), name }),
    });
    await loadProfiles();
    $("#profile-select").value = String(saved.id);
    $("#saved-connect").disabled = status.state === "connecting";
    connectionFeedback("Perfil guardado. Usa «Conectar perfil» para reconectar con sus credenciales.");
  } catch (error) {
    connectionFeedback(error.message, true);
  }
});
$("#profile-select").addEventListener("change", () => {
  const profile = profiles.find((item) => String(item.id) === $("#profile-select").value);
  $("#saved-connect").disabled = !profile;
  if (!profile) return;
  $("#host").value = profile.host;
  $("#port").value = profile.port;
  $("#username").value = profile.username || "";
  $("#client-id").value = profile.client_id;
  $("#protocol-version").value = profile.protocol_version;
  $("#subscribe-sys").checked = profile.subscribe_sys;
  $("#use-tls").checked = profile.use_tls;
  $("#tls-insecure").checked = profile.tls_insecure;
  syncTlsOptions();
  $("#profile-name").value = profile.name;
  $("#password").value = "";
});
$("#disconnect-button").addEventListener("click", async () => {
  try {
    setStatus(await api("/api/disconnect", { method: "POST" }));
    toast("Conexión MQTT cerrada.");
  } catch (error) {
    toast(error.message, true);
  }
});
$("#saved-connect").addEventListener("click", async () => {
  const id = $("#profile-select").value;
  if (!id) return;
  try {
    await api(`/api/profiles/${id}/connect`, { method: "POST" });
    setStatus(await api("/api/status"));
    toast("Intentando conectar con el perfil guardado…");
  } catch (error) {
    toast(error.message, true);
  }
});
$("#subscribe-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const topic = $("#topic-input").value.trim();
  try {
    await api("/api/subscribe", {
      method: "POST",
      body: JSON.stringify({ topic, qos: Number($("#subscribe-qos").value) }),
    });
    $("#topic-input").value = "";
  } catch (error) {
    toast(error.message, true);
  }
});
$("#publish-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/publish", {
      method: "POST",
      body: JSON.stringify({
        topic: $("#publish-topic").value.trim(),
        payload: $("#publish-payload").value,
        qos: Number($("#publish-qos").value),
        retain: $("#publish-retain").checked,
      }),
    });
    toast("Mensaje publicado.");
  } catch (error) {
    toast(error.message, true);
  }
});
$("#pause-button").addEventListener("click", (event) => {
  paused = !paused;
  event.currentTarget.textContent = paused ? "Reanudar scroll" : "Pausar scroll";
  event.currentTarget.setAttribute("aria-pressed", String(paused));
  if (!paused) renderMessages();
});
$("#clear-button").addEventListener("click", () => {
  messages.length = 0;
  topicCounts.clear();
  renderSubscriptions(subscriptions);
  renderMessages();
});
$("#message-filter").addEventListener("input", renderMessages);

$("#auth-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const setup = $("#auth-eyebrow").textContent === "CONFIGURACIÓN INICIAL";
  const endpoint = setup ? "/api/auth/setup" : "/api/auth/login";
  try {
    const result = await api(endpoint, {
      method: "POST",
      body: JSON.stringify({
        username: $("#auth-username").value.trim(),
        password: $("#auth-password").value,
      }),
    });
    $("#auth-password").value = "";
    appStarted = false;
    await startApplication(result.user);
    if (setup) toast("Administrador creado. Ya puedes agregar cuentas desde Usuarios.");
  } catch (error) {
    toast(error.message, true);
  }
});
$("#logout-button").addEventListener("click", async () => {
  try {
    await api("/api/auth/logout", { method: "POST" });
    appStarted = false;
    showAuth("login");
  } catch (error) { toast(error.message, true); }
});
$("#users-open").addEventListener("click", async () => {
  try {
    await loadUsers();
    $("#users-dialog").showModal();
  } catch (error) { toast(error.message, true); }
});
$("#users-close").addEventListener("click", () => $("#users-dialog").close());
$("#user-create-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/auth/users", {
      method: "POST",
      body: JSON.stringify({
        username: $("#new-username").value.trim(),
        password: $("#new-password").value,
        role: $("#new-role").value,
      }),
    });
    $("#user-create-form").reset();
    await loadUsers();
    toast("Usuario creado.");
  } catch (error) { toast(error.message, true); }
});

api("/api/auth/setup-status")
  .then(({ setup_required }) => {
    if (setup_required) {
      showAuth("setup");
      return;
    }
    return api("/api/auth/me")
      .then(startApplication)
      .catch(() => showAuth("login"));
  })
  .catch((error) => {
    showAuth("login");
    toast(error.message, true);
  });
