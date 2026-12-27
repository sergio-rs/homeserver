#!/bin/sh
# Runs in sure-schedule. Every 5 minutes: syncs the banks when a time in FINANCE_SYNC_TIMES (HH:MM in
# TZ, comma separated) has come, confirms the transfers between your own accounts 30 minutes after a
# sync, once it has finished, and reads any statement PDF sure-statements left in the inbox. Rails
# starts only for each run, so the container idles at a few MB.
set -eu
times=${FINANCE_SYNC_TIMES:-15:00,23:00}
run() { bin/rails runner /schedule/sure-schedule.rb "$1"; }
next_sync() {
  now=$(date +%s)
  next=
  for t in $(echo "$times" | tr ',' ' '); do
    at=$(date -d "today $t" +%s)
    [ "$at" -gt "$now" ] || at=$(date -d "tomorrow $t" +%s)
    if [ -z "$next" ] || [ "$at" -lt "$next" ]; then next=$at; fi
  done
  echo "$next"
}

run setup
sync_at=$(next_sync)
confirm_at=
while :; do
  now=$(date +%s)
  if [ "$now" -ge "$sync_at" ]; then
    run sync
    confirm_at=$((now + 1800))
    sync_at=$(next_sync)
  fi
  if [ -n "$confirm_at" ] && [ "$now" -ge "$confirm_at" ]; then
    run confirm
    confirm_at=
  fi
  if ls /statements/inbox/*.pdf >/dev/null 2>&1; then run statements; fi
  sleep 300
done
