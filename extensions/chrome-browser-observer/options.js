const enabled = document.getElementById("enabled");
const token = document.getElementById("token");
const excluded = document.getElementById("excluded");
const status = document.getElementById("status");

async function loadSettings() {
  const settings = await chrome.storage.local.get({
    enabled: false,
    authToken: "",
    excludedDomains: [],
  });
  enabled.checked = settings.enabled;
  token.value = settings.authToken;
  excluded.value = settings.excludedDomains.join("\n");
}

document.getElementById("save").addEventListener("click", async () => {
  const authToken = token.value.trim();
  if (enabled.checked && authToken.length < 32) {
    status.textContent = "Enter the backend token (at least 32 characters) before enabling.";
    return;
  }
  const excludedDomains = excluded.value
    .split(/[\r\n,]+/)
    .map((value) => value.trim().toLowerCase())
    .filter(Boolean);
  await chrome.storage.local.set({ enabled: enabled.checked, authToken, excludedDomains });
  chrome.runtime.sendMessage({ type: "focuspaw-settings-updated" });
  status.textContent = "Settings saved.";
});

void loadSettings();
