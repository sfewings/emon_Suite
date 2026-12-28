#!/bin/sh
# Tell mike.fewings.org/dyndns.php this site's public address, so its DNS name
# (shannstainable.fewings.org, harvey.fewings.org) follows a changing IP.
#
#     dyndns_update.sh <site .env> [log file]
#
# Run hourly from the pi user's crontab (InstallationGuideFor RaspPi-Readme.txt, item 22).
# The credentials are DYNDNS_USER and DYNDNS_PASSWORD in the site's .env, which git
# ignores: emon_Suite is public, so they must never be in a tracked file. The .env is read,
# not sourced. dyndns.php echoes the DNS Made Easy username and password in its reply;
# they are masked before the reply goes into the log.

ENV_FILE=${1:?usage: dyndns_update.sh <site .env> [log file]}
LOG=${2:-/share/log/curl_cron.log}

value() { sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 | tr -d '\r'; }
DYNDNS_USER=$(value DYNDNS_USER)
DYNDNS_PASSWORD=$(value DYNDNS_PASSWORD)

{
  date
  if [ -z "$DYNDNS_USER" ] || [ -z "$DYNDNS_PASSWORD" ]; then
    echo "DYNDNS_USER or DYNDNS_PASSWORD missing from $ENV_FILE"
  else
    # --insecure as before: mike.fewings.org's certificate has not verified.
    /usr/bin/curl -sS --insecure --max-time 60 \
        --data-urlencode "u=$DYNDNS_USER" --data-urlencode "p=$DYNDNS_PASSWORD" \
        https://mike.fewings.org/dyndns.php 2>&1 \
      | sed -E 's/(username|password)=[^&[:space:]]*/\1=***/g'
  fi
  echo ""
} >> "$LOG"
