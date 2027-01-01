#!/usr/bin/env bash
# Turn a fresh, minimal Debian 13 (no desktop) into a homeserver host. Re-runnable.
#
#   sudo scripts/bootstrap-host.sh                  # everything below
#   sudo CHARGE_LIMIT=60 scripts/bootstrap-host.sh  # cap the battery at 60% instead of 80%
#   sudo CHARGE_LIMIT=0 scripts/bootstrap-host.sh   # no charge cap (desktop or battery removed)
#
# The host gets only Docker and Tailscale, plus the tools the scripts in this repo use: every app
# runs in a container. On a laptop it also keeps the machine awake with the lid shut, blanks
# the screen and caps the battery charge. With PANEL_SCREEN=yes in .env it shows ./homeserver panel on
# the built-in screen. Run scripts/host-check.sh afterwards.
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "Run with sudo."; exit 1; }
user=${SUDO_USER:-}
[[ -n $user && $user != root ]] || { echo "Run with sudo from your normal user, not as root."; exit 1; }
. /etc/os-release
[[ $ID == debian ]] || { echo "Written for Debian 13, this is $PRETTY_NAME."; exit 1; }
CHARGE_LIMIT=${CHARGE_LIMIT:-80}

step() { printf '\n==> %s\n' "$*"; }
# KEY's value in .env, without the quotes around it. Nothing before ./homeserver init has made .env.
env_value() { [[ -f $repo/.env ]] || return 0; sed -n "s/^$1=//p" "$repo/.env" 2>/dev/null | tail -n1 | sed -E "s/^\"(.*)\"\$|^'(.*)'\$/\\1\\2/"; }
# A value as one single-quoted word, for the root-run scripts written below: whatever it holds, the
# shell that reads the script takes it as text.
quoted() { local q="'\\''"; printf "'%s'" "${1//\'/$q}"; }
# True when only root or you can change the file, so running it as root gives nobody else root.
owner_only() { [[ -n $(find "$1" \( -user root -o -user "$user" \) ! -perm /022) ]]; }

step "Base packages"
# --no-upgrade: a re-run only installs what's missing. Upgrading Docker restarts every container and
# upgrading Tailscale drops an SSH session over it, which kills a re-run halfway.
# Upgrades are deliberate: docs/runbook.md, "Updating".
apt-get update
apt-get install -y --no-upgrade --no-install-recommends \
  ca-certificates curl gnupg git make python3 python3-yaml openssl rsync exfatprogs fuse3 \
  unattended-upgrades apt-listchanges intel-gpu-tools htop iw nftables earlyoom systemd-zram-generator \
  smartmontools sqlite3

step "Automatic security updates"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF

step "Docker (official repository)"
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $VERSION_CODENAME stable" \
  > /etc/apt/sources.list.d/docker.list
step "Tailscale (official repository)"
curl -fsSL "https://pkgs.tailscale.com/stable/debian/$VERSION_CODENAME.noarmor.gpg" -o /usr/share/keyrings/tailscale-archive-keyring.gpg
curl -fsSL "https://pkgs.tailscale.com/stable/debian/$VERSION_CODENAME.tailscale-keyring.list" -o /etc/apt/sources.list.d/tailscale.list
apt-get update
apt-get install -y --no-upgrade docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin tailscale
systemctl enable --now docker tailscaled
usermod -aG docker "$user"

step "FUSE (Decypharr mounts Real-Debrid with it)"
echo fuse > /etc/modules-load.d/homeserver-fuse.conf
modprobe fuse

step "Intel HuC firmware (Quick Sync low-power encoding on 6th-9th gen)"
if grep -qE 'Model name:.*Intel.*i[3579]-[6-9][0-9]{3}' <<< "$(lscpu)"; then
  # Jellyfin is set to the low-power encoders; before 12th gen they need HuC, which is off by default.
  echo 'options i915 enable_guc=2' > /etc/modprobe.d/homeserver-i915.conf
  update-initramfs -u
  echo "Enabled; applied on the next boot."
else
  rm -f /etc/modprobe.d/homeserver-i915.conf
  echo "Not needed on this CPU."
fi

step "Docker waits for a working network at boot"
# Debian calls the network "online" before Wi-Fi has connected. Containers started that early
# never resolve internet names until restarted (Decypharr: "server misbehaving", debrid playback
# stalls). Wait up to 2 minutes for real DNS, then start Docker regardless.
mkdir -p /etc/systemd/system/docker.service.d
cat > /etc/systemd/system/docker.service.d/homeserver-wait-network.conf <<'EOF2'
[Service]
ExecStartPre=/bin/sh -c 'for i in $$(seq 120); do getent hosts deb.debian.org >/dev/null && exit 0; sleep 1; done; echo "No DNS after 2 minutes; starting Docker anyway"'
TimeoutStartSec=infinity
EOF2
systemctl daemon-reload
echo "Docker now starts once DNS works (at most 2 minutes after boot)."

step "Realtek Wi-Fi power saving"
if compgen -G "/sys/bus/pci/drivers/rtw_*/0000:*" >/dev/null; then
  # The rtw88 driver's deep power saving drops the connection when the server is idle.
  printf 'options rtw88_core disable_lps_deep=y\noptions rtw88_pci disable_aspm=y\n' > /etc/modprobe.d/homeserver-rtw88.conf
  echo "Turned off; applied on the next boot."
else
  rm -f /etc/modprobe.d/homeserver-rtw88.conf
  echo "No Realtek rtw88 Wi-Fi card: skipped."
fi

step "Ethernet: use the wired port when a cable is plugged in"
# The Debian installer only sets up the interface it installed over, often Wi-Fi. This adds any
# other wired port with DHCP; dhcpcd gives wired routes a lower metric, so the cable wins and
# Wi-Fi stays as the fallback. NetworkManager hosts do this on their own.
if [[ -f /etc/network/interfaces ]] && ! systemctl -q is-active NetworkManager 2>/dev/null; then
  grep -q '^source /etc/network/interfaces.d' /etc/network/interfaces ||
    echo 'source /etc/network/interfaces.d/*' >> /etc/network/interfaces
  for dev in /sys/class/net/*; do
    nic=${dev##*/}
    [[ -e $dev/device && ! -d $dev/wireless ]] || continue
    if grep -qsE "^(auto|allow-hotplug|iface) $nic\b" /etc/network/interfaces /etc/network/interfaces.d/*; then
      echo "$nic: already set up."
      continue
    fi
    printf 'allow-hotplug %s\niface %s inet dhcp\n' "$nic" "$nic" > "/etc/network/interfaces.d/homeserver-ethernet-$nic"
    # dhcpcd waits for a cable in the background; ifup itself gives up after its timeout.
    timeout 45 ifup "$nic" >/dev/null 2>&1 || true
    echo "$nic: set up; used whenever a cable is plugged in."
  done
else
  echo "Not using ifupdown: skipped."
fi

step "Wi-Fi: prefer the 5 GHz band"
# wpa_supplicant joins whichever band of the router is stronger, often 2.4 GHz, which here was a
# quarter of the speed of 5 GHz: too slow to stream a Blu-ray remux from debrid. Every 10 minutes
# this moves to the same network's 5 GHz band when it's in range and goes back if it doesn't work.
# It never pins the band, so if 5 GHz goes away the card reconnects on 2.4 GHz as before.
cat > /usr/local/sbin/homeserver-wifi-5ghz <<'EOF2'
#!/bin/sh
dev=$(ls /sys/class/net | grep '^wl' | head -n1)
[ -n "$dev" ] || exit 0
freq=$(iw dev "$dev" link | awk '/freq:/ {print int($2)}')
ssid=$(iw dev "$dev" link | sed -n 's/^\tSSID: //p')
[ -n "$ssid" ] && [ "${freq:-0}" -lt 4900 ] || exit 0
bss=$(iw dev "$dev" scan 2>/dev/null | awk -v ssid="$ssid" '
  /^BSS / {b = substr($2, 1, 17); f = 0; s = -999}
  /freq:/ {f = int($2)}
  /signal:/ {s = $2}
  /^\tSSID: / {n = $0; sub(/^\tSSID: /, "", n); if (n == ssid && f >= 4900 && s > -80) print s, b}' |
  sort -rn | head -n1 | cut -d' ' -f2)
[ -n "$bss" ] || exit 0
wpa_cli -i "$dev" bssid 0 "$bss" >/dev/null && wpa_cli -i "$dev" reassociate >/dev/null
sleep 20
gw=$(ip route show default | awk '{print $3; exit}')
# Unpin either way: the card stays on the band it joined and falls back freely if it goes away.
wpa_cli -i "$dev" bssid 0 00:00:00:00:00:00 >/dev/null
if [ "$(iw dev "$dev" link | awk '/freq:/ {print int($2)}')" -ge 4900 ] && ping -c2 -W3 "$gw" >/dev/null 2>&1; then
  echo "Moved to 5 GHz ($bss)."
else
  wpa_cli -i "$dev" reassociate >/dev/null
  echo "5 GHz ($bss) didn't work; back on the usual band."
fi
EOF2
chmod 755 /usr/local/sbin/homeserver-wifi-5ghz
cat > /etc/systemd/system/homeserver-wifi-5ghz.service <<'EOF2'
[Unit]
Description=Move Wi-Fi to the router's 5 GHz band when it's in range

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/homeserver-wifi-5ghz
EOF2
cat > /etc/systemd/system/homeserver-wifi-5ghz.timer <<'EOF2'
[Unit]
Description=Check the Wi-Fi band every 10 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=10min

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
if compgen -G '/sys/class/net/wl*' > /dev/null; then
  systemctl enable --now homeserver-wifi-5ghz.timer
  echo "Checks every 10 minutes."
else
  systemctl disable --now homeserver-wifi-5ghz.timer 2>/dev/null || true
  echo "No Wi-Fi card: skipped."
fi

step "Out-of-memory guard (earlyoom)"
# With RAM and swap nearly full the kernel can thrash for a long time before its own OOM killer
# acts: an 8 GB server once stopped answering SSH and needed a hard reboot. earlyoom stops the
# biggest process first, preferring agents (Claude Code) and sparing Docker, SSH and Tailscale.
# It acts only when available RAM is under 8% and free swap under 10% (SIGKILL at 4% and 5%).
# The network watch below sends each kill to the phone.
cat > /etc/default/earlyoom <<'EOF2'
# Written by scripts/bootstrap-host.sh.
EARLYOOM_ARGS="-m 8,4 -s 10,5 -r 3600 --prefer ^(claude|node)$ --avoid ^(dockerd|containerd|containerd-shim|sshd|tailscaled|systemd|systemd-journal|systemd-logind|postgres)$"
EOF2
systemctl enable earlyoom
systemctl restart earlyoom
echo "earlyoom: $(systemctl is-active earlyoom)."

step "Reboot after a kernel crash or a total hang"
# Left alone, Linux stays stopped after a fatal error, and a core stuck for good only leaves a line in
# the log. Both now end in a reboot. -e skips a setting this kernel lacks.
cat > /etc/sysctl.d/90-homeserver-reboot.conf <<'EOF2'
# Written by scripts/bootstrap-host.sh.
kernel.panic = 10
-kernel.hardlockup_panic = 1
EOF2
sysctl -e -q -p /etc/sysctl.d/90-homeserver-reboot.conf
# When not even that runs, only the machine's watchdog chip is left. systemd tells it every
# minute that it is alive; after 2 to 4 minutes of silence (some chips count twice) the chip reboots the
# machine. The phone then hears "Server restarted after a power cut or crash". A machine without the
# chip ignores this.
# Only one program can hold the chip, so one that another program already feeds is left to it.
watchdog_on() { [[ $(cat /sys/class/watchdog/watchdog0/state 2>/dev/null) == active ]]; }
# Some chips say "active" and never reboot anything: only a counter seen moving is trusted.
watchdog_counts() {
  local first now
  first=$(cat /sys/class/watchdog/watchdog0/timeleft 2>/dev/null) || return 1
  for _ in 1 2 3 4 5; do
    sleep 1
    now=$(cat /sys/class/watchdog/watchdog0/timeleft 2>/dev/null) || return 1
    [[ $now == "$first" ]] || return 0
  done
  return 1
}
if [[ ! -f /etc/systemd/system.conf.d/homeserver-watchdog.conf ]] && watchdog_on; then
  echo "Another program already uses it: left as it is."
else
  mkdir -p /etc/systemd/system.conf.d
  cat > /etc/systemd/system.conf.d/homeserver-watchdog.conf <<'EOF2'
# Written by scripts/bootstrap-host.sh.
[Manager]
RuntimeWatchdogSec=2min
EOF2
  systemctl daemon-reexec  # reads system.conf again; services keep running
  if ! watchdog_on; then echo "On for kernel crashes. No hardware watchdog in use: a machine that freezes whole needs someone to restart it."
  elif ! watchdog_counts; then echo "On for kernel crashes. The hardware watchdog's counter wasn't seen moving, so if the machine freezes whole, someone may have to restart it."
  else echo "On, with the hardware watchdog."; fi
fi

step "Compressed swap in RAM (zram)"
# 8 GB of RAM runs the stack about 2 GB into swap, and at times it reads swap back hard (216 GB in
# 39 hours, measured). zram keeps swapped-out memory compressed in RAM (zstd, about 3:1), which
# is far faster than the SSD and spares it. It holds up to half the RAM's size before compression
# and is used first; the disk swap partition (priority -2) stays as the overflow.
cat > /etc/systemd/zram-generator.conf <<'EOF2'
# Written by scripts/bootstrap-host.sh.
[zram0]
zram-size = ram / 2
compression-algorithm = zstd
swap-priority = 100
EOF2
# No read-ahead (it helps a disk, not RAM), and swap a little more readily now that it's cheap.
cat > /etc/sysctl.d/90-homeserver-zram.conf <<'EOF2'
# Written by scripts/bootstrap-host.sh.
vm.page-cluster = 0
vm.swappiness = 100
EOF2
sysctl -q --system
systemctl daemon-reload
# Installing the package already set zram up with the kernel's default compression (lz4), before
# this config existed. Restarting moves what's in zram back into RAM, so only while it holds little
# (on the first run, nothing); otherwise it switches at the next boot.
systemctl start systemd-zram-setup@zram0.service
if ! grep -q '\[zstd\]' /sys/block/zram0/comp_algorithm; then
  if [ "$(awk '{print $1}' /sys/block/zram0/mm_stat)" -lt $((256 * 1024 * 1024)) ]; then
    # Not a restart of the setup unit: that starts the swap on it several times over, systemd refuses
    # ("start request repeated too quickly") and the device stays busy, with no swap until a reboot.
    systemctl stop dev-zram0.swap systemd-zram-setup@zram0.service
    systemctl reset-failed dev-zram0.swap systemd-zram-setup@zram0.service 2>/dev/null || true
    systemctl start dev-zram0.swap
  else
    echo "zram switches to zstd at the next boot (it holds too much to restart now)."
  fi
fi
echo "Swap: $(swapon --noheadings --show=NAME,SIZE,PRIO | tr '\n' ' ')"

step "Firewall: TSDProxy's dashboard only from this machine, CI jobs only to the internet"
# Before the network watch: a new one that finds only the rules from before would alert.
# TSDProxy runs on the host network and, in Docker, listens on every address whatever its config
# says. This drops its dashboard port unless the connection comes from this machine. Its own
# table, so it never touches Docker's rules; nftables.service stays off (it would flush them).
# The CI runner's containers (stacks/ci-runner, bridges named hs-ci…) run code from a repository:
# nothing from them reaches this machine, the home network, the tailnet or the other containers.
# The page friends ask from (stacks/friends, bridge hs-public) is on the internet: it answers the proxy, and
# opens nothing on this machine. Docker already keeps it from everything else.
# No container opens an app's tailnet page (port 443 of its address): the page would take it for the server,
# which the tailnet lets in everywhere. Apps call each other inside Docker. Other ports stay open, for the
# offsite copy (8000), and so do the replies to tailnet devices, which go to other ports. Only Tailscale's own
# addresses: with an exit node, everything the containers send to the internet leaves by tailscale0 too.
# Not "ct direction original", to spare a client that calls from port 443: a container could fake such a call.
# The Docker API proxy that TSDProxy and Beszel's agent read (stacks/core, port 2375) shows every container's
# environment, passwords included, and a loopback port is open to every user of this machine. Only
# root (Docker's own port forwarder), you and PUID (the agent's user) may connect to it.
repo=$(cd "$(dirname "$0")/.." && pwd)
puid=$(env_value PUID)
[[ $puid =~ ^[0-9]+$ && $puid != "$(id -u "$user")" ]] || puid=
cat > /etc/homeserver-firewall.nft <<EOF2
#!/usr/sbin/nft -f
# Written by scripts/bootstrap-host.sh.
define docker_api_users = { 0, $(id -u "$user")${puid:+, $puid} }
EOF2
cat >> /etc/homeserver-firewall.nft <<'EOF2'
table inet homeserver
delete table inet homeserver
table inet homeserver {
  chain input {
    type filter hook input priority filter; policy accept;
    tcp dport 8080 iifname != "lo" drop
    iifname "hs-ci*" drop
    iifname "hs-public*" ct state new drop
  }
  chain forward {
    type filter hook forward priority filter; policy accept;
    iifname "hs-ci*" ip daddr { 10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16 } drop
    iifname "hs-ci*" ip6 daddr { fc00::/7, fe80::/10 } drop
    oifname "tailscale0" ip daddr 100.64.0.0/10 tcp dport 443 drop
    oifname "tailscale0" ip6 daddr fd7a:115c:a1e0::/48 tcp dport 443 drop
  }
  chain output {
    type filter hook output priority filter; policy accept;
    tcp dport 2375 meta skuid != $docker_api_users reject with tcp reset
  }
}
EOF2
# Before Docker, but Docker doesn't require it: rules that don't load (a new kernel without a module, a
# syntax error) would leave a machine with no screen without any app, the phone alerts included, to close
# ports that only the home network, this machine's users and CI jobs reach. The network watch below looks
# every minute instead: it loads what is missing and alerts the phone when it can't.
cat > /etc/systemd/system/homeserver-firewall.service <<'EOF2'
[Unit]
Description=Homeserver firewall rules (TSDProxy dashboard only from this machine, CI jobs only to the internet)
Before=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f /etc/homeserver-firewall.nft

[Install]
WantedBy=multi-user.target
EOF2
systemctl daemon-reload
systemctl enable homeserver-firewall.service
systemctl restart homeserver-firewall.service
echo "Port 8080 now only answers on this machine, CI jobs only reach the internet, no container opens a tailnet page, and only root and $user${puid:+ and user $puid (PUID, the apps)} reach the Docker API proxy."

step "Network watch: phone alerts when the server leaves Ethernet"
# Every minute: on Ethernet, on Wi-Fi or offline, whether the Wi-Fi fallback is connected,
# whether the firewall rules above are loaded, whether the disks from scripts/mount-disk.sh (nofail
# entries under /srv) are mounted, and whether one of them or / is over 85% full (cleared again below
# 80%, so it doesn't flap). The backup disk is watched apart from the rest, so a fuller system disk
# doesn't hide it.
# Each problem goes to the ntfy topic (the phone app) and its "back" message replaces it; boots and
# reboots go to the server log topic, so a power cut or a loose cable doesn't go unnoticed. Messages
# sent while offline wait in ntfy until it's back.
topic=$(env_value NTFY_TOPIC)
logtopic=$(env_value NTFY_LOG_TOPIC)
backupdir=$(env_value BACKUP_DRIVE_DIR)
# Fixed here, so a Wi-Fi card that vanishes (its driver failed to start) counts as down.
wifi=$(compgen -G '/sys/class/net/wl*' | head -n1 || true)
wifi=${wifi##*/}
cat > /usr/local/sbin/homeserver-netwatch <<EOF2
#!/bin/sh
topic=$(quoted "${topic:-homeserver}")
logtopic=$(quoted "${logtopic:-homeserver-log}")
wifi=$(quoted "$wifi")
backupdir=$(quoted "${backupdir%/}")
EOF2
cat >> /usr/local/sbin/homeserver-netwatch <<'EOF2'
state_file=/run/homeserver-netwatch
# Left by a clean shutdown, so the next boot can tell it apart from a power cut or a crash.
clean_file=/var/lib/homeserver-netwatch-clean
# title, message, priority (1-5), tags, [topic], [id: a later message with the same id replaces it]
notify() {
  ip=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' ntfy 2>/dev/null)
  [ -n "$ip" ] && curl -fsS -m 10 -H "Title: $1" -H "Priority: $3" -H "Tags: $4" ${6:+-H "X-Sequence-ID: $6"} \
    -d "$2" "http://$ip:8080/${5:-$topic}" >/dev/null
}
if [ "$1" = shutdown ]; then
  echo poweroff > "$clean_file"
  if systemctl list-jobs --no-legend | awk '$2 == "reboot.target" {f = 1} END {exit !f}'; then
    echo reboot > "$clean_file"
    notify "Server rebooting" "Back in a few minutes; \"Server started\" follows." 2 arrows_counterclockwise "$logtopic"
  else
    notify "Server shutting down" "Nothing plays until someone turns it on again." 4 warning "$topic" power
  fi
  exit 0
fi
dev=$(ip route show default | awk '{print $5; exit}')
if [ -z "$dev" ]; then link=offline
elif [ -d "/sys/class/net/$dev/wireless" ]; then link=wifi
else link=ethernet; fi
[ -n "$wifi" ] || wifi=$(ls /sys/class/net | grep '^wl' | head -n1)
read -r prev_link prev_backup prev_disks prev_space prev_bspace prev_firewall 2>/dev/null < "$state_file" || true
backup=ok
if [ "$link" = ethernet ] && [ -n "$wifi" ] && [ "$(cat "/sys/class/net/$wifi/operstate")" != up ]; then
  # Report it only if it's still down a minute later, and try to reconnect meanwhile.
  case $prev_backup in pending|down) backup=down ;; *) backup=pending ;; esac
  wpa_cli -i "$wifi" reconnect >/dev/null 2>&1
fi
missing=$(awk '$2 ~ "^/srv/" && $4 ~ /nofail/ {print $2}' /etc/fstab | while read -r dir; do
  dir=$(printf '%b' "$dir"); mountpoint -q "$dir" || printf '%s ' "$dir"; done)
disks=ok; [ -z "$missing" ] || disks=missing
# The firewall rules, which only root can list. Missing ones (the unit failed at boot, or something flushed
# them, which can leave the table there and empty) are loaded again here; what doesn't load is an alert, and
# leaves the unit failed for doctor to see.
loaded() {
  rules=$(nft list table inet homeserver 2>/dev/null)
  for rule in 'tcp dport 8080 iifname != "lo" drop' 'iifname "hs-ci*" drop' 'iifname "hs-public*" ct state new drop' 'iifname "hs-ci*" ip daddr' \
      'iifname "hs-ci*" ip6 daddr' 'tcp dport 2375 meta skuid' \
      'oifname "tailscale0" ip daddr 100.64.0.0/10 tcp dport 443 drop' \
      'oifname "tailscale0" ip6 daddr fd7a:115c:a1e0::/48 tcp dport 443 drop'; do
    case $rules in *"$rule"*) ;; *) return 1 ;; esac
  done
}
firewall=ok
loaded || { systemctl restart homeserver-firewall.service >/dev/null 2>&1; loaded; } || firewall=missing
# / and the mounted /srv disks, fullest first: "<percent> <GB free> <mount point>".
usage=$(awk '$2 ~ "^/srv/" && $4 ~ /nofail/ {print $2}' /etc/fstab | while read -r dir; do
  dir=$(printf '%b' "$dir"); mountpoint -q "$dir" && echo "$dir"; done | xargs -d '\n' df -P / 2>/dev/null |
  awk 'NR > 1 {sub("%", "", $5); print $5, int($4 / 1048576), $6}' | sort -rn)
# The backup disk has its own alerts: as "the fullest disk" it would stay unseen behind a fuller one.
fullest=$(echo "$usage" | awk -v b="$backupdir" '$3 != b' | head -n1)
bfullest=$(echo "$usage" | awk -v b="$backupdir" 'b != "" && $3 == b' | head -n1)
# space_alert "<percent> <GB free> <mount>" <state before> <85% advice> <under 20 GB advice> <fine again> <id> <name>
# sets $space: ok, full (85%, until it is back under 80%) or low (under 20 GB free, until 25 GB).
space_alert() {
  used=${1%% *}
  free=${1#* }; free=${free%% *}
  case $2 in full|low) limit=80 ;; *) limit=85 ;; esac
  case $2 in low) floor=25 ;; *) floor=20 ;; esac
  space=ok; [ "${used:-0}" -ge "$limit" ] && space=full
  # The 85% alert fires once, so a second, louder one before the disk really fills.
  [ "$space" = full ] && [ "${free:-0}" -lt "$floor" ] && space=low
  if [ "$space" = low ] && [ "$2" != low ]; then
    notify "$7 almost full: ${free} GB left" "${1##* } has only ${free} GB free. $4" 5 rotating_light "$topic" "$6" || exit 0
  elif [ "$space" = full ] && [ "$2" != full ] && [ "$2" != low ]; then
    notify "$7 ${used}% full" "${1##* } is ${used}% full. $3" 4 warning "$topic" "$6" || exit 0
  elif [ "$space" = ok ] && { [ "$2" = full ] || [ "$2" = low ]; }; then
    notify "$7 space is fine again" "$5" 2 white_check_mark "$topic" "$6" || exit 0
  fi
}
if [ -z "$prev_link" ]; then
  if [ -e "$clean_file" ]; then
    notify "Server started" "On $link." 2 arrows_counterclockwise "$logtopic" || exit 0
    # After a shutdown (not a reboot), this replaces its "Server shutting down".
    if [ "$(cat "$clean_file")" = poweroff ]; then
      notify "Server is on again" "Started on $link." 2 white_check_mark "$topic" power || exit 0
    fi
  else
    notify "Server restarted after a power cut or crash" "It's on again ($link), and everything starts by itself. It wasn't shut down cleanly, so check nothing is missing." 4 warning "$topic" power || exit 0
  fi
  rm -f "$clean_file"
elif [ "$link" != "$prev_link" ]; then
  case $link in
    ethernet) notify "Server back on Ethernet" "Its cable connection works again." 2 white_check_mark "$topic" link ;;
    wifi) notify "Server on Wi-Fi" "Its Ethernet connection is gone (cable or router port). Everything still works, but big files may stutter." 4 warning "$topic" link ;;
    offline) notify "Server was offline" "No network on Ethernet or Wi-Fi; nothing played from outside meanwhile." 5 rotating_light "$topic" link ;;
  esac || exit 0
fi
if [ "$firewall" = missing ] && [ "$prev_firewall" != missing ]; then
  notify "The server's firewall rules aren't loaded" "Everything runs, but your home network can open the proxy's own page (port 8080), every user of the server can read the apps' passwords (port 2375), an app that is broken into can open the others' tailnet pages, and CI jobs can reach your home network. On the server, sudo journalctl -u homeserver-firewall says why; sudo scripts/bootstrap-host.sh writes and loads them again." 5 rotating_light "$topic" firewall || exit 0
elif [ "$firewall" = ok ] && [ "$prev_firewall" = missing ]; then
  notify "The server's firewall rules are loaded again" "Its ports are closed as before." 2 white_check_mark "$topic" firewall || exit 0
fi
if [ "$backup" = down ] && [ "$prev_backup" != down ]; then
  notify "Wi-Fi fallback down" "Nothing changes for now, but if the cable comes out the server goes offline. If it stays down, a reboot usually fixes it." 3 warning "$topic" wifi || exit 0
elif [ "$backup" = ok ] && [ "$prev_backup" = down ]; then
  notify "Wi-Fi fallback works again" "The server can fall back to Wi-Fi again." 2 white_check_mark "$topic" wifi || exit 0
fi
if [ "$disks" = missing ] && [ "$prev_disks" != missing ]; then
  notify "Disk missing: ${missing% }" "It isn't mounted (unplugged or failing), so backups to it are paused." 4 warning "$topic" disks || exit 0
elif [ "$disks" = ok ] && [ "$prev_disks" = missing ]; then
  notify "Disks back" "All disks are mounted again; backups carry on." 2 white_check_mark "$topic" disks || exit 0
fi
# The backup disk holds only snapshots: downloads and Docker images free nothing there. Nor do old
# snapshots, as a rule: files that don't change are stored once however many snapshots list them.
snapshots_tip="It holds only backups. Backrest shows which plan takes the space: back up less of it, or move the backups to a bigger disk. Keeping fewer old copies frees little when the files rarely change."
space_alert "$bfullest" "$prev_bspace" "$snapshots_tip" "When it fills, new backups fail. $snapshots_tip" \
  "The backup disk is below 80% again." backup-space "Backup disk"
bspace=$space
others="Every disk"; [ "$bspace" = ok ] || others="Every disk but the backup disk"
space_alert "$fullest" "$prev_space" \
  "aMule pauses below 50 GB free. Old downloads, Docker images (docker system prune) and backups are the usual space." \
  "When it fills, backups and the services' databases fail. Free some space now: old downloads, Docker images (docker system prune), the library." \
  "$others is below 80% again." space Disk
# earlyoom's kills since the last run, read from its log (it has no network to send them itself).
journalctl -q -u earlyoom --cursor-file=/var/lib/homeserver-netwatch-oom.cursor -o cat 2>/dev/null |
  sed -n 's/^sending SIG[A-Z]* to process [0-9]* uid [0-9]* "\([^"]*\)".*/\1/p' | sort -u |
  while read -r name; do
    notify "The server ran out of memory" "RAM and swap ran out, so earlyoom stopped $name to keep the server responsive. A container restarts by itself; an agent needs resuming." 4 warning
  done
echo "$link $backup $disks $space $bspace $firewall" > "$state_file"
EOF2
chmod 755 /usr/local/sbin/homeserver-netwatch
cat > /etc/systemd/system/homeserver-netwatch.service <<'EOF2'
[Unit]
Description=Phone alerts when the server's network changes
After=docker.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/homeserver-netwatch
EOF2
cat > /etc/systemd/system/homeserver-netwatch.timer <<'EOF2'
[Unit]
Description=Check the server's network every minute

[Timer]
OnBootSec=1min
OnUnitActiveSec=1min

[Install]
WantedBy=timers.target
EOF2
# Its stop runs at shutdown before Docker's, while the ntfy container is still up.
cat > /etc/systemd/system/homeserver-netwatch-shutdown.service <<'EOF2'
[Unit]
Description=Phone alert when the server shuts down or reboots
After=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/true
ExecStop=/usr/local/sbin/homeserver-netwatch shutdown
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
EOF2
# The first boot after installing this isn't an unexpected stop.
[ -s /run/homeserver-netwatch ] || touch /var/lib/homeserver-netwatch-clean
systemctl daemon-reload
systemctl enable --now homeserver-netwatch.timer homeserver-netwatch-shutdown.service
echo "Alerts go to the ntfy topic ${topic:-homeserver}."

step "Jellyfin report: what shared users watched, daily on the phone"
# scripts/jellyfin-report.py, as the repo's owner (it needs the docker group, not root). It sends
# nothing unless JELLYFIN_REPORT_USERS is set in .env.
owner=$(stat -c %U "$repo")
cat > /etc/systemd/system/homeserver-jellyfin-report.service <<EOF2
[Unit]
Description=Phone summary of what shared Jellyfin users watched
After=docker.service

[Service]
Type=oneshot
User=$owner
ExecStart="$repo/scripts/jellyfin-report.py"
EOF2
cat > /etc/systemd/system/homeserver-jellyfin-report.timer <<'EOF2'
[Unit]
Description=Daily Jellyfin report at 09:00

[Timer]
OnCalendar=*-*-* 09:00
Persistent=true

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-jellyfin-report.timer
echo "Daily at 09:00 for: $(sed -n 's/^JELLYFIN_REPORT_USERS=//p' "$repo/.env" 2>/dev/null | tail -n1 | grep . || echo 'nobody yet (set JELLYFIN_REPORT_USERS)')."

step "Background services: the phone hears when one of them fails"
# A drop-in for every service whose name starts with "homeserver-" (systemd reads homeserver-.service.d
# for them all), those of local/host.sh too. The unit it starts has another kind of name, so its own
# failure starts nothing. scripts/service-failed.py says when it sends.
cat > /etc/systemd/system/failed-homeserver@.service <<EOF2
[Unit]
Description=Phone notice that %i failed
After=docker.service

[Service]
Type=oneshot
User=$owner
StateDirectory=homeserver-failed
ExecStart="$repo/scripts/service-failed.py" %i
TimeoutStartSec=25min
EOF2
mkdir -p /etc/systemd/system/homeserver-.service.d
cat > /etc/systemd/system/homeserver-.service.d/on-failure.conf <<'EOF2'
[Unit]
OnFailure=failed-homeserver@%n.service
EOF2
systemctl daemon-reload

step "Offsite backup: a phone alert when the copy in another building falls behind"
# scripts/offsite-backup.py watch every hour, as the repo's owner. It does nothing unless
# OFFSITE_REPO_URL is set in .env; whether it has alerted is kept in the StateDirectory.
cat > /etc/systemd/system/homeserver-offsite-watch.service <<EOF2
[Unit]
Description=Phone alert when the offsite copy of the backups is older than its limit
After=docker.service
# ./homeserver init makes it, after this script.
ConditionPathExists=$repo/.env

[Service]
Type=oneshot
User=$owner
StateDirectory=homeserver-offsite-watch
ExecStart="$repo/scripts/offsite-backup.py" watch
EOF2
cat > /etc/systemd/system/homeserver-offsite-watch.timer <<'EOF2'
[Unit]
Description=Check the offsite backup's age every hour

[Timer]
OnBootSec=15min
OnUnitActiveSec=1h

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-offsite-watch.timer

step "Backups: a phone alert when one fails or falls behind"
# scripts/backup-watch.py watch every hour, as the repo's owner. What it has alerted about is kept
# in the StateDirectory.
cat > /etc/systemd/system/homeserver-backup-watch.service <<EOF2
[Unit]
Description=Phone alert when a backup fails or none finished within its limit
After=docker.service

[Service]
Type=oneshot
User=$owner
StateDirectory=homeserver-backup-watch
ExecStart="$repo/scripts/backup-watch.py" watch
EOF2
cat > /etc/systemd/system/homeserver-backup-watch.timer <<'EOF2'
[Unit]
Description=Check the backups every hour

[Timer]
OnBootSec=20min
OnUnitActiveSec=1h

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-backup-watch.timer

# scripts/bank-watch.py watch every hour, as the repo's owner (the docker group, to read Sure's
# database). Without the finance module it finds no database and says nothing.
cat > /etc/systemd/system/homeserver-bank-watch.service <<EOF2
[Unit]
Description=Phone alert when a bank stops syncing in Sure or its consent is about to end
After=docker.service

[Service]
Type=oneshot
User=$owner
StateDirectory=homeserver-bank-watch
ExecStart="$repo/scripts/bank-watch.py" watch
EOF2
cat > /etc/systemd/system/homeserver-bank-watch.timer <<'EOF2'
[Unit]
Description=Check Sure's bank syncs every hour

[Timer]
OnBootSec=25min
OnUnitActiveSec=1h

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-bank-watch.timer

step "Music: a wanted track is swapped for its lossless copy when Soulseek delivers it"
# scripts/music-upgrade.py sync every 10 minutes, as the repo's owner (the docker group, to run beets
# in the soulbeet container). With nothing wanted, or without the music-requests module, it reads
# one file and stops.
cat > /etc/systemd/system/homeserver-music-upgrade.service <<EOF2
[Unit]
Description=File the lossless copies of wanted tracks that slskd finished
After=docker.service

[Service]
Type=oneshot
User=$owner
ExecStart="$repo/scripts/music-upgrade.py" sync
EOF2
cat > /etc/systemd/system/homeserver-music-upgrade.timer <<'EOF2'
[Unit]
Description=Look at the wanted lossless copies every 10 minutes

[Timer]
OnBootSec=10min
OnUnitActiveSec=10min

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
# An order from the share page (services/music-share) is done at once, not at the next pass.
cat > /etc/systemd/system/homeserver-music-upgrade.path <<EOF2
[Unit]
Description=Do what was asked about a better copy as soon as it is asked

[Path]
PathExistsGlob=$(env_value APPDATA_DIR | grep . || echo /srv/appdata)/music-sync/inbox/*.better
Unit=homeserver-music-upgrade.service

[Install]
WantedBy=paths.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-music-upgrade.timer homeserver-music-upgrade.path

step "Music: a playlist follows its link, and what you add to the link is downloaded"
# scripts/music-sync.py sync every 15 minutes, as the repo's owner. With no link followed it reads
# one file and stops.
cat > /etc/systemd/system/homeserver-music-sync.service <<EOF2
[Unit]
Description=Fetch what was added to the playlist links that are followed
After=docker.service

[Service]
Type=oneshot
User=$owner
ExecStart="$repo/scripts/music-sync.py" sync
EOF2
cat > /etc/systemd/system/homeserver-music-sync.timer <<'EOF2'
[Unit]
Description=Look at the followed playlist links every 15 minutes

[Timer]
OnBootSec=12min
OnUnitActiveSec=15min

[Install]
WantedBy=timers.target
EOF2
# A link shared from a phone (services/music-share) is followed at once, not at the next pass.
cat > /etc/systemd/system/homeserver-music-sync.path <<EOF2
[Unit]
Description=Follow a playlist link as soon as it is shared

[Path]
PathChanged=$(env_value APPDATA_DIR | grep . || echo /srv/appdata)/music-sync/inbox
Unit=homeserver-music-sync.service

[Install]
WantedBy=paths.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-music-sync.timer homeserver-music-sync.path

step "Friends: the accounts you approve on the friends page"
# scripts/friends.py apply when a page leaves a file, and every 5 minutes, as the repo's owner. Without
# the friends module it stops at once.
cat > /etc/systemd/system/homeserver-friends.service <<EOF2
[Unit]
Description=Make or remove the accounts of the friends you answered
After=docker.service
# ./homeserver init makes it, after this script.
ConditionPathExists=$repo/.env
# The public form can leave files as fast as it likes: that never stops your answers from being done.
StartLimitIntervalSec=0

[Service]
Type=oneshot
User=$owner
ExecStart="$repo/scripts/friends.py" apply
EOF2
cat > /etc/systemd/system/homeserver-friends.timer <<'EOF2'
[Unit]
Description=Look at the friends page every 5 minutes

[Timer]
OnBootSec=3min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
EOF2
friends_dir=$(env_value APPDATA_DIR | grep . || echo /srv/appdata)/friends
cat > /etc/systemd/system/homeserver-friends.path <<EOF2
[Unit]
Description=Act on a friend's request or your answer as soon as it is there

[Path]
PathChanged=$friends_dir/requests
PathChanged=$friends_dir/decisions
Unit=homeserver-friends.service

[Install]
WantedBy=paths.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-friends.timer homeserver-friends.path

step "Jellyfin alerts: shared users connecting, disconnecting and playing, as it happens"
# scripts/jellyfin-alerts.py every minute, as the repo's owner. It sends nothing unless
# JELLYFIN_ALERT_USERS is set in .env; its place in the activity log is kept in the StateDirectory.
cat > /etc/systemd/system/homeserver-jellyfin-alerts.service <<EOF2
[Unit]
Description=Phone alerts when shared Jellyfin users watch something, or can't play it or sign in
After=docker.service
# ./homeserver init makes it, after this script.
ConditionPathExists=$repo/.env

[Service]
Type=oneshot
User=$owner
StateDirectory=homeserver-jellyfin-alerts
ExecStart="$repo/scripts/jellyfin-alerts.py"
EOF2
cat > /etc/systemd/system/homeserver-jellyfin-alerts.timer <<'EOF2'
[Unit]
Description=Check Jellyfin's activity log every minute

[Timer]
OnBootSec=2min
OnUnitActiveSec=1min

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-jellyfin-alerts.timer
echo "Live alerts for: $(sed -n 's/^JELLYFIN_ALERT_USERS=//p' "$repo/.env" 2>/dev/null | tail -n1 | grep . || echo 'nobody yet (set JELLYFIN_ALERT_USERS)')."

step "Jellyfin messages: what you leave for someone pops up in their app"
# scripts/jellyfin-message.py deliver every minute, as the repo's owner. The messages wait in the
# StateDirectory, one file each; make jellyfin-message adds them.
cat > /etc/systemd/system/homeserver-jellyfin-message.service <<EOF2
[Unit]
Description=Show waiting messages in the Jellyfin app of whoever they're for
After=docker.service

[Service]
Type=oneshot
User=$owner
StateDirectory=homeserver-jellyfin-message
ExecStart="$repo/scripts/jellyfin-message.py" deliver
EOF2
cat > /etc/systemd/system/homeserver-jellyfin-message.timer <<'EOF2'
[Unit]
Description=Check every minute if a waiting Jellyfin message can go

[Timer]
OnBootSec=2min
OnUnitActiveSec=1min

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-jellyfin-message.timer

step "Debrid mount: services left on Decypharr's old mount are restarted"
# scripts/mount-watch.py every two minutes, as the repo's owner (the docker group): after Decypharr
# restarts, Jellyfin and the *arrs keep its dead mount until they're restarted.
cat > /etc/systemd/system/homeserver-mount-watch.service <<EOF2
[Unit]
Description=Restart the services left on a dead debrid mount, and tell the phone
After=docker.service

[Service]
Type=oneshot
User=$owner
StateDirectory=homeserver-mount-watch
ExecStart="$repo/scripts/mount-watch.py"
EOF2
cat > /etc/systemd/system/homeserver-mount-watch.timer <<'EOF2'
[Unit]
Description=Check the debrid mount in each service every two minutes

[Timer]
OnBootSec=3min
OnUnitActiveSec=2min

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-mount-watch.timer

step "Disk health: the phone hears when a disk starts failing"
# scripts/disk-health.py every hour, as the repo's owner: smartctl reads a disk with the disk group
# (the device files) and two capabilities (CAP_SYS_RAWIO for SATA and USB, CAP_SYS_ADMIN for NVMe),
# so nothing of the repo's runs as root. Debian starts smartd with the package; it would only mail
# root, and this check is the one that tells the phone.
systemctl disable --now smartmontools.service 2>/dev/null || true
cat > /etc/systemd/system/homeserver-disk-health.service <<EOF2
[Unit]
Description=Phone alerts when a disk's S.M.A.R.T. data says it is failing
After=docker.service

[Service]
Type=oneshot
User=$owner
SupplementaryGroups=disk
AmbientCapabilities=CAP_SYS_RAWIO CAP_SYS_ADMIN
StateDirectory=homeserver-disk-health
ExecStart="$repo/scripts/disk-health.py"
EOF2
cat > /etc/systemd/system/homeserver-disk-health.timer <<'EOF2'
[Unit]
Description=Check every disk's health every hour

[Timer]
OnBootSec=5min
OnUnitActiveSec=1h

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-disk-health.timer

step "Sign-in alerts: the phone hears of a new device, root or a burst of failed sign-ins over SSH"
# scripts/sign-in-watch.py every two minutes, as the repo's owner: the systemd-journal group reads what
# OpenSSH and Tailscale SSH write there, so nothing of the repo's runs as root.
cat > /etc/systemd/system/homeserver-sign-in-watch.service <<EOF2
[Unit]
Description=Phone alerts for SSH sign-ins from a new source, as root, or failing in a burst

[Service]
Type=oneshot
User=$owner
SupplementaryGroups=systemd-journal
StateDirectory=homeserver-sign-in-watch
ExecStart="$repo/scripts/sign-in-watch.py"
EOF2
cat > /etc/systemd/system/homeserver-sign-in-watch.timer <<'EOF2'
[Unit]
Description=Check the SSH sign-ins every two minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=2min

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-sign-in-watch.timer

step "Site block alerts: the phone hears when networks block a website's addresses"
# scripts/site-block-watch.py every five minutes, as the repo's owner (the docker group, to find the
# warp container). It does nothing unless SITE_BLOCK_HOSTS is set in .env; an open block and the log
# of past ones are kept in the StateDirectory.
cat > /etc/systemd/system/homeserver-site-block-watch.service <<EOF2
[Unit]
Description=Phone messages when networks block a website's addresses
After=docker.service

[Service]
Type=oneshot
User=$owner
StateDirectory=homeserver-site-block-watch
ExecStart="$repo/scripts/site-block-watch.py"
EOF2
cat > /etc/systemd/system/homeserver-site-block-watch.timer <<'EOF2'
[Unit]
Description=Check every five minutes whether a website's addresses are blocked

[Timer]
OnBootSec=3min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-site-block-watch.timer
echo "Site block alerts: $(grep -q '^SITE_BLOCK_HOSTS=.' "$repo/.env" 2>/dev/null && echo 'watched' || echo 'not set up (set SITE_BLOCK_HOSTS)')."

step "Site deploys: the phone hears when a website goes live, or fails to"
# scripts/site-deploy-watch.py every five minutes, as the repo's owner. It does nothing unless
# SITE_DEPLOY_PROJECT is set in .env; the last deployment it told is kept in the StateDirectory.
cat > /etc/systemd/system/homeserver-site-deploy-watch.service <<EOF2
[Unit]
Description=Phone messages when a website on Cloudflare Pages goes live or fails to
After=docker.service

[Service]
Type=oneshot
User=$owner
StateDirectory=homeserver-site-deploy-watch
ExecStart="$repo/scripts/site-deploy-watch.py"
EOF2
cat > /etc/systemd/system/homeserver-site-deploy-watch.timer <<'EOF2'
[Unit]
Description=Ask Cloudflare about a website's deploys every five minutes

[Timer]
OnBootSec=4min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-site-deploy-watch.timer
echo "Site deploys: $(grep -q '^SITE_DEPLOY_PROJECT=.' "$repo/.env" 2>/dev/null && echo 'watched' || echo 'not set up (set SITE_DEPLOY_ACCOUNT, SITE_DEPLOY_PROJECT and SITE_DEPLOY_TOKEN)')."

step "Pet feeder alerts: the phone hears about a missed meal, an error, no food or the feeder offline"
# scripts/feeder-watch.py every five minutes, as the repo's owner (the docker group, to find the Home
# Assistant container). It does nothing unless PET_FEEDER_HA_TOKEN and one of the feeder's entities
# are set in .env; what it already told is kept in the StateDirectory.
cat > /etc/systemd/system/homeserver-feeder-watch.service <<EOF2
[Unit]
Description=Phone alerts when a pet feeder misses a meal, reports an error, runs out of food or goes offline
After=docker.service

[Service]
Type=oneshot
User=$owner
StateDirectory=homeserver-feeder-watch
ExecStart="$repo/scripts/feeder-watch.py"
EOF2
cat > /etc/systemd/system/homeserver-feeder-watch.timer <<'EOF2'
[Unit]
Description=Read the pet feeder every five minutes

[Timer]
OnBootSec=3min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-feeder-watch.timer
echo "Pet feeder alerts: $(grep -q '^PET_FEEDER_HA_TOKEN=.' "$repo/.env" 2>/dev/null || [[ -f $repo/local/feeder.py ]] && echo 'watched' || echo 'not set up (docs/examples.md, "Pet feeder alerts")')."

step "Updates: each new version goes live by itself, rolled back if unhealthy"
# scripts/deploy.py every five minutes, as the repo's owner: pulls the next version of UPDATE_CHANNEL
# (releases, or the `deployable` branch CI moves on main), applies what changed, and reports to the
# phone. The timer does nothing unless AUTO_UPDATE=yes in .env (./homeserver update --auto on).
cat > /etc/systemd/system/homeserver-deploy.service <<EOF2
[Unit]
Description=Update to the next version CI has passed
After=docker.service network-online.target

[Service]
Type=oneshot
User=$owner
StateDirectory=homeserver-deploy
ExecStart="$repo/scripts/deploy.py"
TimeoutStartSec=30min
EOF2
cat > /etc/systemd/system/homeserver-deploy.timer <<'EOF2'
[Unit]
Description=Look for a new version every five minutes

[Timer]
OnBootSec=10min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-deploy.timer

step "Docker space: replaced images and old build cache are removed weekly"
# scripts/docker-prune.py on Sundays at 05:00, as the repo's owner. It shares the updates' state
# folder, to hold their lock: it never runs next to an update or its rollback.
cat > /etc/systemd/system/homeserver-docker-prune.service <<EOF2
[Unit]
Description=Remove Docker images no container uses and old build cache
After=docker.service

[Service]
Type=oneshot
User=$owner
StateDirectory=homeserver-deploy
ExecStart="$repo/scripts/docker-prune.py"
EOF2
cat > /etc/systemd/system/homeserver-docker-prune.timer <<'EOF2'
[Unit]
Description=Free Docker's unused space on Sundays at 05:00

[Timer]
OnCalendar=Sun *-*-* 05:00
Persistent=true

[Install]
WantedBy=timers.target
EOF2
systemctl daemon-reload
systemctl enable --now homeserver-docker-prune.timer

step "SSH: keys only"
if [[ -s $(getent passwd "$user" | cut -d: -f6)/.ssh/authorized_keys ]]; then
  printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\n' > /etc/ssh/sshd_config.d/10-homeserver.conf
  sshd -t && systemctl reload ssh
  echo "Password logins off; your key in ~/.ssh/authorized_keys still works."
else
  echo "Skipped: $user has no SSH key yet. From your main PC run ssh-copy-id $user@<this host>, then re-run this script."
fi

step "Host folders"
mkdir -p /srv/appdata /srv/backups /srv/library/{movies,series,anime,music,downloads} /srv/debrid /srv/media
chown "$user:$user" /srv/appdata /srv/backups
# Docker mounts each app's own folder in it, so no container has to pass through this one. A data
# folder kept somewhere else is closed by ./homeserver init and up, which also close restores/.
chmod 700 /srv/appdata
echo "The apps' data in /srv/appdata, passwords and keys included, is yours alone: other users of this machine can't open it."
# On a re-run Decypharr's FUSE mount sits on /srv/debrid, and it can't be chowned.
mountpoint -q /srv/debrid || chown "$user:$user" /srv/debrid
# /srv/media is where a disk for films goes (scripts/mount-disk.sh). Without one it is a folder of
# yours like the rest, so that ./homeserver init can keep everything in /srv. A mounted disk keeps
# its own owner, and the empty mount point of an unplugged one can't be changed.
mountpoint -q /srv/media || chown "$user:$user" /srv/media 2>/dev/null || true
chown -R "$user:$user" /srv/library

step "Never sleep (lid, idle, suspend)"
mkdir -p /etc/systemd/logind.conf.d
cat > /etc/systemd/logind.conf.d/homeserver.conf <<'EOF'
[Login]
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
HandleLidSwitchDocked=ignore
IdleAction=ignore
EOF
systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
# Applied on the next boot: restarting logind now would end the current session.

step "Blank the built-in screen after 60 s"
if [[ -d /etc/default/grub.d || -f /etc/default/grub ]]; then
  mkdir -p /etc/default/grub.d
  echo 'GRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT consoleblank=60"' > /etc/default/grub.d/homeserver.cfg
  update-grub
else
  echo "No GRUB found: add consoleblank=60 to the kernel command line by hand."
fi

step "Battery charge cap"
bat=$(ls -d /sys/class/power_supply/BAT*/ 2>/dev/null | head -n1 || true)
if [[ $CHARGE_LIMIT == 0 ]]; then
  rm -f /etc/systemd/system/battery-charge-limit.service
  echo "Skipped (CHARGE_LIMIT=0)."
elif [[ -n $bat && -w ${bat}charge_control_end_threshold ]]; then
  cat > /etc/systemd/system/battery-charge-limit.service <<EOF
[Unit]
Description=Cap battery charge at ${CHARGE_LIMIT}% (homeserver runs on AC 24/7)
After=multi-user.target

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'echo ${CHARGE_LIMIT} > ${bat}charge_control_end_threshold'

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable --now battery-charge-limit.service
  echo "Capped at $(cat "${bat}charge_control_end_threshold")%."
else
  echo "No battery charge control found (desktop, or battery disconnected): skipped."
fi

step "Status panel on the built-in screen (only with PANEL_SCREEN=yes in .env)"
# ./homeserver panel on the first console (tty1) from boot, in place of its login prompt; the other
# consoles (Alt+F2...) keep theirs. The panel runs as a user made for it, which can read four things
# of the repo (the CLI and the modules' manifests) and nothing of yours: not .env, not Docker. The
# status comes through a socket: each time the panel asks, systemd runs ./homeserver --json panel
# as the repo's owner and hands over its answer, so nothing runs between two questions. The screen
# goes dark after PANEL_BLANK minutes without a key press (the panel sets that while it runs, and
# puts back the console's own time when it stops), and the panel asks nothing while the screen is
# dark or the lid is shut. Emptying PANEL_SCREEN and running this again takes it all away.
panel=$(env_value PANEL_SCREEN)
units=/etc/systemd/system
if [[ ${panel,,} =~ ^(yes|on|true|1)$ ]]; then
  blank=$(env_value PANEL_BLANK)
  [[ $blank =~ ^[0-9]{1,3}$ ]] || blank=5
  # A font four times the console's own, so a 1080p screen reads from across the room (120 x 33).
  font=$(env_value PANEL_FONT)
  [[ $font =~ ^[A-Za-z0-9._-]+$ ]] || font=Lat15-TerminusBold32x16
  setfont=
  if [[ $font != none && -n $(ls "/usr/share/consolefonts/$font"* 2>/dev/null) ]]; then
    setfont="ExecStartPre=-+/usr/bin/setfont -C /dev/tty1 $font
ExecStopPost=-+/bin/setupcon --font-only"
  fi
  cat > $units/homeserver-panel-feed.socket <<'EOF2'
[Unit]
Description=The status the panel on the built-in screen asks for

[Socket]
ListenStream=/run/homeserver-panel/feed.sock
SocketMode=0666
Accept=yes
MaxConnections=2

[Install]
WantedBy=sockets.target
EOF2
  cat > $units/homeserver-panel-feed@.service <<EOF2
[Unit]
Description=One answer for the status panel (states and numbers, no settings)
CollectMode=inactive-or-failed

[Service]
User=$owner
WorkingDirectory=$repo
ExecStart="$repo/homeserver" --json panel --offline
StandardInput=socket
StandardOutput=socket
StandardError=journal
NoNewPrivileges=yes
ProtectSystem=strict
TimeoutStartSec=30
EOF2
  cat > $units/homeserver-panel.service <<EOF2
[Unit]
Description=Status panel on the built-in screen (./homeserver panel)
Requires=homeserver-panel-feed.socket
After=homeserver-panel-feed.socket systemd-user-sessions.service getty@tty1.service
Conflicts=getty@tty1.service

[Service]
DynamicUser=yes
Environment=TERM=linux LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1
$setfont
ExecStart=/usr/bin/python3 "$repo/homeserver" panel --feed /run/homeserver-panel/feed.sock --blank $blank
StandardInput=tty
StandardOutput=tty
TTYPath=/dev/tty1
TTYReset=yes
TTYVHangup=yes
TTYVTDisallocate=yes
Restart=always
RestartSec=5
ProtectSystem=strict
ProtectHome=tmpfs
BindReadOnlyPaths="$repo/homeserver" "$repo/cli" "$repo/compose.yaml" "$repo/stacks"
PrivateTmp=yes
NoNewPrivileges=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
MemoryMax=96M
CPUQuota=25%

[Install]
WantedBy=multi-user.target
EOF2
  systemctl daemon-reload
  systemctl enable --now homeserver-panel-feed.socket
  systemctl enable homeserver-panel.service
  if [[ $(tty 2>/dev/null) == /dev/tty1 ]]; then
    # Starting it takes this console, and this script with it.
    echo "On from the next boot (or now, from another console: sudo systemctl start homeserver-panel)."
  else
    systemctl restart homeserver-panel.service
    echo "On: the first console shows the panel, dark after $blank min without a key. Log in on Alt+F2."
  fi
elif [[ -e $units/homeserver-panel.service ]]; then
  systemctl disable --now homeserver-panel.service homeserver-panel-feed.socket
  rm -f $units/homeserver-panel.service $units/homeserver-panel-feed.socket $units/homeserver-panel-feed@.service
  systemctl daemon-reload
  systemctl start getty@tty1.service
  echo "Off again: the first console has its login prompt back."
else
  echo "Off. To turn it on: ./homeserver env set PANEL_SCREEN yes, then run this script again."
fi

step "Tailscale login"
# The host keeps the router's DNS, so internet lookups don't depend on tailscaled having started.
# Nothing on the host needs MagicDNS: TSDProxy resolves the tailnet by itself.
if tailscale status >/dev/null 2>&1; then
  tailscale set --accept-dns=false
  echo "Already logged in as $(tailscale status --self --peers=false | awk 'NR==1{print $2}')."
else
  echo "Open the URL below and sign in with the same account as your other devices."
  tailscale up --ssh --accept-dns=false
fi
# An exit node: your other devices can send all their traffic through this server (travel, public
# Wi-Fi). Off unless TAILSCALE_EXIT_NODE=yes in .env; the admin console still has to approve it.
if [[ $(env_value TAILSCALE_EXIT_NODE) == yes ]]; then
  cat > /etc/sysctl.d/90-homeserver-exit-node.conf <<'EOF2'
# Written by bootstrap-host.sh: a Tailscale exit node forwards other devices' traffic.
net.ipv4.ip_forward = 1
net.ipv6.conf.all.forwarding = 1
EOF2
  sysctl -q --system
  tailscale set --advertise-exit-node
  echo "Offered as an exit node. Approve it once: https://login.tailscale.com/admin/machines → this machine → Edit route settings."
else
  rm -f /etc/sysctl.d/90-homeserver-exit-node.conf
  tailscale set --advertise-exit-node=false
fi

if [[ -f $repo/local/host.sh ]]; then
  step "Your own additions (local/host.sh)"
  if owner_only "$repo/local/host.sh"; then
    # shellcheck source=/dev/null
    . "$repo/local/host.sh"
  else
    echo "Skipped: it would run as root, and someone other than $user can change it."
    echo "If it is yours: sudo chown $user $repo/local/host.sh && chmod go-w $repo/local/host.sh, then re-run this script."
  fi
fi

cat <<EOF

Done. Next:
  1. sudo reboot    (applies the lid/screen settings and the docker group)
  2. scripts/host-check.sh
  3. Disks: sudo scripts/mount-disk.sh (see docs/runbook.md, "Moving to another machine")
EOF
