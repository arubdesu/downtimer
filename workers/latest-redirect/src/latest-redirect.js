// @ts-check
// The "latest" redirect: /releases/latest/Downtimer.pkg, /releases/latest/Downtimer.dmg and
// /releases/latest/Downtimer.zip answer 302 to the newest release's versioned archive, read from
// releases/latest.json, which tools/release.sh uploads after the archives and before index.xml.
// /Downtimer.pkg and /Downtimer.dmg at the root answer the same way once a route sends them here,
// so the stable names already linked never serve an old build. docs/build-and-delivery.md's
// "The latest redirect" has the control flow, and docs/decisions.md the decision behind it.
//
// latestRedirect is a plain function over a URL and anything with R2's get and head, so
// test/latest-redirect.test.js runs it under `node --test` against a fake bucket. The default
// export is the Worker, and is the only part that touches the runtime's own fetch.

export const LATEST_PREFIX = "/releases/latest/";
export const POINTER_KEY = "releases/latest.json";
// Only these names redirect, each to the pointer field of the same kind.
export const LATEST_NAMES = { "Downtimer.pkg": "pkg", "Downtimer.dmg": "dmg", "Downtimer.zip": "zip" };
// The stable names at the root, which tools/release.sh uploads as copies until a route sends them
// to this Worker; each redirects like its name under the prefix.
export const ROOT_NAMES = { "/Downtimer.pkg": "pkg", "/Downtimer.dmg": "dmg" };
// Every answer under the prefix or at a root name, 404s included: a cached redirect would outlive the next release,
// and a cached 404 from before the first release would outlive that release.
const NO_STORE = { "Cache-Control": "no-store" };

/**
 * @typedef {{ get(key: string): Promise<{ text(): Promise<string> } | null>,
 *             head(key: string): Promise<object | null> }} Bucket
 */

/**
 * The answer for a request under /releases/latest/ or for one of ROOT_NAMES, or null for any
 * other path, which the caller passes on untouched.
 * @param {URL} url
 * @param {string} method
 * @param {Bucket} bucket
 * @param {string} [objectOrigin] where the archives are served; the request's own origin when empty
 * @returns {Promise<Response | null>}
 */
export async function latestRedirect(url, method, bucket, objectOrigin) {
  const atRoot = Object.hasOwn(ROOT_NAMES, url.pathname);
  if (!atRoot && !url.pathname.startsWith(LATEST_PREFIX)) {
    return null;
  }
  if (method !== "GET" && method !== "HEAD") {
    return new Response("Method not allowed\n", {
      status: 405,
      headers: { ...NO_STORE, Allow: "GET, HEAD" },
    });
  }
  const name = atRoot ? url.pathname.slice(1) : url.pathname.slice(LATEST_PREFIX.length);
  const kind = Object.hasOwn(LATEST_NAMES, name)
    ? LATEST_NAMES[/** @type {keyof typeof LATEST_NAMES} */ (name)]
    : undefined;
  if (kind === undefined) {
    return notFound(`no latest ${name}`);
  }
  const pointerObject = await bucket.get(POINTER_KEY);
  if (pointerObject === null) {
    return notFound("no release has been published");
  }
  let pointer;
  try {
    pointer = JSON.parse(await pointerObject.text());
  } catch {
    return notFound("the latest release's pointer does not read");
  }
  const path = pointer !== null && typeof pointer === "object" ? pointer[kind] : undefined;
  // A path on the archives' host, inside releases/, and never climbing out of it. --no-dmg
  // writes null for the dmg, and a pointer from before the package names no pkg, which land here too.
  if (typeof path !== "string" || !path.startsWith("/releases/") || path.includes("..")) {
    return notFound(`the latest release has no ${kind}`);
  }
  if ((await bucket.head(path.slice(1))) === null) {
    return notFound(`the latest release's ${kind} is not in the bucket`);
  }
  const location = new URL(path, objectOrigin || url.origin).href;
  return new Response(null, { status: 302, headers: { ...NO_STORE, Location: location } });
}

/** @param {string} why */
function notFound(why) {
  return new Response(`${why}\n`, {
    status: 404,
    headers: { ...NO_STORE, "Content-Type": "text/plain; charset=utf-8" },
  });
}

export default {
  /**
   * @param {Request} request
   * @param {{ BUCKET: Bucket, OBJECT_ORIGIN?: string }} env
   */
  async fetch(request, env) {
    const answer = await latestRedirect(
      new URL(request.url),
      request.method,
      env.BUCKET,
      env.OBJECT_ORIGIN,
    );
    // Outside the prefix and the root names the request goes on to whatever is behind this
    // hostname, unchanged.
    return answer ?? fetch(request);
  },
};
