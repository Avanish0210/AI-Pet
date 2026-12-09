import { buildSnapshot } from "./privacy.js";

const API_ENDPOINT = "http://127.0.0.1:8000/api/browser-observation/events";
const HEARTBEAT_ALARM = "focuspaw-browser-heartbeat";

async function getSettings() {
  return chrome.storage.local.get({
    enabled: false,
    authToken: "",
    excludedDomains: [],
    clientId: "",
  });
}

async function ensureClientId() {
  const settings = await getSettings();
  if (settings.clientId) return settings.clientId;
  const clientId = crypto.randomUUID();
  await chrome.storage.local.set({ clientId });
  return clientId;
}

async function postSnapshot(payload, settings, { allowDisabled = false } = {}) {
  if ((!settings.enabled && !allowDisabled) || !settings.authToken) return;
  try {
    const response = await fetch(API_ENDPOINT, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${settings.authToken}`,
      },
      body: JSON.stringify(payload),
      cache: "no-store",
    });
    if (!response.ok) {
      console.warn(`FocusPaw browser observer request failed (HTTP ${response.status}).`);
    }
  } catch (error) {
    const errorName = error instanceof Error ? error.name : "NetworkError";
    console.warn(
      `FocusPaw browser observer is unavailable (${errorName}); snapshot was not queued.`,
    );
  }
}

async function sendUnavailable(reason = "no_active_tab", allowDisabled = false) {
  const settings = await getSettings();
  if (!settings.enabled && !allowDisabled) return;
  const payload = {
    client_id: await ensureClientId(),
    browser_name: "Chrome",
    state: "unavailable",
    reason,
  };
  await postSnapshot(payload, settings, { allowDisabled });
}

async function captureActiveTab({ allowDisabled = false } = {}) {
  const settings = await getSettings();
  if (!settings.enabled && !allowDisabled) return;
  try {
    const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
    const tab = tabs[0] ?? null;
    const snapshot = buildSnapshot(tab, await ensureClientId(), settings.excludedDomains);
    await postSnapshot(snapshot, settings, { allowDisabled });
  } catch {
    await sendUnavailable("no_active_tab", allowDisabled);
  }
}

chrome.runtime.onInstalled.addListener(async () => {
  const current = await chrome.storage.local.get("enabled");
  if (typeof current.enabled !== "boolean") await chrome.storage.local.set({ enabled: false });
  chrome.alarms.create(HEARTBEAT_ALARM, { periodInMinutes: 1 });
});

chrome.runtime.onStartup.addListener(() => {
  chrome.alarms.create(HEARTBEAT_ALARM, { periodInMinutes: 1 });
  void captureActiveTab();
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === HEARTBEAT_ALARM) void captureActiveTab();
});

chrome.tabs.onActivated.addListener(() => void captureActiveTab());
chrome.tabs.onUpdated.addListener((_tabId, changeInfo, tab) => {
  if (tab.active && (changeInfo.status === "complete" || changeInfo.url || changeInfo.title)) {
    void captureActiveTab();
  }
});
chrome.tabs.onRemoved.addListener(() => void captureActiveTab());
chrome.windows.onFocusChanged.addListener((windowId) => {
  if (windowId === chrome.windows.WINDOW_ID_NONE) void sendUnavailable();
  else void captureActiveTab();
});

chrome.runtime.onMessage.addListener((message) => {
  if (message?.type === "focuspaw-settings-updated") {
    void (async () => {
      const settings = await getSettings();
      if (settings.enabled) await captureActiveTab();
      else await sendUnavailable("no_active_tab", true);
    })();
  }
});
