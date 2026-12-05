/**
 * Odyssey wake relay - a single Cloudflare Worker with no storage.
 *
 * Why it exists: Aternos sits behind Cloudflare, and a GitHub Actions runner's
 * IP is turned away before the panel hears the request, even with a valid
 * ATERNOS_SESSION cookie. This Worker makes the same `/ajax/server/start` call
 * from Cloudflare's own network instead.
 *
 * It stores no credentials. The bot sends the Aternos session in the body of
 * each request and the Worker only uses it for that one call.
 *
 * Worker secrets / variables:
 *   WAKE_SECRET   required; the bot must send `Authorization: Bearer <it>`
 *
 * Request (POST /):
 *   { "server": "<aternos server id>", "session": "<ATERNOS_SESSION value>" }
 *
 * Response:
 *   { ok, already, status, aternos: <the panel's JSON>, raw? }
 */

const PANEL = "https://aternos.org";

// Either token string is accepted by the panel; the page picks one at random.
const TOKENS = ["HP2qIWSGp2d2pEp4f3L2", "qRyqjWrArgfE4L1y7QtX"];
const ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";

// data.status values that mean "nothing to do", not "failed".
const ALREADY = ["already", "online", "starting", "queue", "queued", "stopping"];

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
    },
  });
}

function randomString(length) {
  const bytes = crypto.getRandomValues(new Uint8Array(length));
  let out = "";
  for (const byte of bytes) out += ALPHABET[byte % ALPHABET.length];
  return out;
}

async function start(session, server) {
  const key = randomString(16);
  const value = randomString(16);
  const token = TOKENS[0];
  const url =
    `${PANEL}/ajax/server/start` +
    `?TOKEN=${encodeURIComponent(token)}` +
    `&SEC=${encodeURIComponent(key + ":" + value)}` +
    `&SERVER=${encodeURIComponent(server)}`;

  const response = await fetch(url, {
    method: "POST",
    headers: {
      cookie: `ATERNOS_SESSION=${session}; ATERNOS_SERVER=${server}; ATERNOS_SEC_${key}=${value}`,
      "content-type": "application/json",
      accept: "application/json, text/plain, */*",
      origin: PANEL,
      referer: `${PANEL}/server/`,
      "x-requested-with": "XMLHttpRequest",
      "user-agent":
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 " +
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    },
    body: "{}",
    redirect: "manual",
  });

  const text = await response.text();
  let aternos = null;
  try {
    aternos = JSON.parse(text);
  } catch {
    aternos = null;
  }
  return { status: response.status, aternos, text };
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/health") return json({ ok: true, relay: "odyssey" });

    if (request.method !== "POST") {
      return json({ ok: false, error: "POST only" }, 405);
    }

    const expected = `Bearer ${env.WAKE_SECRET || ""}`;
    if (!env.WAKE_SECRET || request.headers.get("authorization") !== expected) {
      return json({ ok: false, error: "unauthorized" }, 401);
    }

    let body;
    try {
      body = await request.json();
    } catch {
      return json({ ok: false, error: "body must be JSON" }, 400);
    }

    const session = String(body.session || "").trim();
    const server = String(body.server || "").trim();
    if (!session || !server) {
      return json({ ok: false, error: "session and server are required" }, 400);
    }

    let result;
    try {
      result = await start(session, server);
    } catch (exc) {
      return json(
        { ok: false, error: `could not reach Aternos (${exc.name || "error"})` },
        502,
      );
    }

    if (!result.aternos) {
      return json(
        {
          ok: false,
          error: `Aternos answered ${result.status} with non-JSON (Cloudflare challenge or expired cookie)`,
          status: result.status,
          raw: result.text.slice(0, 300),
        },
        502,
      );
    }

    const data = result.aternos.data || {};
    const status = String(data.status || "").toLowerCase();
    const message = String(data.message || "").toLowerCase();
    const already = ALREADY.some(
      (word) => status === word || message.includes(word),
    );

    return json({
      ok: Boolean(result.aternos.success) || already,
      already,
      status: result.status,
      aternos: result.aternos,
    });
  },
};
