"use strict";
const assert = require("node:assert/strict"),
  fs = require("node:fs"),
  vm = require("node:vm"),
  path = require("node:path"),
  sourcePath = path.join(__dirname, "../../artifacts/trackport/native/app/proxy.js"),
  source = fs.readFileSync(sourcePath, "utf8") + "\nglobalThis.testProxy = Proxy;\n";

function createProxy(android, initial = {}) {
  const values = {...initial},
    fetches = [],
    sandbox = {
      window: android ? {TrackportAndroid: {}} : {},
      URL,
      Transfer: {
        async webFetch(path, body, signal) {
          fetches.push({path, body, signal});
          return {ok: true};
        }
      },
      localStorage: {
        getItem(key) {
          return Object.hasOwn(values, key) ? values[key] : null;
        },
        setItem(key, value) {
          values[key] = String(value);
        }
      }
    };
  vm.runInNewContext(source, sandbox, {filename: sourcePath});
  return {proxy: sandbox.testProxy, values, fetches};
}

const {proxy, values} = createProxy(true);
assert.deepEqual(Array.from(proxy.current.categories), ["catalog", "youtube", "audio"]);
assert.equal(proxy.headers()["X-Trackport-Local-Filters"], "1");
assert.equal(proxy.headers()["X-Trackport-Allow-Categories"], "catalog,youtube,audio");
assert.equal(Object.hasOwn(proxy.headers(), "X-Trackport-Block-Domains"), false);

proxy.save({
  categories: ["catalog", "audio"],
  blockedDomains: "Example.com\ncdn.example.org"
});
const filtered = proxy.headers();
assert.equal(filtered["X-Trackport-Allow-Categories"], "catalog,audio");
assert.equal(filtered["X-Trackport-Block-Domains"], "example.com,cdn.example.org");
assert.equal(values.localProxyCategories, "catalog,audio");
assert.equal(values.localProxyBlockedDomains, "Example.com\ncdn.example.org");

proxy.save({blockedDomains: "https://example.com"});
assert.throws(() => proxy.headers(), /scheme, path, port, or wildcard/);

const desktop = createProxy(false).proxy;
assert.deepEqual(Object.keys(desktop.headers()), []);

/* Broken saved settings must not keep blocking every request after launch. */
const healed = createProxy(true, {
  proxyEnabled: "1",
  proxyUrl: "not a proxy url",
  proxyUsername: "bad user",
  proxyPassword: "bad pass",
  localProxyCategories: "catalog,unknown",
  localProxyBlockedDomains: "https://example.com"
});
assert.equal(healed.proxy.current.enabled, false);
assert.equal(healed.proxy.current.username, "");
assert.equal(healed.proxy.current.password, "");
assert.deepEqual(Array.from(healed.proxy.current.categories), ["catalog", "youtube", "audio"]);
assert.equal(healed.proxy.current.blockedDomains, "");
assert.deepEqual(Object.assign({}, healed.proxy.headers()), {
  "X-Trackport-Local-Filters": "1",
  "X-Trackport-Allow-Categories": "catalog,youtube,audio"
});
/* Backup route: off by default, opt-in header when enabled with a proxy. */
const plain = createProxy(true).proxy;
assert.equal(plain.current.backup, false);
assert.equal(Object.hasOwn(plain.headers(), "X-Trackport-Backup-Route"), false);
const proxyOff = createProxy(true, {
  proxyEnabled: "1",
  proxyUrl: "socks5h://127.0.0.1:9050"
}).proxy;
assert.equal(proxyOff.headers()["X-Proxy-Enabled"], "1");
assert.equal(Object.hasOwn(proxyOff.headers(), "X-Trackport-Backup-Route"), false);
const withBackup = createProxy(true, {
  proxyEnabled: "1",
  proxyUrl: "socks5h://127.0.0.1:9050",
  proxyBackup: "1"
});
assert.equal(withBackup.proxy.current.backup, true);
assert.equal(withBackup.proxy.headers()["X-Trackport-Backup-Route"], "direct");
assert.equal(withBackup.proxy.headers()["X-Proxy-Url"], "socks5h://127.0.0.1:9050");
withBackup.proxy.save({ backup: false });
assert.equal(withBackup.values.proxyBackup, "0");
assert.equal(Object.hasOwn(withBackup.proxy.headers(), "X-Trackport-Backup-Route"), false);
const desktopBackup = createProxy(false, { proxyBackup: "1" }).proxy;
assert.equal(Object.hasOwn(desktopBackup.headers(), "X-Trackport-Backup-Route"), false);
/* Cookies: off by default, memory-only, optional header when loaded. */
(async () => {
  const off = createProxy(true);
  assert.equal(off.proxy.cookies.on, false);
  assert.equal(off.proxy.cookies.name, "");
  assert.equal(Object.hasOwn(off.proxy.headers(), "X-Trackport-Cookies"), false);
  const cookies = "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t2000000000\tSID\tabc\n";
  await off.proxy.setCookies("cookies.txt", cookies, null);
  assert.equal(off.proxy.cookies.on, true);
  assert.equal(off.proxy.cookies.name, "cookies.txt");
  assert.equal(off.fetches.length, 1);
  assert.equal(off.fetches[0].path, "/api/cookies");
  assert.equal(off.fetches[0].body, cookies);
  assert.equal(off.proxy.headers()["X-Trackport-Cookies"], "on");
  assert.equal(Object.keys(off.values).length, 0);
  await off.proxy.clearCookies();
  assert.equal(off.fetches[1].path, "/api/cookies");
  assert.equal(off.fetches[1].body, "");
  assert.equal(off.proxy.cookies.on, false);
  assert.equal(Object.hasOwn(off.proxy.headers(), "X-Trackport-Cookies"), false);
  await assert.rejects(() => off.proxy.setCookies("empty.txt", ""), /empty/);
  await assert.rejects(() => off.proxy.setCookies("big.txt", "a".repeat(256 * 1024 + 1)), /256 KiB/);
  assert.equal(off.proxy.cookies.on, false);
  assert.equal(off.fetches.length, 2);
  /* Desktop: cookies work without a proxy. */
  const desktopCookies = createProxy(false);
  await desktopCookies.proxy.setCookies("cookies.txt", cookies);
  assert.equal(desktopCookies.proxy.headers()["X-Trackport-Cookies"], "on");
  assert.equal(Object.hasOwn(desktopCookies.proxy.headers(), "X-Proxy-Enabled"), false);
  console.log("Android local proxy policy tests passed.");
})().catch(error => {
  console.error(error);
  process.exit(1);
});
