// @ts-check
// latestRedirect against a fake bucket, under `node --test` with no dependencies, the way
// 7bridge's web/test runs its engine. Nothing here reaches Cloudflare or the network.
import { test } from "node:test";
import assert from "node:assert/strict";
import worker, { latestRedirect, POINTER_KEY } from "../src/latest-redirect.js";

const ORIGIN = "https://upd8s.downtimer.jp.net";
const ZIP = "/releases/0.2.0/20261226.0700/Downtimer-0.2.0-20261226.0700.zip";
const DMG = "/releases/0.2.0/20261226.0700/Downtimer-0.2.0-20261226.0700.dmg";
const PKG = "/releases/0.2.0/20261226.0700/Downtimer-0.2.0-20261226.0700.pkg";

/**
 * A bucket holding the given objects, by key, as text; it records every key asked for.
 * @param {Record<string, string>} objects
 */
function bucketOf(objects) {
  /** @type {string[]} */
  const asked = [];
  return {
    asked,
    /** @param {string} key */
    async get(key) {
      asked.push(`get ${key}`);
      return Object.hasOwn(objects, key) ? { text: async () => objects[key] } : null;
    },
    /** @param {string} key */
    async head(key) {
      asked.push(`head ${key}`);
      return Object.hasOwn(objects, key) ? {} : null;
    },
  };
}

/** @param {Record<string, unknown>} pointer */
function published(pointer) {
  return bucketOf({
    [POINTER_KEY]: JSON.stringify(pointer),
    [ZIP.slice(1)]: "zip",
    [DMG.slice(1)]: "dmg",
    [PKG.slice(1)]: "pkg",
  });
}

const pointer = { version: "0.2.0", build: "20261226.0700", zip: ZIP, dmg: DMG, pkg: PKG };

/** @param {string} path */
const at = (path) => new URL(path, ORIGIN);

test("the pkg, the dmg and the zip answer 302 to the pointer's paths, never cached", async () => {
  for (const [name, path] of [["Downtimer.pkg", PKG], ["Downtimer.dmg", DMG], ["Downtimer.zip", ZIP]]) {
    const answer = await latestRedirect(at(`/releases/latest/${name}`), "GET", published(pointer));
    assert.ok(answer);
    assert.equal(answer.status, 302, name);
    assert.equal(answer.headers.get("Location"), ORIGIN + path);
    assert.equal(answer.headers.get("Cache-Control"), "no-store");
  }
});

test("HEAD redirects like GET, and other methods are refused", async () => {
  const head = await latestRedirect(at("/releases/latest/Downtimer.dmg"), "HEAD", published(pointer));
  assert.equal(head?.status, 302);
  const post = await latestRedirect(at("/releases/latest/Downtimer.dmg"), "POST", published(pointer));
  assert.equal(post?.status, 405);
  assert.equal(post?.headers.get("Allow"), "GET, HEAD");
});

test("the Location is on the archives' origin when the redirect is served from another host", async () => {
  const answer = await latestRedirect(
    new URL("https://get.downtimer.jp.net/releases/latest/Downtimer.dmg"),
    "GET",
    published(pointer),
    ORIGIN,
  );
  assert.equal(answer?.headers.get("Location"), ORIGIN + DMG);
});

test("a missing pointer is a 404, not a redirect to nothing", async () => {
  const bucket = bucketOf({ [DMG.slice(1)]: "dmg" });
  const answer = await latestRedirect(at("/releases/latest/Downtimer.dmg"), "GET", bucket);
  assert.equal(answer?.status, 404);
  assert.equal(answer?.headers.get("Location"), null);
  assert.equal(answer?.headers.get("Cache-Control"), "no-store");
});

test("a pointer that does not read is a 404", async () => {
  for (const text of ["{", "null", "[]", '"a string"']) {
    const bucket = bucketOf({ [POINTER_KEY]: text });
    const answer = await latestRedirect(at("/releases/latest/Downtimer.zip"), "GET", bucket);
    assert.equal(answer?.status, 404, text);
  }
});

test("the root's Downtimer.pkg and Downtimer.dmg redirect like their names under the prefix", async () => {
  for (const [path, location] of [["/Downtimer.pkg", PKG], ["/Downtimer.dmg", DMG]]) {
    const answer = await latestRedirect(at(path), "GET", published(pointer));
    assert.equal(answer?.status, 302, path);
    assert.equal(answer?.headers.get("Location"), ORIGIN + location);
    assert.equal(answer?.headers.get("Cache-Control"), "no-store");
  }
  const post = await latestRedirect(at("/Downtimer.pkg"), "POST", published(pointer));
  assert.equal(post?.status, 405);
});

test("a pointer from before the package gives a 404 for the pkg, never another release's", async () => {
  const { pkg: _, ...older } = pointer;
  for (const path of ["/releases/latest/Downtimer.pkg", "/Downtimer.pkg"]) {
    const answer = await latestRedirect(at(path), "GET", published(older));
    assert.equal(answer?.status, 404, path);
    assert.equal(answer?.headers.get("Location"), null);
  }
});

test("a --no-dmg pointer gives a 404 for the dmg and still redirects the zip", async () => {
  const bucket = published({ ...pointer, dmg: null });
  const dmg = await latestRedirect(at("/releases/latest/Downtimer.dmg"), "GET", bucket);
  assert.equal(dmg?.status, 404);
  const zip = await latestRedirect(at("/releases/latest/Downtimer.zip"), "GET", bucket);
  assert.equal(zip?.status, 302);
});

test("a dmg the pointer names but the bucket lacks is a 404", async () => {
  const bucket = bucketOf({ [POINTER_KEY]: JSON.stringify(pointer), [ZIP.slice(1)]: "zip" });
  const answer = await latestRedirect(at("/releases/latest/Downtimer.dmg"), "GET", bucket);
  assert.equal(answer?.status, 404);
  assert.deepEqual(bucket.asked, [`get ${POINTER_KEY}`, `head ${DMG.slice(1)}`]);
});

test("a path outside releases/, or climbing out of it, is a 404", async () => {
  for (const dmg of ["/Downtimer.dmg", "https://elsewhere.example/x.dmg", "/releases/../index.xml"]) {
    const bucket = bucketOf({
      [POINTER_KEY]: JSON.stringify({ ...pointer, dmg }),
      "Downtimer.dmg": "dmg",
      "index.xml": "feed",
    });
    const answer = await latestRedirect(at("/releases/latest/Downtimer.dmg"), "GET", bucket);
    assert.equal(answer?.status, 404, dmg);
  }
});

test("a name under the prefix that is not the pkg, the dmg or the zip is a 404 and reads nothing", async () => {
  for (const name of ["", "Downtimer.mpkg", "toString", "__proto__", "Downtimer.dmg/x"]) {
    const bucket = published(pointer);
    const answer = await latestRedirect(at(`/releases/latest/${name}`), "GET", bucket);
    assert.equal(answer?.status, 404, name);
    assert.deepEqual(bucket.asked, [], name);
  }
});

test("every path outside /releases/latest/ but the root names is left alone", async () => {
  for (const path of [
    "/Downtimer.zip",
    "/Downtimer.dmg/x",
    "/downtimer.pkg",
    "/__proto__",
    "/index.xml",
    "/releases/latest.json",
    "/releases/latest",
    DMG,
    "/Releases/latest/Downtimer.dmg",
  ]) {
    const bucket = published(pointer);
    assert.equal(await latestRedirect(at(path), "GET", bucket), null, path);
    assert.deepEqual(bucket.asked, [], path);
  }
});

test("the Worker passes anything outside the prefix to fetch, unchanged", async () => {
  const request = new Request(ORIGIN + "/index.xml");
  /** @type {Request[]} */
  const passed = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (input) => {
    passed.push(/** @type {Request} */ (input));
    return new Response("from R2");
  };
  try {
    const answer = await worker.fetch(request, { BUCKET: published(pointer) });
    assert.equal(await answer.text(), "from R2");
    assert.deepEqual(passed, [request]);
    const redirected = await worker.fetch(new Request(ORIGIN + "/releases/latest/Downtimer.dmg"), {
      BUCKET: published(pointer),
    });
    assert.equal(redirected.status, 302);
    assert.equal(passed.length, 1);
  } finally {
    globalThis.fetch = original;
  }
});
