"use strict";
const TEXT = {
  en: { rooms: "Rooms", alarms: "Alarms", log: "Log", settings: "Settings", refresh: "Refresh", ok: "In range", alarm: "Out of range",
    stale: "No current reading", never: "Never reported", now: "just now", min: n => `${n} min ago`, hours: n => `${n} h ago`,
    live: t => `Live, updated ${t}`, wait: "Loading", notLive: t => `Not live. Last data: ${t}`, none: "none", pending: n => `${n} waiting`,
    loading: "Loading...", error: "The data could not be loaded.", retry: "Try again", noRooms: "There are no rooms yet.",
    noAlarms: "There are no alarms.", range: "Allowed", recent: "Recent readings", noReadings: "No readings yet.", ack: "Acknowledge",
    acked: n => `Acknowledged by ${n || "somebody"}`, ackError: "Not acknowledged: the server did not confirm. Try again.",
    room: "Room", choose: "Choose a room", temp: "Temperature in °C", note: "Note", send: "Save reading", sent: "Reading sent.",
    queued: "No connection. The reading is kept on this phone and is sent later.", rejected: "The server refused this reading:",
    edit: "Correct it", language: "Language", name: "Your name", missing: "This room was not found.",
    required: "Fill this in.", not_a_number: "Type a number, for example -18.5.", out_of_range: "Must be between -60 and 60.",
    too_long: "At most 500 characters.", unknown_room: "This room does not exist." },
  tr: { rooms: "Odalar", alarms: "Alarmlar", log: "Kayıt", settings: "Ayarlar", refresh: "Yenile", ok: "Aralıkta", alarm: "Aralık dışında",
    stale: "Güncel ölçüm yok", never: "Hiç ölçüm gelmedi", now: "şimdi", min: n => `${n} dk önce`, hours: n => `${n} sa önce`,
    live: t => `Canlı, güncelleme ${t}`, wait: "Yükleniyor", notLive: t => `Canlı değil. Son veri: ${t}`, none: "yok", pending: n => `${n} bekliyor`,
    loading: "Yükleniyor...", error: "Veriler yüklenemedi.", retry: "Tekrar dene", noRooms: "Henüz oda yok.",
    noAlarms: "Alarm yok.", range: "İzin verilen", recent: "Son ölçümler", noReadings: "Henüz ölçüm yok.", ack: "Üstlen",
    acked: n => `Üstlenen: ${n || "biri"}`, ackError: "Üstlenilmedi: sunucu onaylamadı. Tekrar deneyin.",
    room: "Oda", choose: "Oda seçin", temp: "Sıcaklık (°C)", note: "Not", send: "Ölçümü kaydet", sent: "Ölçüm gönderildi.",
    queued: "Bağlantı yok. Ölçüm bu telefonda saklandı, sonra gönderilecek.", rejected: "Sunucu bu ölçümü reddetti:",
    edit: "Düzelt", language: "Dil", name: "Adınız", missing: "Bu oda bulunamadı.",
    required: "Bu alanı doldurun.", not_a_number: "Bir sayı yazın, örneğin -18,5.", out_of_range: "-60 ile 60 arasında olmalı.",
    too_long: "En fazla 500 karakter.", unknown_room: "Bu oda yok." },
};
const CURRENT_MS = 15 * 60e3, POLL_MS = 10e3, TIMEOUT_MS = 8e3;

const store = {
  get(key, fallback) { try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; } },
  set(key, value) { localStorage.setItem(key, JSON.stringify(value)); },
};
let lang = store.get("lang", (navigator.language || "").startsWith("tr") ? "tr" : "en");
let queue = store.get("queue", []);
let cache = store.get("cache", {});             // path -> {data, offset}: the last good answer of each load
const ackErrors = new Set();
let view = 0, live = null, flushing = null;

const t = (key, ...args) => { const v = TEXT[lang][key]; return typeof v === "function" ? v(...args) : v; };
const $ = id => document.querySelector(`[data-testid="${id}"]`);
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) if (v !== undefined) k.startsWith("on") ? node.addEventListener(k.slice(2), v) : node.setAttribute(k, v);
  node.append(...children.filter(c => c !== undefined));
  return node;
}
const number = v => v.toLocaleString(lang, { minimumFractionDigits: 1, maximumFractionDigits: 1 }).replace("−", "-");
const degrees = v => v === null ? "– °C" : `${number(v)} °C`;
const clock = ms => new Date(ms).toLocaleTimeString(lang, { hour: "2-digit", minute: "2-digit" });

/* Time comes from the server: `offset` is server time minus this phone's clock when the answer arrived. */
const ageOf = (at, offset) => Date.now() + offset - Date.parse(at);
function stateOf(room, offset) {
  if (room.temp_c === null || !room.reading_at || !(ageOf(room.reading_at, offset) <= CURRENT_MS)) return "stale";
  return room.temp_c < room.min_c || room.temp_c > room.max_c ? "alarm" : "ok";
}
function ageText(at, offset) {
  if (!at) return t("never");
  const minutes = Math.max(0, Math.floor(ageOf(at, offset) / 60e3));
  return minutes < 1 ? t("now") : minutes < 120 ? t("min", minutes) : t("hours", Math.floor(minutes / 60));
}

async function request(path, body) {
  const abort = new AbortController(), timer = setTimeout(() => abort.abort(), TIMEOUT_MS);
  try {
    const answer = await fetch(path, { signal: abort.signal, cache: "no-store",
      ...(body && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }) });
    return { status: answer.status, data: await answer.json() };
  } catch { return { status: 0 }; } finally { clearTimeout(timer); }
}

function route() {
  const [, name = "rooms", id] = location.hash.split("/");
  if (name === "rooms" && id) { try { return { name: "room", path: `/api/rooms/${encodeURIComponent(decodeURIComponent(id))}` }; } catch { /* bad link */ } }
  if (name === "alarms") return { name, path: "/api/alarms" };
  if (name === "log") return { name, path: "/api/rooms" };
  return name === "settings" ? { name, path: "/api/rooms" } : { name: "rooms", path: "/api/rooms" };
}

async function load() {
  const mine = view, { path } = route();
  flush();
  const { status, data } = await request(path);
  if (mine !== view) return;                     // the person has moved on: this answer belongs to another screen
  if (status === 200) {
    cache[path] = { data, offset: Date.parse(data.server_time) - Date.now(), at: Date.now() };
    store.set("cache", cache);
  }
  live = status === 200 || status === 404;
  paint(status);
}

function paint(status) {
  const { name, path } = route(), hit = cache[path];
  $("conn-banner").hidden = live !== false;
  $("conn-banner").textContent = t("notLive", hit ? clock(hit.at) : t("none"));
  document.getElementById("live").hidden = live === false;
  document.getElementById("live").textContent = live && hit ? t("live", clock(hit.at)) : t("wait");
  $("pending-count").hidden = !queue.length;
  $("pending-count").textContent = t("pending", queue.length);
  if (name === "settings") return;
  if (name === "log") { fillRooms(hit); paintRejected(); return; }
  const box = document.getElementById("data"), focused = document.activeElement?.dataset?.key;
  if (status === 404) box.replaceChildren(el("p", {}, t("missing")));
  else if (!hit) box.replaceChildren(status === undefined ? el("p", { "data-testid": "loading", role: "status" }, t("loading"))
    : el("div", { "data-testid": "error-state", role: "alert" }, el("p", {}, t("error")),
      el("button", { type: "button", "data-testid": "retry", onclick: () => { box.replaceChildren(el("p", { "data-testid": "loading" }, t("loading"))); load(); } }, t("retry"))));
  else box.replaceChildren(...SCREENS[name](hit));
  if (focused) box.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus();
}

const facts = (room, offset) => [
  el("b", { "data-testid": "room-name" }, room.name), el("span", {}, room.site),
  el("span", { "data-testid": "room-temp", class: "temp" }, degrees(room.temp_c)),
  el("span", { "data-testid": "room-status" }, t(stateOf(room, offset))),
  el("span", { "data-testid": "room-age" }, ageText(room.reading_at, offset))];

const SCREENS = {
  rooms({ data, offset }) {
    if (!data.rooms.length) return [el("p", { "data-testid": "empty-state" }, t("noRooms"))];
    return [el("ul", { class: "cards" }, ...data.rooms.map(room => el("li", {}, el("a", { class: "card", href: `#/rooms/${encodeURIComponent(room.id)}`,
      "data-key": room.id, "data-testid": "room-card", "data-room-id": room.id, "data-state": stateOf(room, offset) }, ...facts(room, offset)))))];
  },
  room({ data: { room, readings }, offset }) {
    return [el("section", { class: "card", "data-testid": "room-detail", "data-room-id": room.id, "data-state": stateOf(room, offset) },
      ...facts(room, offset), el("p", {}, `${t("range")}: ${number(room.min_c)} – ${number(room.max_c)} °C`),
      el("h2", {}, t("recent")), readings.length ? el("ul", {}, ...readings.map(r => el("li", { "data-testid": "reading-row" },
        `${degrees(r.temp_c)}, ${ageText(r.at, offset)}`))) : el("p", {}, t("noReadings")))];
  },
  alarms({ data, offset }) {
    if (!data.alarms.length) return [el("p", { "data-testid": "empty-state" }, t("noAlarms"))];
    const rows = [...data.alarms].sort((a, b) => Date.parse(b.raised_at) - Date.parse(a.raised_at));
    return [el("ul", {}, ...rows.map(a => el("li", { class: "card", "data-testid": "alarm-row", "data-alarm-id": a.id, "data-acked": String(!!a.acked_at) },
      el("b", {}, a.room_name), el("span", {}, a.message), el("span", {}, ageText(a.raised_at, offset)),
      a.acked_at ? el("span", {}, t("acked", a.acked_by)) : el("button", { type: "button", "data-testid": "ack-button", "data-key": a.id,
        "aria-label": `${t("ack")}: ${a.room_name}, ${a.message}`, onclick: () => acknowledge(a.id) }, t("ack")),
      ackErrors.has(a.id) && !a.acked_at ? el("p", { class: "err", role: "alert", "data-testid": "ack-error" }, t("ackError")) : undefined)))];
  },
};

async function acknowledge(id) {
  const { status, data } = await request(`/api/alarms/${encodeURIComponent(id)}/ack`, { by: store.get("name", "") });
  const hit = cache["/api/alarms"];
  if (status === 200) { ackErrors.delete(id); hit.data.alarms = hit.data.alarms.map(a => a.id === id ? data : a); store.set("cache", cache); }
  else ackErrors.add(id);
  if (route().name === "alarms") paint();
}

/* Readings: every accepted form goes to the stored queue first, and leaves it only when the server has it. */
function saveQueue() { store.set("queue", queue); if (document.getElementById("main").childElementCount) paint(); }
function flush() {
  flushing ??= (async () => {
    for (const item of queue.filter(q => !q.errors)) {
      const { status, data } = await request("/api/readings", item);
      if (status === 200 || status === 201) queue = queue.filter(q => q !== item);
      else if (status === 422) item.errors = data.errors;
      else break;
      saveQueue();
    }
  })().finally(() => { flushing = null; });
  return flushing;
}
const FIELDS = { room_id: "log-room", temp_c: "log-temp", note: "log-note" };
function showErrors(errors) {
  for (const [field, id] of Object.entries(FIELDS)) {
    document.getElementById(`${id}-error`)?.remove();
    const input = $(id);
    input.removeAttribute("aria-invalid"); input.removeAttribute("aria-describedby");
    if (!errors[field]) continue;
    input.setAttribute("aria-invalid", "true"); input.setAttribute("aria-describedby", `${id}-error`);
    input.closest("label").after(el("p", { class: "err", id: `${id}-error`, "data-testid": "field-error" }, t(errors[field]) || errors[field]));
  }
  const first = Object.keys(FIELDS).find(f => errors[f]);
  if (first) $(FIELDS[first]).focus();
}
const saveDraft = () => store.set("draft", { room: $("log-room").value, temp: $("log-temp").value, note: $("log-note").value });
function fillForm({ room = "", temp = "", note = "" }) {
  $("log-room").dataset.want = room; $("log-room").value = room; $("log-temp").value = temp; $("log-note").value = note;
}
function takeBack(item) {
  queue = queue.filter(q => q !== item); 
  fillForm({ room: item.room_id, temp: String(item.temp_c).replace(".", lang === "tr" ? "," : "."), note: item.note });
  saveDraft(); saveQueue(); showErrors(item.errors);
}
async function submit(event) {
  event.preventDefault();
  const raw = $("log-temp").value.trim().replace("−", "-"), temp = Number(raw.replace(",", ".")), errors = {};
  if (!$("log-room").value) errors.room_id = "required";
  if (!raw) errors.temp_c = "required";
  else if (!/^[+-]?\d+([.,]\d+)?$/.test(raw)) errors.temp_c = "not_a_number";
  else if (temp < -60 || temp > 60) errors.temp_c = "out_of_range";
  showErrors(errors);
  if (Object.keys(errors).length) return;
  const hit = cache["/api/rooms"], button = $("log-submit"), status = $("log-status");
  const item = { client_id: crypto.randomUUID(), room_id: $("log-room").value, temp_c: temp, note: $("log-note").value,
    taken_at: new Date(Date.now() + (hit?.offset ?? 0)).toISOString() };
  button.disabled = true;
  queue.push(item); fillForm({}); saveDraft(); saveQueue();
  await flushing; await flush();
  button.disabled = false;
  if (item.errors && document.contains(button)) { status.textContent = ""; takeBack(item); }
  else status.textContent = t(queue.includes(item) ? "queued" : "sent");
}
function fillRooms(hit) {
  const select = $("log-room"), rooms = hit?.data.rooms ?? [], want = select.value || select.dataset.want || "";
  const key = JSON.stringify([lang, rooms.map(r => [r.id, r.name])]);
  if (select.dataset.key === key) return;
  select.dataset.key = key;
  select.replaceChildren(el("option", { value: "" }, t("choose")), ...rooms.map(r => el("option", { value: r.id }, `${r.name}, ${r.site}`)));
  select.value = want;
  if (select.selectedIndex < 0) select.value = "";
}
function paintRejected() {
  document.getElementById("rejected").replaceChildren(...queue.filter(q => q.errors).map(q => el("div", { class: "card" },
    el("p", { class: "err" }, t("rejected")), el("p", {}, `${degrees(q.temp_c)} ${q.note}`),
    el("button", { type: "button", onclick: () => takeBack(q) }, t("edit")))));
}

const FORMS = {
  log() {
    const field = (label, input) => el("label", {}, label, input);
    const form = el("form", { "data-testid": "log-form", novalidate: "", onsubmit: submit, oninput: saveDraft, onchange: saveDraft },
      field(t("room"), el("select", { "data-testid": "log-room" })),
      field(t("temp"), el("input", { "data-testid": "log-temp", type: "text", autocomplete: "off", maxlength: "12" })),
      field(t("note"), el("textarea", { "data-testid": "log-note", rows: "3", maxlength: "500" })),
      el("button", { type: "submit", "data-testid": "log-submit" }, t("send")));
    return [form, el("p", { "data-testid": "log-status", role: "status" }), el("div", { id: "rejected" })];
  },
  settings() {
    const select = el("select", { "data-testid": "set-lang", onchange: e => { lang = e.target.value; store.set("lang", lang); show(); $("set-lang").focus(); } },
      el("option", { value: "en" }, "English"), el("option", { value: "tr" }, "Türkçe"));
    select.value = lang;
    const name = el("input", { "data-testid": "set-name", autocomplete: "name", maxlength: "60", oninput: e => store.set("name", e.target.value) });
    name.value = store.get("name", "");
    return [el("form", { onsubmit: e => e.preventDefault() }, el("label", {}, t("language"), select), el("label", {}, t("name"), name))];
  },
};

function show() {
  view++; live = null;
  const { name } = route(), top = name === "room" ? "rooms" : name;
  document.documentElement.lang = lang;
  for (const node of document.querySelectorAll("[data-t]")) node.textContent = t(node.dataset.t);
  for (const link of document.querySelectorAll("nav a")) link.dataset.testid === `nav-${top}` ? link.setAttribute("aria-current", "page") : link.removeAttribute("aria-current");
  document.getElementById("main").replaceChildren(el("h1", {}, t(top)), ...(FORMS[name] ? FORMS[name]() : [el("div", { id: "data" })]));
  if (name === "log") fillForm(store.get("draft", {}));
  paint();
  load();
}

addEventListener("hashchange", () => { show(); scrollTo(0, 0); document.getElementById("main").focus(); });
addEventListener("online", load);
document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
$("refresh").addEventListener("click", load);
setInterval(load, POLL_MS);
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");
show();
