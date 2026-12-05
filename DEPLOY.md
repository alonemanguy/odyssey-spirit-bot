# Running Tidewarden always-on

The GitHub Actions setup works, but it has three costs the code cannot fix:

- **15 minutes of downtime every 5 hours.** The process stops before the next
  cron run starts, so `fish`, `guide` and the rest fail inside that window.
- **State resets every run.** `state/odyssey_state.json` is created fresh on each
  runner, so coins, levels, pets and streaks start from zero every 5 hours.
- **Latency.** A scheduled routine can be up to 5 hours late.

An always-on host with a persistent disk fixes all three.

---

## The free options, honestly

| Option | Truly free? | Persistent disk | Catch |
| --- | --- | --- | --- |
| **Oracle Cloud Always Free** | Yes, forever | 200 GB block volume | Card for verification; ARM capacity can be scarce in busy regions |
| **Google Cloud e2-micro** | Yes (US regions) | 30 GB standard disk | Billing account + card; 1 GB RAM (plenty for this bot) |
| **GitHub Actions** (current) | Yes | No | Gaps + resets above |
| Render / Railway / Fly free tiers | No longer | — | Free tiers removed or trial-only |
| "Free bot hosting" panels | Usually | Sometimes | Renewal rituals, ads, low trust |

**Recommendation: Oracle Cloud Always Free.** It is the most generous lasting
free tier (about 2 OCPUs / 12 GB across 1,500 OCPU-hours and 9,000 GB-hours a
month, 200 GB storage). If Oracle gives you "out of host capacity", use Google
Cloud e2-micro instead — the bot only needs ~150 MB.

> Every one of these needs your own cloud account (a card for identity, never
> charged on the free tier). That part cannot be done from inside this chat.

---

## One-command setup (any fresh Ubuntu 22.04/24.04 VM)

Once you have the VM's public IP, SSH in and run:

```sh
curl -fsSL https://raw.githubusercontent.com/alonemanguy/odyssey-spirit-bot/main/vps-setup.sh | bash
```

It installs Docker, clones the repo, asks for `DISCORD_TOKEN` once (and the two
Aternos values, optional), writes them to a `secrets.env` that git ignores, and
starts the container with `restart: unless-stopped`.

Re-running is safe — it pulls the latest code and keeps your secrets.

---

## Environment variables

| Variable | Value on a persistent host |
| --- | --- |
| `DISCORD_TOKEN` | **required** |
| `ODYSSEY_STATE_FILE` | `/data/odyssey_state.json` |
| `RUN_BUDGET_MINUTES` | `0` (disables the self-stop watchdog) |
| `ENABLE_MEMBER_INTENT` | `1` (default; `0` disables) |
| `ATERNOS_SESSION` / `ATERNOS_SERVER` | only if you want `/wake` to press Start |
| `LORE_ENABLED` | `1`, or `0` to silence ambient lore and keep the daily question |
| `OCEAN_EVENT_MINUTES` / `RANDOM_EVENT_MINUTES` | `1440` = once a day |

> **Do not run both the Actions workflow and the always-on host at the same
> time.** Two copies of the bot answer the same command twice and race on the
> state file. Disable the workflow once the host is live.

---

## Oracle Cloud Always Free — step by step

1. Sign up at cloud.oracle.com (home region matters; pick one near the server's
   players).
2. **Compute → Instances → Create instance**.
   - Shape: **VM.Standard.A1.Flex** (Arm), 1 OCPU / 6 GB is plenty
     (or **VM.Standard.E2.1.Micro** if Arm has no capacity).
   - Image: **Ubuntu 24.04**.
   - Add your SSH key, create.
3. Open the subnet's security list: allow **TCP 22** from your IP only.
4. SSH in: `ssh ubuntu@<public-ip>`.
5. Run the one-command setup above.

## Google Cloud e2-micro — step by step

1. Create a project, enable billing (free-tier only, no charge).
2. **Compute Engine → Create instance**:
   - Region: `us-west1`, `us-central1` or `us-east1` (the free ones).
   - Machine type: **e2-micro**.
   - Boot disk: **30 GB standard persistent disk**, Ubuntu 24.04.
3. Firewall: allow SSH (default).
4. SSH in from the console and run the one-command setup above.

---

## After the host is live

1. `docker compose logs -f` should show `has set sail on Odyssey Lands` and the
   command list, including `lore` and `onboard`.
2. Run `/guide` in Discord any time — it should answer instantly.
3. Run `/fish`, wait ten minutes, run `/profile`. Balance should persist.
4. Turn the Actions workflow off so only one copy runs.
