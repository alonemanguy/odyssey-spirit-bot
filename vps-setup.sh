#!/usr/bin/env bash
# One-shot setup for a fresh Ubuntu 22.04/24.04 VM (Oracle Cloud Always Free,
# Google Cloud e2-micro, or any VPS). Installs Docker, clones the bot, asks for
# the token once, and starts it with restart: unless-stopped.
#
#   curl -fsSL https://raw.githubusercontent.com/alonemanguy/odyssey-spirit-bot/main/vps-setup.sh | bash
#
# Re-running is safe: it pulls instead of cloning and leaves secrets.env alone.
set -euo pipefail

REPO="${REPO:-https://github.com/alonemanguy/odyssey-spirit-bot.git}"
DIR="${DIR:-$HOME/odyssey-spirit-bot}"

if ! command -v docker >/dev/null 2>&1; then
  echo "==> Installing Docker"
  curl -fsSL https://get.docker.com | sudo sh
fi

echo "==> Fetching the bot into $DIR"
if [ ! -d "$DIR/.git" ]; then
  git clone "$REPO" "$DIR"
else
  git -C "$DIR" pull --ff-only
fi
cd "$DIR"

if [ ! -f secrets.env ]; then
  echo "==> One-time secrets, written to $DIR/secrets.env (mode 600)"
  read -rsp "DISCORD_TOKEN: " TOKEN; echo
  read -rsp "ATERNOS_SESSION (blank to skip /wake): " ATERNOS_SESSION; echo
  read -rsp "ATERNOS_SERVER  (blank to skip /wake): " ATERNOS_SERVER; echo
  umask 077
  {
    printf 'DISCORD_TOKEN=%s\n' "$TOKEN"
    printf 'ENABLE_MEMBER_INTENT=1\n'
    printf 'RUN_BUDGET_MINUTES=0\n'
    printf 'ODYSSEY_STATE_FILE=/data/odyssey_state.json\n'
    [ -n "$ATERNOS_SESSION" ] && printf 'ATERNOS_SESSION=%s\n' "$ATERNOS_SESSION"
    [ -n "$ATERNOS_SERVER" ] && printf 'ATERNOS_SERVER=%s\n' "$ATERNOS_SERVER"
  } > secrets.env
  chmod 600 secrets.env
  # Never let the token reach a commit, even though .gitignore covers it.
  grep -qxF 'secrets.env' .git/info/exclude 2>/dev/null || echo 'secrets.env' >> .git/info/exclude
fi

echo "==> Starting Tidewarden"
sudo docker compose up -d --build
sudo docker compose logs --tail=40 -f
