#!/bin/sh
# Ship the committed code on main to the Oracle server and restart the app.
# Usage (from the repo root): sh deploy/oracle/update.sh
# The server keeps its own .env, database and backups; only code is replaced.
set -e
HOST=${HOST:-opc@130.210.84.116}
KEY=${KEY:-$HOME/.ssh/hiringsonar}
git archive --format=tar.gz main | ssh -i "$KEY" "$HOST" '
  set -e; cd /opt/hiringsonar
  tar -xzf - -C /opt/hiringsonar
  .venv/bin/pip install -q -r requirements.txt
  .venv/bin/python -m sonar migrate
  sudo rm -rf /tmp/hiringsonar-pages/*
  sudo systemctl restart hiringsonar-api hiringsonar-worker
  sleep 10; curl -s http://127.0.0.1:8000/healthz; echo'
