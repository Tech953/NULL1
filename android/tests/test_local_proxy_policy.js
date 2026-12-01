"use strict";
const assert = require("node:assert/strict"),
  fs = require("node:fs"),
  vm = require("node:vm"),
  path = require("node:path"),
  sourcePath = path.join(__dirname, "../../artifacts/trackport/native/app/proxy.js"),
  source = fs.readFileSync(sourcePath, "utf8") + "\nglobalThis.testProxy = Proxy;\n";

function createProxy(android) {
  const values = {},
    sandbox = {
      window: android ? {TrackportAndroid: {}} : {},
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
  return {proxy: sandbox.testProxy, values};
}

const {proxy, values} = createProxy(true);
assert.deepEqual(Array.from(proxy.current.categories), ["catalog", "youtube", "audio"]);
assert.equal(proxy.headers()["X-Trackport-Local-Filters"], "1");
assert.equal(proxy.headers()["X-Trackport-Allow-Categories"], "catalog,youtube,audio");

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
console.log("Android local proxy policy tests passed.");
