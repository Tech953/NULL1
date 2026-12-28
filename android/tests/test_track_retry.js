"use strict";
const assert = require("node:assert/strict"),
  fs = require("node:fs"),
  vm = require("node:vm"),
  path = require("node:path"),
  sourcePath = path.join(__dirname, "../../artifacts/trackport/native/app/transfer.js"),
  source = fs.readFileSync(sourcePath, "utf8") + "\nglobalThis.testTransfer = Transfer;\n";

function createTransfer(responses) {
  const queue = Array.from(responses),
    calls = [],
    sandbox = {
      Proxy: {
        headers: () => ({})
      },
      fetch(path, options) {
        calls.push({ path, options });
        const next = queue.shift();
        if (!next) throw Error("Unexpected fetch call.");
        if (typeof next.ok !== "boolean") return Promise.reject(next);
        return Promise.resolve(next);
      },
      URL,
      TextEncoder,
      Blob,
      Uint8Array,
      DOMException
    };
  vm.runInNewContext(source, sandbox, { filename: sourcePath });
  return { Transfer: sandbox.testTransfer, calls };
}

function okAudio(bytes, route) {
  let reads = 0;
  return {
    ok: true,
    status: 200,
    headers: {
      get: name => name === "X-Trackport-Route" ? (route || null) : null
    },
    async arrayBuffer() {
      reads++;
      const value = Array.isArray(bytes) ? bytes[reads - 1] : bytes;
      if (value instanceof Error) throw value;
      return value;
    }
  };
}

function failed(status, text) {
  return {
    ok: false,
    status,
    headers: { get: () => null },
    async text() {
      return text || "";
    }
  };
}

(async () => {
  /* A healthy download is fetched once and is not marked as retried. */
  const good = createTransfer([okAudio(new ArrayBuffer(4), "second")]);
  const job = { url: "https://artist.example/song.mp3" },
    retried = [];
  let buffer = await good.Transfer.loadSource(job, undefined, () => retried.push("once"));
  assert.equal(good.calls.length, 1);
  assert.equal(buffer.byteLength, 4);
  assert.equal(job.sourceRoute, "second");
  assert.deepEqual(retried, []);

  /* Server error: one automatic retry, and the retry can use a new route. */
  const server = createTransfer([
    failed(502, "Blocked through the proxy."),
    okAudio(new ArrayBuffer(8), "direct")
  ]);
  const serverJob = { url: "https://artist.example/song.mp3" };
  buffer = await server.Transfer.loadSource(serverJob, undefined, () => retried.push("server"));
  assert.equal(server.calls.length, 2);
  assert.equal(buffer.byteLength, 8);
  assert.equal(serverJob.sourceRoute, "direct");
  assert.deepEqual(retried, ["server"]);

  /* No connection: retried once. */
  const offline = createTransfer([
    new TypeError("Failed to fetch"),
    okAudio(new ArrayBuffer(2))
  ]);
  buffer = await offline.Transfer.loadSource({ url: "https://artist.example/song.mp3" });
  assert.equal(offline.calls.length, 2);
  assert.equal(buffer.byteLength, 2);

  /* Incomplete transfer: retried once. */
  const partial = createTransfer([
    okAudio(new TypeError("network lost")),
    okAudio(new ArrayBuffer(6))
  ]);
  buffer = await partial.Transfer.loadSource({ url: "https://artist.example/song.mp3" });
  assert.equal(partial.calls.length, 2);
  assert.equal(buffer.byteLength, 6);

  /* A second failure stops after one retry. */
  const twice = createTransfer([
    failed(502, "First failure."),
    failed(502, "Still blocked.")
  ]);
  await assert.rejects(
    () => twice.Transfer.loadSource({ url: "https://artist.example/song.mp3" }),
    /Still blocked\./
  );
  assert.equal(twice.calls.length, 2);

  /* A 400 bad link is a client error and is not retried. */
  const bad = createTransfer([failed(400, "The link is not a direct audio URL.")]);
  await assert.rejects(
    () => bad.Transfer.loadSource({ url: "https://artist.example/song.mp3" }),
    error => error.message === "The link is not a direct audio URL." && error.retryable === false
  );
  assert.equal(bad.calls.length, 1);

  /* A 404 is not retried either. */
  const missing = createTransfer([failed(404, "Not found.")]);
  await assert.rejects(
    () => missing.Transfer.loadSource({ url: "https://artist.example/song.mp3" }),
    /Not found\./
  );
  assert.equal(missing.calls.length, 1);

  /* A user stop is not retried. */
  const stopped = createTransfer([new DOMException("Stopped", "AbortError")]);
  const signal = { aborted: true };
  let stopCallbacks = 0;
  await assert.rejects(
    () => stopped.Transfer.loadSource({ url: "https://artist.example/song.mp3" }, signal,
      () => stopCallbacks++),
    /Stopped/
  );
  assert.equal(stopped.calls.length, 1);
  assert.equal(stopCallbacks, 0);

  /* Local files and plain errors never retry. */
  const local = createTransfer([]);
  const file = {
    size: 5,
    async arrayBuffer() {
      return new ArrayBuffer(5);
    }
  };
  buffer = await local.Transfer.loadSource({ file });
  assert.equal(buffer.byteLength, 5);
  assert.equal(local.calls.length, 0);
  let plainCalls = 0;
  await assert.rejects(
    () => local.Transfer.once(() => {
      plainCalls++;
      throw Error("Local encoder failed.");
    }),
    /Local encoder failed\./
  );
  assert.equal(plainCalls, 1);

  /* The shared app code shows the retry in the job status. */
  const appSource = fs.readFileSync(path.join(__dirname, "../../artifacts/trackport/native/app/app.js"), "utf8");
  assert.match(appSource, /Transfer\.loadSource\(j, signal, \(\) => \{/);
  assert.match(appSource, /Retrying once…/);
  assert.match(appSource, /Retried once/);

  console.log("Automatic one-time track retry tests passed.");
})().catch(error => {
  console.error(error);
  process.exit(1);
});
