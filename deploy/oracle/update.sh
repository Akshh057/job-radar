#!/bin/sh
# Ship the committed code on main to the Oracle server and restart the app.
# Usage (from the repo root): sh deploy/oracle/update.sh
# The server keeps its own .env, database and backups; only code is replaced.
set -e
HOST=${HOST:-opc@130.210.84.193}
KEY=${KEY:-$HOME/.ssh/hiringsonar}
git archive --format=tar.gz main | ssh -i "$KEY" "$HOST" '
  set -e; cd /opt/hiringsonar
  tar -xzf - -C /opt/hiringsonar
  .venv/bin/pip install -q -r requirements.txt
  .venv/bin/python -m sonar migrate
  # Install changed systemd units (e.g. CacheDirectory=hiringsonar-pages) and reload them.
  reload=
  for u in hiringsonar-api.service hiringsonar-worker.service hiringsonar-boards.service hiringsonar-boards.timer; do
    if ! cmp -s deploy/oracle/$u /etc/systemd/system/$u; then sudo cp deploy/oracle/$u /etc/systemd/system/$u; reload=1; fi
  done
  if [ -n "$reload" ]; then sudo systemctl daemon-reload; fi
  sudo systemctl enable -q --now hiringsonar-boards.timer
  # Stored pages point at the old ?v= assets: clear both places PAGE_CACHE_DIR can be.
  # (find, not rm with a star: tens of thousands of names are too long for one command.)
  for d in /tmp/hiringsonar-pages /var/cache/hiringsonar-pages; do if [ -d $d ]; then sudo find $d -mindepth 1 -name "*.html.gz*" -delete; fi; done
  sudo systemctl restart hiringsonar-api hiringsonar-worker
  sleep 10; curl -s http://127.0.0.1:8000/healthz; echo'
