"use strict";
/* Proxy settings for Trackport.
 *
 * All external traffic in Trackport flows through Transfer.webFetch() to the
 * local C server, which fetches with system curl. The proxy settings below
 * are attached to every local-server request as X-Proxy-* headers, so the
 * server can apply them to every curl invocation (catalog lookups, audio
 * downloads and the proxy test). A grep of this app confirms webFetch is
 * the only network call in the app layer, so there is no request that can
 * bypass the proxy while it is enabled.
 *
 * Settings persist in localStorage under proxyEnabled, proxyUrl,
 * proxyUsername and proxyPassword. The proxy is off by default. The
 * optional second proxy (proxySecondEnabled, proxySecondUrl,
 * proxySecondUsername, proxySecondPassword) is also off by default and is
 * tried only after the first proxy fails.
 *
 * An optional YouTube cookies file is also handled here. It is off by default
 * and never saved: the file text goes to the local server once, stays in page
 * memory and in the server session only, and is deleted on clear or session end.
 */
const Proxy = (() => {
  const KEYS = {
    enabled: "proxyEnabled",
    url: "proxyUrl",
    username: "proxyUsername",
    password: "proxyPassword",
    secondEnabled: "proxySecondEnabled",
    secondUrl: "proxySecondUrl",
    secondUsername: "proxySecondUsername",
    secondPassword: "proxySecondPassword",
    backup: "proxyBackup",
    categories: "localProxyCategories",
    blockedDomains: "localProxyBlockedDomains"
  };
  const SCHEMES = ["http:", "https:", "socks5:", "socks5h:"];
  const FILTER_CATEGORIES = ["catalog", "youtube", "audio"];
  const LOCAL_FILTERS_AVAILABLE = !!window.TrackportAndroid;
  const DOMAIN_PATTERN =
    /^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$/;

  function load() {
    const out = {
      enabled: false,
      url: "",
      username: "",
      password: "",
      secondEnabled: false,
      secondUrl: "",
      secondUsername: "",
      secondPassword: "",
      backup: false,
      categories: FILTER_CATEGORIES.slice(),
      blockedDomains: ""
    };
    try {
      out.enabled = localStorage.getItem(KEYS.enabled) === "1";
      out.url = localStorage.getItem(KEYS.url) || "";
      out.username = localStorage.getItem(KEYS.username) || "";
      out.password = localStorage.getItem(KEYS.password) || "";
      out.secondEnabled = localStorage.getItem(KEYS.secondEnabled) === "1";
      out.secondUrl = localStorage.getItem(KEYS.secondUrl) || "";
      out.secondUsername = localStorage.getItem(KEYS.secondUsername) || "";
      out.secondPassword = localStorage.getItem(KEYS.secondPassword) || "";
      out.backup = localStorage.getItem(KEYS.backup) === "1";
      const categories = localStorage.getItem(KEYS.categories);
      if (categories !== null) out.categories = categories ? categories.split(",") : [];
      out.blockedDomains = localStorage.getItem(KEYS.blockedDomains) || "";
    } catch {
      /* Storage unavailable (private mode, blocked cookies): settings live
         only for this session and stay at their defaults. */
    }
    /* Self-heal stored values that would otherwise make every request fail:
       an enabled proxy needs a valid URL, categories must be known, blocked
       domains must be valid rules, and credentials must be header-safe. */
    if (out.enabled && !validUrl(out.url)) out.enabled = false;
    if (out.secondEnabled && !validUrl(out.secondUrl)) out.secondEnabled = false;
    if (!validCredentials(out.username, out.password)) {
      out.username = "";
      out.password = "";
    }
    if (!validCredentials(out.secondUsername, out.secondPassword)) {
      out.secondUsername = "";
      out.secondPassword = "";
    }
    if (out.categories.some(category => !FILTER_CATEGORIES.includes(category)) ||
        new Set(out.categories).size !== out.categories.length) {
      out.categories = FILTER_CATEGORIES.slice();
    }
    if (!parseBlockedDomains(out.blockedDomains).valid) out.blockedDomains = "";
    return out;
  }

  let current = load();

  /* YouTube cookies: sign-in data for yt-dlp. Off by default. */
  const COOKIES_LIMIT = 256 * 1024;
  let cookies = { on: false, name: "" };

  function save(patch) {
    current = { ...current, ...patch };
    try {
      localStorage.setItem(KEYS.enabled, current.enabled ? "1" : "0");
      localStorage.setItem(KEYS.url, current.url);
      localStorage.setItem(KEYS.username, current.username);
      localStorage.setItem(KEYS.password, current.password);
      localStorage.setItem(KEYS.secondEnabled, current.secondEnabled ? "1" : "0");
      localStorage.setItem(KEYS.secondUrl, current.secondUrl);
      localStorage.setItem(KEYS.secondUsername, current.secondUsername);
      localStorage.setItem(KEYS.secondPassword, current.secondPassword);
      localStorage.setItem(KEYS.backup, current.backup ? "1" : "0");
      localStorage.setItem(KEYS.categories, current.categories.join(","));
      localStorage.setItem(KEYS.blockedDomains, current.blockedDomains);
    } catch {
      /* See load(): keep the in-memory values if storage is unavailable. */
    }
    return current;
  }

  /* A proxy URL is a bare scheme + authority: no embedded credentials, no
     path/query/fragment. Credentials go in the Username/Password fields. */
  function validUrl(u) {
    if (!u || typeof u !== "string") return false;
    let parsed;
    try {
      parsed = new URL(u);
    } catch {
      return false;
    }
    if (!SCHEMES.includes(parsed.protocol)) return false;
    if (parsed.username || parsed.password || parsed.search || parsed.hash || !parsed.hostname) return false;
    /* Non-special schemes (socks5:) parse with an empty pathname; http(s)
       parse with "/". Anything else is a path, which is not allowed. */
    if (parsed.pathname !== "" && parsed.pathname !== "/") return false;
    return true;
  }

  /* Credentials travel in HTTP headers to the loopback server and in a curl
     command line on Windows, so they must not contain whitespace, quotes,
     backslashes or control characters. */
  function validCredentials(user, pass) {
    return !/[^\x21-\x7e]/.test(user || "") && !/[^\x21-\x7e]/.test(pass || "") &&
      !/["\\:]/.test(user || "") && !/["\\]/.test(pass || "");
  }

  function parseBlockedDomains(value) {
    if (typeof value !== "string" || value.length > 2048) {
      return { valid: false, domains: [], error: "Use up to 2 KiB of domain rules." };
    }
    const entries = value.split(/[,\n]/).map(domain => domain.trim().toLowerCase().replace(/\.$/, ""))
      .filter(Boolean);
    if (entries.length > 50) {
      return { valid: false, domains: [], error: "Enter no more than 50 blocked domains." };
    }
    if (entries.some(domain => !DOMAIN_PATTERN.test(domain))) {
      return {
        valid: false,
        domains: [],
        error: "Enter domain names only, one per line. Do not include a scheme, path, port, or wildcard."
      };
    }
    return { valid: true, domains: Array.from(new Set(entries)), error: "" };
  }

  function normalizedCategories() {
    if (!Array.isArray(current.categories) ||
        current.categories.some(category => !FILTER_CATEGORIES.includes(category)) ||
        new Set(current.categories).size !== current.categories.length) {
      throw Error("On-device category settings are invalid. Review the filter controls.");
    }
    return current.categories;
  }

  /* Headers for the local server. Empty credentials and empty blocked-domain
     lists are omitted. The server rejects the request when the proxy is
     enabled but the URL is invalid, so an enabled-but-broken setting fails
     closed instead of fetching directly. On-device filters are Android-only;
     the shared Windows build keeps its existing C-server behavior. */
  function headers() {
    const h = {};
    if (LOCAL_FILTERS_AVAILABLE) {
      const categories = normalizedCategories(),
        blocked = parseBlockedDomains(current.blockedDomains);
      if (!blocked.valid) throw Error(blocked.error);
      h["X-Trackport-Local-Filters"] = "1";
      h["X-Trackport-Allow-Categories"] = categories.join(",");
      if (blocked.domains.length) {
        h["X-Trackport-Block-Domains"] = blocked.domains.join(",");
      }
    }
    if (current.enabled) {
      /* Always signal enabled state. If the saved URL is invalid, omitting
         X-Proxy-Enabled would make the server fall back to a direct request. */
      h["X-Proxy-Enabled"] = "1";
      if (validUrl(current.url)) h["X-Proxy-Url"] = current.url;
      if (current.username) h["X-Proxy-User"] = current.username;
      if (current.password) h["X-Proxy-Pass"] = current.password;
      /* Second proxy: off by default. When on, the local server tries it
         after the first proxy fails and before the direct backup route. */
      if (current.secondEnabled) {
        h["X-Proxy-Second-Enabled"] = "1";
        if (validUrl(current.secondUrl)) h["X-Proxy-Second-Url"] = current.secondUrl;
        if (current.secondUsername) h["X-Proxy-Second-User"] = current.secondUsername;
        if (current.secondPassword) h["X-Proxy-Second-Pass"] = current.secondPassword;
      }
      /* Backup route: when on, the local server may retry a failed request
         once without the proxy. Off by default so a proxy or Tor setting
         never leaks a direct connection. */
      if (current.backup) h["X-Trackport-Backup-Route"] = "direct";
    }
    /* Cookies: when on, the local server uses the session cookies file for
       YouTube requests. The proxy test and Tor check never use cookies. */
    if (cookies.on) h["X-Trackport-Cookies"] = "on";
    return h;
  }

  /* Sends the chosen cookies.txt text to the local server, which keeps it in
     a private temporary file for this session. The page keeps only the file
     name. Nothing is saved to local storage. */
  async function setCookies(name, text, signal) {
    if (typeof text !== "string" || !text.length) throw Error("The cookies file is empty.");
    if (text.length > COOKIES_LIMIT) throw Error("The cookies file is too large. Use a file up to 256 KiB.");
    await Transfer.webFetch("/api/cookies", text, signal);
    cookies = {
      on: true,
      name: typeof name === "string" && name.trim() ? name.trim().slice(0, 120) : "cookies.txt"
    };
    return { ...cookies };
  }

  async function clearCookies(signal) {
    await Transfer.webFetch("/api/cookies", "", signal);
    cookies = { on: false, name: "" };
  }

  /* Fetches a small test URL through the configured proxy via the local
     server and reports latency. The server performs the fetch, so this
     exercises the same curl path as a real download. */
  async function test(signal) {
    if (!current.enabled) throw Error("Enable the proxy first.");
    if (!validUrl(current.url)) throw Error(
      "Enter a valid proxy URL (http://, https:// or socks5://).");
    if (!validCredentials(current.username, current.password)) throw Error(
      "Proxy username and password cannot contain spaces, quotes or control characters.");
    const started = performance.now();
    const r = await Transfer.webFetch("/api/proxy-test", "https://example.com", signal);
    const ms = Math.round(performance.now() - started);
    const detail = (await r.text()).slice(0, 120);
    return { ms, detail };
  }

  /* Orbot's default SOCKS port. socks5h sends site-name lookups through
     Tor too, so the network provider does not see which sites are looked up. */
  const TOR_URL = "socks5h://127.0.0.1:9050";
  const TOR_CHECK_URL = "https://check.torproject.org/api/ip";

  function useTor() {
    return save({ enabled: true, url: TOR_URL, username: "", password: "" });
  }

  /* Asks the local server to confirm, through the proxy, that traffic leaves
     through Tor. The server refuses to run it without the proxy. */
  async function checkTor(signal) {
    if (!current.enabled) throw Error("Turn on the Tor proxy first.");
    const r = await Transfer.webFetch("/api/tor-check", TOR_CHECK_URL, signal);
    return (await r.text()).slice(0, 120);
  }

  return {
    load,
    useTor,
    checkTor,
    torAvailable: LOCAL_FILTERS_AVAILABLE,
    torUrl: TOR_URL,
    save,
    setCookies,
    clearCookies,
    validUrl,
    validCredentials,
    headers,
    parseBlockedDomains,
    filterCategories: FILTER_CATEGORIES.slice(),
    test,
    get current() {
      return current;
    },
    get cookies() {
      return { ...cookies };
    }
  };
})();
