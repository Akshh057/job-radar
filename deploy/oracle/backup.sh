#!/bin/sh
# Nightly database backup, kept for 14 days. Run by cron as opc (server clock is GMT):
#   0 22 * * * sh /opt/hiringsonar/deploy/oracle/backup.sh >> /opt/hiringsonar/backups/backup.log 2>&1
set -e
mkdir -p /opt/hiringsonar/backups
PGPASSWORD=$(cat /opt/hiringsonar/.dbpass) pg_dump -h 127.0.0.1 -U hiringsonar -Fc hiringsonar > /opt/hiringsonar/backups/hiringsonar-$(date +%F).dump
find /opt/hiringsonar/backups -name '*.dump' -mtime +14 -delete
