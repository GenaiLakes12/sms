"use strict";

const form = document.getElementById("send-form");
const fields = form.elements;
const sendButton = document.getElementById("send");
const errorBox = document.getElementById("error");
const results = document.getElementById("results");
const hint = document.getElementById("hint");
const counter = document.getElementById("counter");

const FINAL_STATUSES = new Set(["delivered", "read", "failed"]);
const POLL_EVERY_MS = 3000;
const POLL_ROUNDS = 40; // about 2 minutes

let rows = new Map(); // message id -> { status, detail } elements
let pollGeneration = 0;

// The key is kept only for this browser tab.
fields.apiKey.value = sessionStorage.getItem("apiKey") || "";

fields.message.addEventListener("input", () => {
  counter.textContent = `${fields.message.value.length} characters`;
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  showError("");
  const payload = buildPayload();
  if (!payload) return;

  const apiKey = fields.apiKey.value.trim();
  sessionStorage.setItem("apiKey", apiKey);
  sendButton.disabled = true;
  sendButton.textContent = "Sending…";
  try {
    const response = await fetch("/api/v1/messages", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-API-Key": apiKey,
        "Idempotency-Key": newId(), // a double click can never send twice
      },
      body: JSON.stringify(payload),
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      showError(describeError(response.status, data));
      return;
    }
    showResults(data.messages);
    pollStatuses(data.messages.map((message) => message.id), apiKey);
  } catch (err) {
    showError(`Could not reach the server: ${err.message}`);
  } finally {
    sendButton.disabled = false;
    sendButton.textContent = "Send";
  }
});

function buildPayload() {
  // Split on commas, semicolons and new lines only: "+91 98765 43210" contains spaces.
  const to = fields.phone.value.split(/[,;\n]+/).map((n) => n.trim()).filter(Boolean);
  const channels = Array.from(form.querySelectorAll('input[name="channel"]:checked'), (box) => box.value);
  if (to.length === 0) return fail("Enter a phone number.");
  if (channels.length === 0) return fail("Choose SMS, WhatsApp, or both.");
  if (!fields.apiKey.value.trim()) return fail("Enter the API key.");

  const payload = { to, channels };
  const text = fields.message.value.trim();
  if (text) payload.text = text;

  const dltTemplateId = fields.dltTemplateId.value.trim();
  if (dltTemplateId && channels.includes("sms")) payload.sms_dlt_template_id = dltTemplateId;

  const templateName = fields.waTemplate.value.trim();
  if (templateName && channels.includes("whatsapp")) {
    payload.whatsapp_template = {
      name: templateName,
      body_parameters: fields.waValues.value.split(",").map((v) => v.trim()).filter(Boolean),
    };
  }
  return payload;
}

function showResults(messages) {
  rows = new Map();
  results.replaceChildren();
  for (const message of messages) {
    const item = document.createElement("li");
    const label = document.createElement("span");
    label.textContent = `${message.channel === "sms" ? "SMS" : "WhatsApp"} to ${message.to}`;
    const status = document.createElement("span");
    const detail = document.createElement("span");
    detail.className = "detail";
    item.append(label, status, detail);
    results.append(item);
    rows.set(message.id, { status, detail });
    updateRow(message);
  }
  hint.hidden = messages.length === 0;
}

function updateRow(message) {
  const row = rows.get(message.id);
  if (!row) return;
  row.status.textContent = message.status;
  row.status.className = `status status-${message.status}`;
  row.detail.textContent = message.status === "failed" && message.last_error ? message.last_error : "";
}

async function pollStatuses(ids, apiKey) {
  const generation = ++pollGeneration;
  let pending = ids;
  for (let round = 0; round < POLL_ROUNDS && pending.length > 0; round++) {
    await new Promise((resolve) => setTimeout(resolve, POLL_EVERY_MS));
    if (generation !== pollGeneration) return; // a newer send replaced the list
    const latest = await Promise.all(pending.map((id) => fetchMessage(id, apiKey)));
    latest.forEach((message) => message && updateRow(message));
    pending = pending.filter((_, i) => !latest[i] || !FINAL_STATUSES.has(latest[i].status));
  }
}

async function fetchMessage(id, apiKey) {
  try {
    const response = await fetch(`/api/v1/messages/${encodeURIComponent(id)}`, { headers: { "X-API-Key": apiKey } });
    return response.ok ? await response.json() : null;
  } catch {
    return null;
  }
}

function describeError(status, data) {
  if (status === 401) return "Wrong or missing API key.";
  const detail = data && data.detail;
  if (Array.isArray(detail)) {
    return detail.map((item) => String(item.msg || "").replace(/^Value error, /, "")).join("\n");
  }
  if (typeof detail === "string") return detail;
  return `Sending failed (HTTP ${status}).`;
}

function showError(message) {
  errorBox.textContent = message;
  errorBox.hidden = !message;
}

function fail(message) {
  showError(message);
  return null;
}

function newId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  // crypto.randomUUID needs HTTPS; this fallback also works over plain HTTP.
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
}
