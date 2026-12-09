import test from "node:test";
import assert from "node:assert/strict";
import { buildSnapshot, isExcludedDomain, normalizeDomain, sanitizeUrl } from "./privacy.js";

test("sanitizeUrl removes credentials, fragments, and sensitive query values", () => {
  const safe = sanitizeUrl(
    "https://user:pass@www.Example.com/path?keep=hello&access_token=secret&api_key=x#private",
  );
  assert.deepEqual(safe, {
    url: "https://www.example.com/path?keep=hello",
    domain: "example.com",
  });
  assert.equal(safe.url.includes("secret"), false);
  assert.equal(safe.url.includes("private"), false);
});

test("normalizes domains and matches excluded subdomains", () => {
  assert.equal(normalizeDomain("WWW.Example.COM."), "example.com");
  assert.equal(isExcludedDomain("mail.private.example.com", ["example.com"]), true);
  assert.equal(isExcludedDomain("example.net", ["example.com"]), false);
});

test("snapshot includes only active tab metadata and filters excluded sites", () => {
  const active = buildSnapshot(
    { id: 4, url: "https://news.example.org/story?session_id=private", title: "Headline", incognito: false },
    "client-id",
  );
  assert.equal(active.browser_name, "Chrome");
  assert.equal(active.tab_id, 4);
  assert.equal(active.url, "https://news.example.org/story");
  assert.equal(active.page_title, "Headline");

  const excluded = buildSnapshot(
    { id: 5, url: "https://private.example.org/secret", title: "Private title", incognito: false },
    "client-id",
    ["example.org"],
  );
  assert.deepEqual(excluded, {
    client_id: "client-id",
    browser_name: "Chrome",
    state: "excluded",
    reason: "excluded_domain",
  });
});

test("private, unsupported, and empty tabs emit no URL or title", () => {
  for (const [tab, reason] of [
    [{ id: 2, url: "https://private.example", title: "Private", incognito: true }, "private"],
    [{ id: 3, url: "chrome://settings", title: "Settings", incognito: false }, "unsupported_page"],
    [null, "no_active_tab"],
  ]) {
    const result = buildSnapshot(tab, "client-id");
    assert.equal(result.state, "unavailable");
    assert.equal(result.reason, reason);
    assert.equal("url" in result, false);
    assert.equal("page_title" in result, false);
  }
});
