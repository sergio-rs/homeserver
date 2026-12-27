#!/bin/sh
# Timers that keep the Galego downloads going (run as root; bootstrap-host.sh runs it from local/host.sh). archive.org
# (scripts/archive-import.py): every 2 hours, and 10 minutes after boot, --resume restarts stopped
# downloads and warns about stalls. eMule (scripts/emule-import.py): every 10 minutes --sync files
# the episodes aMule finished, only while the emule extra is on (COMPOSE_PROFILES in .env). Daily at
# 21:00, --status of both sends the progress of unfinished ones. Nothing is sent when there is
# nothing to download.
set -eu
repo=$(cd "$(dirname "$0")/.." && pwd)
owner=$(stat -c %U "$repo")
for mode in resume status; do
  cat > /etc/systemd/system/homeserver-archive-$mode.service <<EOF2
[Unit]
Description=Galician downloads from archive.org: --$mode
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=$owner
ExecStart=$repo/scripts/archive-import.py --$mode
$([ "$mode" = status ] && echo "ExecStart=$repo/scripts/emule-import.py --status")
# --resume starts the downloads it restarts in their own session; without this, systemd kills
# them with the rest of the unit as soon as --resume exits.
KillMode=process
EOF2
done
cat > /etc/systemd/system/homeserver-archive-resume.timer <<'EOF2'
[Unit]
Description=Restart stopped archive.org downloads every 2 hours

[Timer]
OnBootSec=10min
OnUnitActiveSec=2h

[Install]
WantedBy=timers.target
EOF2
cat > /etc/systemd/system/homeserver-archive-status.timer <<'EOF2'
[Unit]
Description=Daily progress of archive.org downloads at 21:00

[Timer]
OnCalendar=*-*-* 21:00
Persistent=true

[Install]
WantedBy=timers.target
EOF2
cat > /etc/systemd/system/homeserver-emule-sync.service <<EOF2
[Unit]
Description=Galician downloads from eMule: file finished episodes
After=docker.service

[Service]
Type=oneshot
User=$owner
ExecStart=$repo/scripts/emule-import.py --sync
EOF2
cat > /etc/systemd/system/homeserver-emule-sync.timer <<'EOF2'
[Unit]
Description=File finished eMule downloads every 10 minutes

[Timer]
OnBootSec=5min
OnUnitActiveSec=10min

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-archive-resume.timer homeserver-archive-status.timer
if grep -Eq '^COMPOSE_PROFILES=(.*,)?emule(,|$)' "$repo/.env" 2>/dev/null; then
  systemctl enable --now homeserver-emule-sync.timer
  emule="eMule filed every 10 minutes"
else
  systemctl disable --now homeserver-emule-sync.timer
  emule="eMule's timer off (its extra is off)"
fi
echo "Galego downloads: archive.org resumed every 2 hours, $emule, progress on the phone daily at 21:00."
