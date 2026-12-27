#!/usr/bin/env bash
# Read-only report on whether this machine is ready to be the homeserver. Safe to run anywhere.
#   scripts/host-check.sh
set -uo pipefail

ok()   { printf '  \e[32mok\e[0m    %s\n' "$*"; }
warn() { printf '  \e[33mwarn\e[0m  %s\n' "$*"; }
info() { printf '        %s\n' "$*"; }
# private FOLDER WHAT DETAIL: a folder nobody but its owner may open.
private() {
  [[ -d $1 ]] || return 0
  if [[ $(stat -c %a "$1") == *00 ]]; then ok "Only you can open $2 in $1"
  else warn "Other users of this machine can read $2 in $1, $3 (./homeserver up closes it)"; fi
}

# Read the dGPU's power state before anything runs lspci: reading a device's PCI config wakes it.
nv=""
for d in /sys/bus/pci/devices/*; do
  [[ $(cat "$d/vendor") == 0x10de && $(cat "$d/class") == 0x03* ]] && { nv=${d##*/}; break; }
done
[[ -n $nv ]] && nv_status=$(cat "/sys/bus/pci/devices/$nv/power/runtime_status" 2>/dev/null || echo unknown)

echo "Hardware"
info "CPU: $(lscpu | sed -n 's/^Model name: *//p')"
mem_gb=$(awk '/MemTotal/ {printf "%d", $2/1024/1024 + 0.5}' /proc/meminfo)
if (( mem_gb >= 15 )); then ok "RAM: ${mem_gb} GB"; else warn "RAM: ${mem_gb} GB (16 GB recommended for Immich + Jellyfin + the arrs)"; fi
lspci | grep -iE 'vga|3d|display' | sed 's/^/        GPU: /'

echo "Hardware transcoding (Jellyfin, Immich)"
# The graphics chip that converts video: Intel (Quick Sync) or AMD (VA-API), the first by PCI address,
# which is the integrated one on a machine with an Intel chip. An NVIDIA card is not used.
dri=/dev/dri/by-path pci=/sys/bus/pci/devices
render="" chip=""
for node in "$dri"/pci-*-render; do
  address=${node##*/pci-}
  case $(cat "$pci/${address%-render}/vendor" 2>/dev/null) in
    0x8086) chip="Intel (Quick Sync)" ;;
    0x1002) chip="AMD (VA-API)" ;;
    *) continue ;;
  esac
  render=$node
  break
done
if [[ -n $render ]]; then
  ok "$chip render node: $render"
  info "QSV_DEVICE=$render"
  info "RENDER_GID=$(getent group render | cut -d: -f3)"
else
  warn "No Intel or AMD graphics chip: videos convert on the CPU (check the BIOS, or the CPU is an 'F' model)"
fi

if [[ -f /etc/modprobe.d/homeserver-i915.conf ]]; then
  # Debian's kernel only lets root read this parameter.
  guc=$(cat /sys/module/i915/parameters/enable_guc 2>/dev/null)
  if [[ $guc == 2 ]]; then ok "HuC firmware enabled (low-power encoding)"
  elif [[ -z $guc ]]; then info "HuC configured; run with sudo to confirm it's active"
  else warn "HuC configured but not active yet (reboot)"; fi
fi

echo "Real-Debrid mount (Decypharr)"
if [[ -c /dev/fuse ]]; then ok "/dev/fuse present"; else warn "/dev/fuse missing (modprobe fuse)"; fi
prop=$(findmnt -no PROPAGATION -T /srv/debrid 2>/dev/null)
if [[ $prop == shared ]]; then ok "/srv/debrid on a shared mount"; else warn "/srv/debrid propagation '${prop:-missing}' (needs shared, or Jellyfin and the arrs see an empty mount)"; fi

echo "NVIDIA dGPU"
if [[ -n $nv ]]; then
  if [[ $nv_status == suspended ]]; then ok "$nv is powered off when idle"; else warn "$nv runtime power: $nv_status (should be 'suspended' when idle; costs ~5-15 W otherwise)"; fi
else
  info "none"
fi

echo "Power"
bat=$(ls -d /sys/class/power_supply/BAT*/ 2>/dev/null | head -n1)
if [[ -n $bat ]]; then
  limit=$(cat "${bat}charge_control_end_threshold" 2>/dev/null || echo "?")
  info "Battery: $(cat "${bat}capacity")%, health $(awk -v f="$(cat "${bat}energy_full" 2>/dev/null || cat "${bat}charge_full")" -v d="$(cat "${bat}energy_full_design" 2>/dev/null || cat "${bat}charge_full_design")" 'BEGIN{printf "%d", f*100/d}')% of design"
  if [[ $limit != "?" && $limit -lt 100 ]]; then ok "Charge capped at $limit%"; else warn "Charge not capped ($limit): a battery at 100% 24/7 wears and can swell"; fi
fi
lid=$(systemd-analyze cat-config systemd/logind.conf 2>/dev/null | grep -E '^HandleLidSwitch=' | tail -n1)
if [[ $lid == HandleLidSwitch=ignore ]]; then ok "Lid close ignored"; else warn "Closing the lid may suspend (${lid:-HandleLidSwitch default})"; fi
if [[ $(systemctl is-enabled suspend.target 2>/dev/null) == masked ]]; then ok "Suspend disabled"; else warn "Suspend not masked"; fi
if grep -q consoleblank /proc/cmdline; then ok "Screen blanks when idle"; else warn "consoleblank not on the kernel command line (reboot after bootstrap?)"; fi

echo "Network"
default_if=$(ip route show default | awk '{print $5; exit}')
if [[ -z $default_if ]]; then warn "No default route"
elif [[ -d /sys/class/net/$default_if/wireless ]]; then warn "Default route over Wi-Fi ($default_if): use Ethernet"
else ok "Default route over $default_if ($(cat "/sys/class/net/$default_if/speed" 2>/dev/null || echo ?) Mb/s)"; fi
if [[ -d /sys/module/rtw88_core ]]; then
  if [[ $(cat /sys/module/rtw88_core/parameters/disable_lps_deep 2>/dev/null) == Y ]]; then ok "Realtek Wi-Fi power saving off"; else warn "Realtek Wi-Fi power saving on: it drops the connection when idle (re-run bootstrap, then reboot)"; fi
fi
if [[ -d /sys/class/net/$default_if/wireless ]]; then
  freq=$("$(command -v iw || echo /usr/sbin/iw)" dev "$default_if" link 2>/dev/null | awk '/freq:/ {print int($2)}')
  if (( ${freq:-0} >= 4900 )); then ok "Wi-Fi on 5 GHz"
  else warn "Wi-Fi on 2.4 GHz: too slow to stream big files from debrid (homeserver-wifi-5ghz.timer moves it when 5 GHz is in range; re-run bootstrap if it's missing)"; fi
fi
if grep -q '^nameserver 100\.100\.100\.100' /etc/resolv.conf; then warn "DNS goes through Tailscale (sudo tailscale set --accept-dns=false)"; else ok "DNS doesn't depend on Tailscale"; fi
if [[ -f /etc/systemd/system/docker.service.d/homeserver-wait-network.conf ]]; then ok "Docker waits for DNS at boot"; else warn "Docker may start before Wi-Fi connects: containers then can't resolve names (re-run bootstrap)"; fi
if [[ $(systemctl is-active homeserver-netwatch.timer 2>/dev/null) == active ]]; then ok "Network changes alert the phone"; else warn "No alert when the server leaves Ethernet (re-run bootstrap)"; fi
if [[ $(systemctl is-active homeserver-netwatch-shutdown 2>/dev/null) == active ]]; then ok "Shutdowns and reboots alert the phone"; else warn "No alert when the server shuts down (re-run bootstrap)"; fi
if [[ $(systemctl is-active homeserver-mount-watch.timer 2>/dev/null) == active ]]; then ok "Services left on a dead debrid mount are restarted"; else warn "A Decypharr restart leaves Jellyfin and the *arrs on a dead mount (re-run bootstrap)"; fi
if [[ $(systemctl is-active homeserver-deploy.timer 2>/dev/null) == active ]]; then ok "What CI passes on main is deployed by itself"; else warn "Deploys are by hand: git pull and restart (re-run bootstrap)"; fi
if [[ $(systemctl is-active earlyoom 2>/dev/null) == active ]]; then ok "earlyoom stops the biggest process before memory runs out"; else warn "No earlyoom: if RAM and swap fill up the server can hang until a hard reboot (re-run bootstrap)"; fi
if (( $(cat /proc/sys/kernel/panic 2>/dev/null || echo 0) != 0 )); then ok "The machine reboots by itself after a kernel crash"; else warn "A kernel crash needs someone to restart the machine (re-run bootstrap)"; fi
# A chip can say "active" and never reboot anything: only a counter seen moving is trusted
# (bootstrap-host.sh has the same test).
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
if [[ ! -e /sys/class/watchdog/watchdog0 ]]; then info "No hardware watchdog: a machine that freezes whole needs someone to restart it"
elif [[ $(cat /sys/class/watchdog/watchdog0/state 2>/dev/null) != active ]]; then warn "A machine that freezes whole needs someone to restart it (re-run bootstrap)"
elif watchdog_counts; then ok "The machine reboots by itself if it freezes whole"
else info "The hardware watchdog's counter doesn't move here: if the machine freezes whole, someone may have to restart it"; fi
# The rules the kernel holds, which only root can list. Anyone else gets the file they load from, while the
# unit that loads it is active: the network watch, as root, restarts that unit when the rules are gone.
if [[ $(id -u) == 0 ]]; then rules=$(nft list table inet homeserver 2>/dev/null)
elif [[ $(systemctl is-active homeserver-firewall 2>/dev/null) == active ]]; then
  rules=$(cat /etc/homeserver-firewall.nft 2>/dev/null)
  info "Firewall: its unit is active; run with sudo to read the loaded rules themselves"
else rules=""; fi
if [[ $rules == *'tcp dport 8080 iifname != "lo" drop'* ]]; then ok "TSDProxy dashboard only reachable from this machine"; else warn "TSDProxy dashboard (port 8080) reachable from the home network (re-run bootstrap)"; fi
if [[ $rules == *'iifname "hs-ci*" ip daddr'* ]]; then ok "CI runner jobs only reach the internet"
else warn "With the ci-runner module on, its jobs can reach the home network, the tailnet and this machine (re-run bootstrap)"; fi
if [[ $rules == *'oifname "tailscale0" ip daddr 100.64.0.0/10 tcp dport 443 drop'*'oifname "tailscale0" ip6 daddr fd7a:115c:a1e0::/48 tcp dport 443 drop'* ]]; then ok "No container opens an app's tailnet page"
else warn "An app that is broken into can open the others' tailnet pages, as the server (re-run bootstrap)"; fi
if [[ $rules == *'tcp dport 2375 meta skuid'* ]]; then ok "Only root, you and the apps' user (PUID) reach the Docker API proxy (port 2375)"
else warn "Every user of this machine can read each container's environment, passwords included, on port 2375 (re-run bootstrap)"; fi
# sshd uses the first value it finds; Debian includes sshd_config.d/*.conf before its own settings.
pw=$(cat /etc/ssh/sshd_config.d/*.conf /etc/ssh/sshd_config 2>/dev/null | awk 'tolower($1) == "passwordauthentication" {print tolower($2); exit}')
if [[ $pw == no ]]; then ok "SSH accepts keys only"; else warn "SSH accepts passwords (add your key with ssh-copy-id, then re-run bootstrap)"; fi
if [[ $(systemctl is-active homeserver-sign-in-watch.timer 2>/dev/null) == active ]]; then ok "SSH sign-ins from a new device or as root alert the phone"; else warn "Nobody is told when someone signs in over SSH from a new device or as root (re-run bootstrap)"; fi

echo "Software"
if docker compose version >/dev/null 2>&1; then ok "$(docker --version)"; else warn "Docker not usable by $(id -un) (installed? in the docker group? re-login?)"; fi
if tailscale status >/dev/null 2>&1; then ok "Tailscale up: $(tailscale status --self --peers=false | awk 'NR==1{print $2}')"; else warn "Tailscale not logged in"; fi

echo "Storage"
dirs=()
for d in /srv/appdata /srv/backups /srv/library /srv/media; do
  if [[ -d $d ]]; then dirs+=("$d"); else warn "$d missing"; fi
done
# The two folders that hold the apps' files unencrypted, where .env puts them.
env_value() { sed -n "s/^$1=//p" "$(dirname "$0")/../.env" 2>/dev/null | tail -n1 | sed -E "s/^\"(.*)\"\$|^'(.*)'\$/\\1\\2/"; }
appdata=$(env_value APPDATA_DIR) backups=$(env_value BACKUP_DIR)
private "${appdata:-/srv/appdata}" "the apps' data" "passwords and keys included"
private "${backups:-/srv/backups}/restores" "what a backup restores" "the apps' files as they were"
# Disks added with scripts/mount-disk.sh.
while read -r d; do
  d=$(printf '%b' "$d")
  if mountpoint -q "$d"; then dirs+=("$d"); else warn "$d not mounted (disk unplugged?)"; fi
done < <(awk '$2 ~ "^/srv/" && $4 ~ /nofail/ {print $2}' /etc/fstab)
# One line per filesystem: several of these folders usually share one disk.
(( ${#dirs[@]} )) && df -h --output=target,fstype,size,avail "${dirs[@]}" | tail -n +2 | sort -u | sed 's/^/        /'

# Your own checks: local/host-check.sh is read here, so it can use ok, warn and info. As
# bootstrap-host.sh does with local/host.sh, only when nobody but root or you can change it.
user=${SUDO_USER:-$(id -un)}
owner_only() { [[ -n $(find "$1" \( -user root -o -user "$user" \) ! -perm /022) ]]; }
own=$(cd "$(dirname "$0")/.." && pwd)/local/host-check.sh
if [[ -f $own ]]; then
  if owner_only "$own"; then
    # shellcheck source=/dev/null
    . "$own"
  else
    echo "Your own checks (local/host-check.sh)"
    warn "Skipped: someone other than $user can change it (if it is yours: sudo chown $user $own && chmod go-w $own)"
  fi
fi
