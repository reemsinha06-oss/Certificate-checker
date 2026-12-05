#!/usr/bin/env bash
# Put CertiGuard on the internet from this computer - free, no account needed.
#
#     ./scripts/go_live.sh
#
# What it does:
#   1. makes .env.live (first run only): new passwords and an access code, because the
#      passwords in the public README must not work on a public site
#   2. starts CertiGuard plus a Cloudflare "quick tunnel" (Docker container), which
#      gives this computer a public https:// address
#   3. loads the demo data if the app is empty, and makes the demo data read-only for
#      everyone but the admin (visitors can't delete the demo for the next person)
#   4. prints the link for the judges, and keeps this Mac awake while the window is open
#
# The link works while this computer is on, awake and online (keep the lid open and the
# charger in). Running the script again prints the link again. To switch the public
# link off:  ./scripts/go_offline.sh
set -euo pipefail
cd "$(dirname "$0")/.."
# Docker Desktop puts its command in one of these, depending on how it was installed
export PATH="$PATH:/usr/local/bin:/opt/homebrew/bin:$HOME/.docker/bin:/Applications/Docker.app/Contents/Resources/bin"

if ! docker info >/dev/null 2>&1; then
  if [ "$(uname)" = "Darwin" ] && [ -d /Applications/Docker.app ]; then
    printf "Starting Docker Desktop"
    open -a Docker
    for _ in $(seq 1 90); do
      docker info >/dev/null 2>&1 && break
      printf "."; sleep 2
    done
    echo
  fi
  if ! docker info >/dev/null 2>&1; then
    echo "Docker is not running. Open Docker Desktop, wait until it says 'Engine running', then run this again."
    exit 1
  fi
fi

LIVE=.env.live
if [ ! -f "$LIVE" ]; then
  rand() { od -An -N16 -tx1 /dev/urandom | tr -d ' \n' | cut -c "1-$1"; }
  {
    echo "# Made by scripts/go_live.sh. Keep it private: it holds the live passwords."
    echo "ACCESS_CODE=$(rand 8)"
    echo "DEMO_PASSWORD=demo-$(rand 6)"
    echo "ADMIN_PASSWORD=admin-$(rand 10)"
    echo "PRIVACY_DEFAULT=true"
  } > "$LIVE"
  echo "Made $LIVE with new passwords for the public site."
fi
set -a
# shellcheck disable=SC1090
. "./$LIVE"
set +a

echo "Starting CertiGuard and the public tunnel (the first time takes a few minutes)..."
docker compose --profile public up -d --build

printf "Waiting for CertiGuard to start"
for _ in $(seq 1 90); do
  if curl -fsS http://localhost:8000/api/health >/dev/null 2>&1; then break; fi
  printf "."; sleep 2
done
echo
if ! curl -fsS http://localhost:8000/api/health >/dev/null 2>&1; then
  echo "CertiGuard did not start. Its log:"
  docker compose logs --tail 40 certiguard || true
  exit 1
fi

EVENTS=$(curl -fsS http://localhost:8000/api/health | sed -n 's/.*"events_loaded": *\([0-9]*\).*/\1/p' || true)
if [ "${EVENTS:-0}" = "0" ] && [ -f demo_data/events.json ]; then
  echo "No events yet: loading the demo data (a few minutes)..."
  docker compose exec -T certiguard python scripts/seed_demo.py --url http://localhost:8000 --data /demo_data \
    --admin-password "$ADMIN_PASSWORD" --teacher-password "$DEMO_PASSWORD" --club-password "$DEMO_PASSWORD"
fi
docker compose exec -T certiguard python -m app.manage lock-demo

printf "Waiting for the public address"
URL=""
for _ in $(seq 1 60); do
  URL=$(docker compose --profile public logs tunnel 2>/dev/null | grep -Eo 'https://[a-z0-9-]+\.trycloudflare\.com' | tail -1 || true)
  [ -n "$URL" ] && break
  printf "."; sleep 2
done
echo
if [ -z "$URL" ]; then
  echo "The tunnel has not given an address yet. Wait a minute and run this script again."
  exit 1
fi
printf "Checking that the address works from the internet"
for _ in $(seq 1 45); do
  if curl -fsS "$URL/api/health" >/dev/null 2>&1; then break; fi
  printf "."; sleep 2
done
echo

cat > LIVE-LINK.txt <<EOF
CertiGuard is live (made $(date '+%d %b %Y, %H:%M'))

Link for the judges (the login page then lists every demo account with a "use" button):
  $URL/?code=$ACCESS_CODE

Same site without the demo-account list:
  $URL

Demo accounts (teacher, hod, proctor and one per club, e.g. acm.head) all use the password:
  $DEMO_PASSWORD
Admin (only for you; it can change and delete everything):
  admin / $ADMIN_PASSWORD

Keep this computer on, awake and online while the link is in use.
Switch the link off:  ./scripts/go_offline.sh
EOF

echo "=================================================================="
cat LIVE-LINK.txt
echo "=================================================================="
echo "(Saved in LIVE-LINK.txt.)"
if command -v caffeinate >/dev/null 2>&1; then
  echo
  echo "Keeping this Mac awake while this window stays open. Press Ctrl+C to stop keeping it awake;"
  echo "the site stays up either way, until you run ./scripts/go_offline.sh"
  caffeinate -dims
fi
