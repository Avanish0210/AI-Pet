const sensitiveKeyParts = [
  "token", "auth", "authcode", "authorization", "password", "passwd", "secret", "secretkey", "session", "sessionid", "sessionkey", "credential",
  "apikey", "accesskey", "privatekey", "email", "oauthcode", "state",
  "signature", "sig", "jwt", "bearer", "nonce", "verifier",
];

export function normalizeDomain(value) {
  let host = String(value ?? "").trim().toLowerCase().replace(/\.$/, "");
  if (host.startsWith("www.")) host = host.slice(4);
  try {
    const unwrapped = host.replace(/^\[|\]$/g, "");
    const candidate = unwrapped.includes(":") ? `[${unwrapped}]` : unwrapped;
    return new URL(`http://${candidate}`).hostname.toLowerCase().replace(/^\[|\]$/g, "").replace(/\.$/, "");
  } catch {
    return "";
  }
}

export function sanitizeUrl(value) {
  if (typeof value !== "string" || value.length > 8192) return null;
  try {
    const url = new URL(value);
    if (!["http:", "https:"].includes(url.protocol) || !url.hostname) return null;
    url.username = "";
    url.password = "";
    for (const key of [...url.searchParams.keys()]) {
      const normalizedKey = key.toLowerCase().replace(/[^a-z0-9]/g, "");
      if (sensitiveKeyParts.some((part) => normalizedKey === part || normalizedKey.endsWith(part))) {
        url.searchParams.delete(key);
      }
    }
    url.hash = "";
    const domain = normalizeDomain(url.hostname);
    if (!domain) return null;
    return { url: url.toString().slice(0, 4096), domain };
  } catch {
    return null;
  }
}

export function isExcludedDomain(domain, excludedDomains = []) {
  const target = normalizeDomain(domain);
  return excludedDomains.some((candidate) => {
    const excluded = normalizeDomain(String(candidate).replace(/^\*\./, ""));
    return excluded && (target === excluded || target.endsWith(`.${excluded}`));
  });
}

export function buildSnapshot(tab, clientId, excludedDomains = []) {
  const base = { client_id: clientId, browser_name: "Chrome" };
  if (!tab) return { ...base, state: "unavailable", reason: "no_active_tab" };
  if (tab.incognito) return { ...base, state: "unavailable", reason: "private" };
  const safe = sanitizeUrl(tab.url);
  if (!safe) return { ...base, state: "unavailable", reason: "unsupported_page" };
  if (isExcludedDomain(safe.domain, excludedDomains)) {
    return { ...base, state: "excluded", reason: "excluded_domain" };
  }
  const title = String(tab.title ?? "").replace(/[\x00-\x1f\x7f]/g, "").replace(/\s+/g, " ").trim();
  return {
    ...base,
    state: "active",
    tab_id: Number.isInteger(tab.id) && tab.id >= 0 ? tab.id : null,
    url: safe.url,
    page_title: title.slice(0, 512),
  };
}
