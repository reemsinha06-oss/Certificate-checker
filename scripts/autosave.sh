#!/usr/bin/env bash
# Autosave: every few minutes, commit whatever changed and push it to GitHub,
# so work is never lost and teammates always have the latest version.
#
#   bash scripts/autosave.sh        # every 5 minutes (stop with Ctrl+C)
#   bash scripts/autosave.sh 2      # every 2 minutes
#
# It saves the branch you are on. Private files (demo_data/, data/, .env, *.zip)
# are never committed because .gitignore excludes them.
set -u
every="${1:-5}"
root="$(git rev-parse --show-toplevel 2>/dev/null)" || { echo "Run this inside the Certificate-checker folder."; exit 1; }
cd "$root" || exit 1
branch="$(git rev-parse --abbrev-ref HEAD)"
echo "Autosaving branch '$branch' every $every minute(s). Press Ctrl+C to stop."
while true; do
  now="$(date '+%H:%M')"
  if [ -n "$(git status --porcelain)" ]; then
    git add -A
    git commit -q -m "autosave: $(date '+%Y-%m-%d %H:%M')" && echo "$now saved $(git log -1 --format=%h)"
  fi
  if git ls-remote --exit-code --heads origin "$branch" >/dev/null 2>&1; then
    if ! git pull -q --rebase --autostash origin "$branch"; then
      git rebase --abort 2>/dev/null
      echo "$now teammates changed the same lines - your work is saved locally. Fix with: git pull"
      sleep $(( every * 60 )); continue
    fi
  fi
  if git push -q -u origin "HEAD:$branch" 2>/dev/null; then
    echo "$now up to date on GitHub"
  else
    echo "$now push failed (offline?) - will retry"
  fi
  sleep $(( every * 60 ))
done
