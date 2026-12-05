# Wake relay (Cloudflare Worker)

Aternos's Cloudflare front door refuses GitHub Actions runner IPs, even with a
valid `ATERNOS_SESSION` cookie. This Worker makes the same
`POST /ajax/server/start` call from Cloudflare's own network, so `/wake` and the
newcomer auto-start keep working.

It stores **no** credentials: the bot sends the Aternos session in the request
body each time.

## Deploy (dashboard, no CLI)

1. Go to <https://dash.cloudflare.com> → **Workers & Pages** → **Create** →
   **Worker**.
2. Name it `odyssey-wake-relay`, create it, then **Edit code**.
3. Replace the starter code with `wake-relay.js` and **Deploy**.
4. Open the Worker's **Settings → Variables and Secrets** and add:

   | Name | Type | Value |
   | --- | --- | --- |
   | `WAKE_SECRET` | Secret | a long random string |

5. Note the Worker URL, e.g. `https://odyssey-wake-relay.<account>.workers.dev`.

## Wire it to the bot

In the GitHub repo, **Settings → Secrets and variables → Actions**, add:

| Secret | Value |
| --- | --- |
| `ATERNOS_WAKE_URL` | the Worker URL (the bare origin, no `/health`) |
| `ATERNOS_WAKE_SECRET` | the same `WAKE_SECRET` you set above |

The bot uses the relay automatically when both are present; otherwise it calls
Aternos directly. `GET <url>/health` should return `{"ok":true,"relay":"odyssey"}`.

## Test

Actions → **Wake once** → **Run workflow**. It posts the outcome in
`#event-announcements`, and its log shows either `{"started": true}` or the
panel's own reply.
