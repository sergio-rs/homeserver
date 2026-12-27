#!/usr/bin/env bash
# Make another computer the place where copies of the backups live: restic's rest-server in append-only
# mode, answering only on its tailnet address. A small one in another building with a USB disk
# (docs/runbook.md, "A copy somewhere else"), or a second machine at home ("The second copy on another
# machine").
#
#   scripts/offsite-host.sh setup SSH-HOST DISK-UUID     install or update everything, on a disk of its own
#   scripts/offsite-host.sh setup SSH-HOST --limit GIB   the same in a folder of the machine's own disk,
#                                                        with room for so many GiB and no more
#   scripts/offsite-host.sh setup SSH-HOST --cloud MIB   the same with Google Drive as the disk: that machine
#                                                        only passes the backups on, at so many MiB a second
#   scripts/offsite-host.sh cloud-login SSH-HOST         let that machine into Google Drive, once: it reads the
#                                                        OAuth client's ID and its secret, a line each, and
#                                                        shows a link to open in this computer's browser
#   scripts/offsite-host.sh password SSH-HOST [USER]     a new password for USER (default: homeserver),
#                                                        made on that machine and written only into a
#                                                        pipe, never on a terminal:
#                                                          scripts/offsite-host.sh password pi@backup | ./homeserver env set OFFSITE_REPO_PASSWORD -
#   scripts/offsite-host.sh prune SSH-HOST [USER]        thin the snapshots out, free their space and
#                                                        check the repository, on that machine
#   scripts/offsite-host.sh schedule SSH-HOST SERVER [USER]   prune once a month from this computer, with the
#                                                        password read from the server over SSH each time
#   scripts/offsite-host.sh status SSH-HOST              the service, the disk and its free space
#
# SSH-HOST is what ssh takes (user@host), a user who can sudo without a password; or "here", to run setup
# and password on that machine itself, where sudo can ask for it. Run the rest from your own computer, not
# from the server: the server must have no way to root on that machine, or append-only protects nothing.
#
# What setup leaves there:
# - rest-server (the version and checksum below) as its own user, with --append-only and
#   --private-repos: the server's login can add to /USER/ and can't delete or overwrite a file in it;
# - with a disk: the disk, ext4, mounted by UUID at /srv/offsite with nofail (the machine still boots
#   without it). The service is bound to that mount: without the disk it doesn't start, and it stops when
#   the disk goes. The empty folder under the mount can't be written to, so nothing ever lands on the
#   system disk. With --limit: the folder /srv/offsite, and rest-server refuses what goes past the limit;
#   With --cloud: rclone answers in rest-server's place, append-only and with the same logins. Google's
#   access is only there, in /var/lib/rest-server, and it reaches only the files rclone itself made
#   (drive.file). restic encrypts before anything leaves the server. Nothing is thinned out there;
# - logins in /etc/rest-server/htpasswd (bcrypt), on the system disk and not on the backup disk;
# - restic and scripts/offsite-prune.py, which that user may run with sudo and no password. It is the only
#   way snapshots leave the repository; it says how, and why someone who took over the server can't use
#   it. What it keeps is in /etc/rest-server/keep.
set -euo pipefail

# To update: the new version and its lines from the release's SHA256SUMS
# (https://github.com/restic/rest-server/releases, https://github.com/restic/restic/releases).
REST_SERVER=0.15.0
REST_SERVER_SHA256="amd64=822e3d7211077305ec358a8c6548ef46307ae53f71bc6a4a6da72ac53e35e007 arm64=1ed250ee1cc6229ca0d22085616292233d9714d4820bf5e4c37e1b29fc4de8ea armv7=df98f24ee92952f0a3cc84ce3e0f1e37548d6480e0d7c92557279f2461d607d5"
# restic for prune: the version Backrest's image runs, so both read and write the same format.
RESTIC=0.19.1
RESTIC_SHA256="amd64=f415415624dcc452f2a02b8c33641791a8c6d6d3b65bbb3543fcf9a25151585c arm64=a5f64aaab53d51e311fa3829124c5b703f2d14cf187d8640b6be3b2b49376465 arm=1edc5f67b0dd0d028586ab28c34b4da7522eabce933b3f6cd04f9ea184c2a502"
# rclone for --cloud: its SHA256SUMS is at https://downloads.rclone.org/v<version>/SHA256SUMS.
RCLONE=1.76.1
RCLONE_SHA256="amd64=76e009a1d5d9325eeec3f9e0f6140c48f7b06a8cc66cec4d8ce8f1024ffa6c31 arm64=3eef4b7ed3f71f9d8c37ab63939caafb35f61441819bb91c53b4ce5c1181c698 armv7=e50314809549402de2f8aa6173fb48d31af0f0c3bb05abebdd8a4cdbc3c5c05d"
PORT=8000
# What prune keeps until /etc/rest-server/keep says otherwise.
KEEP="--keep-within 1y"

usage() { sed -n '2,30p' "$0"; exit 2; }
action=${1:-}; host=${2:-}
[[ -n $action && -n $host ]] || usage
user=${3:-homeserver}

# OFFSITE_SSH: another way to run a command on the machine (the tests use a container).
read -r -a ssh_command <<< "${OFFSITE_SSH:-ssh -o BatchMode=yes}"
# The script comes on standard input, its arguments quoted for the shell at the other end.
remote() {
  if [[ $host == here ]]; then sudo bash -s -- "$@"
  else "${ssh_command[@]}" "$host" "bash -s -- $(printf '%q ' "$@")"; fi
}

# Shared by every remote script: sudo only when not root already, and where things live.
PRELUDE=$(cat <<'EOF'
set -euo pipefail
die() { echo "$*" >&2; exit 1; }
if [[ $(id -u) == 0 ]]; then sudo() { env "$@"; }; fi
MOUNT=/srv/offsite DATA=/srv/offsite/restic HTPASSWD=/etc/rest-server/htpasswd CLOUD=/var/lib/rest-server
# This architecture's checksum out of "arch=sum arch=sum".
checksum() { tr ' ' '\n' <<< "$1" | sed -n "s/^$2=//p"; }
# Start the service, and see that it asks who's there.
start() {
  sudo systemctl restart rest-server
  code=
  for _ in $(seq 15); do
    sleep 1
    code=$(curl -s -o /dev/null -m 10 -w '%{http_code}' "http://$1/") || true
    [[ $code != 401 ]] || break
  done
  [[ $code == 401 ]] || die "The service answers ${code:-nothing} on $1, not 401: journalctl -u rest-server -n 20"
  # Something else on that port could have answered.
  systemctl is-active --quiet rest-server || die "The service didn't start: journalctl -u rest-server -n 20"
  echo "Repository address for a login USER: rest:http://$(tailscale status --json | python3 -c 'import json, sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))'):${1##*:}/USER/"
}
EOF
)

case $action in
  setup)
    uuid=${3:-}
    limit="" rate=""
    if [[ $uuid == --cloud ]]; then
      rate=${4:-} uuid=
      [[ $rate =~ ^[1-9][0-9]*$ ]] || { echo "--cloud takes the MiB a second it may upload." >&2; exit 2; }
    elif [[ $uuid == --limit ]]; then
      limit=${4:-} uuid=
      [[ $limit =~ ^[1-9][0-9]*$ ]] || { echo "--limit takes the GiB the backups may use." >&2; exit 2; }
    fi
    [[ -n $limit$rate || $uuid =~ ^[0-9a-fA-F-]{8,}$ ]] || { echo "The disk's UUID is missing (on that machine: lsblk -o NAME,SIZE,FSTYPE,UUID)." >&2; exit 2; }
    remote "$uuid" "$REST_SERVER" "$REST_SERVER_SHA256" "$PORT" "$limit" "$RESTIC" "$RESTIC_SHA256" "$KEEP" \
      "$(base64 -w0 "$(dirname "$0")/offsite-prune.py")" "$rate" "$RCLONE" "$RCLONE_SHA256" <<EOF
$PRELUDE
$(cat <<'BODY'
uuid=$1 version=$2 sums=$3 port=$4 limit=$5 restic=$6 restic_sums=$7 keep=$8 prune=$9 rate=${10} rclone=${11} rclone_sums=${12}
ip=$(tailscale ip -4 2>/dev/null | head -n1)
[[ -n $ip ]] || die "This machine isn't on the tailnet (tailscale up)."
if [[ -z $limit$rate ]]; then
device=$(sudo blkid -U "$uuid") || die "No disk with UUID $uuid is plugged in (lsblk -o NAME,SIZE,FSTYPE,UUID)."
# ext4: owners and permissions for the service's user, and a journal for the day the power goes
# mid-write. exFAT and FAT have neither.
[[ $(sudo blkid -o value -s TYPE "$device") == ext4 ]] || die "$device isn't ext4. Format it (this erases it): sudo mkfs.ext4 -L offsite -m 0 $device"
fi
case $(dpkg --print-architecture) in
  amd64) arch=amd64 ;; arm64) arch=arm64 ;; armhf) arch=armv7 ;;
  *) die "No rest-server build listed for $(dpkg --print-architecture)." ;;
esac

command -v htpasswd >/dev/null || { sudo apt-get update -qq && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq apache2-utils >/dev/null; }
if [[ -n $rate ]]; then
if [[ $(/usr/local/bin/rclone version 2>/dev/null | head -n1) != "rclone v$rclone" ]]; then
  tmp=$(mktemp -d)
  file=rclone-v"$rclone"-linux-${arch/armv7/arm-v7}.zip
  curl -fsSL -o "$tmp/$file" "https://downloads.rclone.org/v$rclone/$file"
  echo "$(checksum "$rclone_sums" "$arch")  $tmp/$file" | sha256sum -c --quiet - || die "rclone $rclone: the download doesn't match its checksum; nothing installed."
  python3 -c 'import sys, zipfile; z = zipfile.ZipFile(sys.argv[1]); sys.stdout.buffer.write(z.read(next(n for n in z.namelist() if n.endswith("/rclone"))))' "$tmp/$file" > "$tmp/rclone"
  sudo install -m 755 "$tmp/rclone" /usr/local/bin/rclone
  rm -rf "$tmp"
fi
else
if [[ $(/usr/local/bin/rest-server --version 2>/dev/null) != *" $version "* ]]; then
  tmp=$(mktemp -d)
  folder=rest-server_"$version"_linux_$arch
  curl -fsSL -o "$tmp/$folder.tar.gz" "https://github.com/restic/rest-server/releases/download/v$version/$folder.tar.gz"
  echo "$(checksum "$sums" "$arch")  $tmp/$folder.tar.gz" | sha256sum -c --quiet - || die "rest-server $version: the download doesn't match its checksum; nothing installed."
  tar -xzf "$tmp/$folder.tar.gz" -C "$tmp"
  sudo install -m 755 "$tmp/$folder/rest-server" /usr/local/bin/rest-server
  rm -rf "$tmp"
fi
if [[ $(/usr/local/bin/restic version 2>/dev/null) != "restic $restic "* ]]; then
  tmp=$(mktemp -d)
  file=restic_"$restic"_linux_${arch/armv7/arm}.bz2
  curl -fsSL -o "$tmp/$file" "https://github.com/restic/restic/releases/download/v$restic/$file"
  echo "$(checksum "$restic_sums" "${arch/armv7/arm}")  $tmp/$file" | sha256sum -c --quiet - || die "restic $restic: the download doesn't match its checksum; nothing installed."
  python3 -c 'import bz2, sys; sys.stdout.buffer.write(bz2.decompress(sys.stdin.buffer.read()))' < "$tmp/$file" > "$tmp/restic"
  sudo install -m 755 "$tmp/restic" /usr/local/bin/restic
  rm -rf "$tmp"
fi
fi

id rest-server >/dev/null 2>&1 || sudo useradd --system --user-group --home-dir /nonexistent --shell /usr/sbin/nologin rest-server

bound="" size=""
if [[ -n $rate ]]; then
  ! systemctl cat rest-server 2>/dev/null | grep -q 'ExecStart=.*rest-server --listen' ||
    die "This machine already keeps backups on its own disk; --cloud wants one that doesn't."
  DATA=$CLOUD
  bound="ConditionPathExists=$CLOUD/rclone.conf"
else
! sudo test -e "$CLOUD/rclone.conf" || die "This machine passes the backups on to Google Drive. To use a disk instead, first: sudo rm $CLOUD/rclone.conf"
sudo mkdir -p "$MOUNT"
if [[ -n $limit ]]; then
  ! mountpoint -q "$MOUNT" || die "$MOUNT is a disk of its own: give its UUID, not --limit."
  size="--max-size $((limit * 1024 ** 3))"
else
# While nothing is mounted, the folder can't be written to, not even by root.
mountpoint -q "$MOUNT" || sudo chattr +i "$MOUNT" 2>/dev/null || echo "Couldn't lock the empty $MOUNT (chattr +i); the service still refuses to start without the disk."
unit=$(systemd-escape -p --suffix=mount "$MOUNT")
plugged=$(systemd-escape -p --suffix=device "/dev/disk/by-uuid/$uuid")
# x-systemd.wanted-by: plugging the disk back in mounts it, and the mount starts the service.
line="UUID=$uuid $MOUNT ext4 noatime,nofail,x-systemd.device-timeout=30s,x-systemd.wanted-by=$plugged 0 2"
if ! grep -qxF "$line" /etc/fstab; then
  { awk -v mount="$MOUNT" '$2 != mount' /etc/fstab; echo "$line"; } | sudo tee /etc/fstab.offsite >/dev/null
  sudo mv /etc/fstab.offsite /etc/fstab
  sudo systemctl daemon-reload
fi
mountpoint -q "$MOUNT" || sudo mount "$MOUNT"
[[ $(findmnt -no UUID "$MOUNT") == "$uuid" ]] || die "$MOUNT holds another disk than $uuid: unmount it and run this again."
bound="# No disk, no service: it stops when the disk goes, and refuses to start on the bare folder.
RequiresMountsFor=$MOUNT
BindsTo=$unit
After=$unit
AssertPathIsMountPoint=$MOUNT"
fi
fi
sudo install -d -o rest-server -g rest-server -m 700 "$DATA"

sudo install -d -o root -g rest-server -m 750 /etc/rest-server
sudo test -e "$HTPASSWD" || sudo install -o root -g rest-server -m 640 /dev/null "$HTPASSWD"
if [[ -z $rate ]]; then
sudo test -e /etc/rest-server/keep || echo "* $keep" | sudo tee /etc/rest-server/keep >/dev/null
sudo mkdir -p /usr/local/sbin
base64 -d <<< "$prune" | sudo tee /usr/local/sbin/offsite-prune.new >/dev/null
sudo chmod 755 /usr/local/sbin/offsite-prune.new && sudo mv /usr/local/sbin/offsite-prune.new /usr/local/sbin/offsite-prune
owner=${SUDO_USER:-$(id -un)}
if [[ $owner != root ]]; then
  echo "$owner ALL=(root) NOPASSWD: /usr/local/sbin/offsite-prune" | sudo tee /etc/rest-server/sudoers >/dev/null
  sudo visudo -cqf /etc/rest-server/sudoers || die "sudo doesn't take the rule for offsite-prune."
  sudo install -m 440 /etc/rest-server/sudoers /etc/sudoers.d/offsite-prune && sudo rm /etc/rest-server/sudoers
fi
fi

command="/usr/local/bin/rest-server --listen $ip:$port --path $DATA --htpasswd-file $HTPASSWD --append-only --private-repos $size"
# It may talk to the tailnet and nothing else.
network="IPAddressDeny=any
IPAddressAllow=100.64.0.0/10"
if [[ -n $rate ]]; then
  # The limit is for the way up; a restore comes down at full speed.
  command="/usr/local/bin/rclone serve restic cloud:homeserver-backups --config $CLOUD/rclone.conf --addr $ip:$port --htpasswd $HTPASSWD --append-only --private-repos --bwlimit ${rate}M:off"
  network=""
fi

sudo tee /etc/systemd/system/rest-server.service >/dev/null <<UNIT
[Unit]
Description=Append-only restic repository for offsite backups (written by the homeserver's scripts/offsite-host.sh)
After=network-online.target tailscaled.service
Wants=network-online.target
$bound

[Service]
User=rest-server
Group=rest-server
ExecStart=$command
# The tailnet address isn't there yet for a moment after boot.
Restart=on-failure
RestartSec=30
UMask=0077
# It may write its own folder and nothing else.
ProtectSystem=strict
ReadWritePaths=$DATA
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
ProtectProc=invisible
ProcSubset=pid
RestrictAddressFamilies=AF_INET AF_INET6
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictSUIDSGID=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@privileged @resources
SystemCallErrorNumber=EPERM
$network

[Install]
WantedBy=multi-user.target ${unit:-}
UNIT
sudo systemctl daemon-reload
sudo systemctl enable rest-server >/dev/null 2>&1
if [[ -n $rate ]] && ! sudo test -e "$CLOUD/rclone.conf"; then
  echo "rclone $rclone is ready, without access to Google Drive yet: scripts/offsite-host.sh cloud-login gives it."
  exit
fi
start "$ip:$port"
if [[ -n $rate ]]; then echo "rclone $rclone, append-only, on $ip:$port only; to Google Drive at $rate MiB a second."
else echo "rest-server $version, append-only, on $ip:$port only; $(df -h --output=avail "$MOUNT" | tail -n1 | tr -d ' ') free on the disk."; fi
BODY
)
EOF
    ;;

  cloud-login)
    if [[ -t 0 ]]; then
      read -rp "The OAuth client's ID: " id
      read -rsp "The OAuth client's secret: " secret; echo
    else read -r id; read -r secret; fi
    [[ $id =~ ^[A-Za-z0-9._-]+$ && $secret =~ ^[A-Za-z0-9._-]+$ ]] || { echo "It needs the OAuth client's ID and its secret." >&2; exit 2; }
    # Google sends the browser back to 127.0.0.1:53682 on this computer, which leads to rclone on that one.
    [[ $host == here ]] || ssh_command+=(-o ExitOnForwardFailure=yes -L 53682:127.0.0.1:53682)
    remote "$PORT" <<EOF
$PRELUDE
id=$id secret=$secret
$(cat <<'BODY'
port=$1
grep -q 'ExecStart=.*rclone serve' /etc/systemd/system/rest-server.service 2>/dev/null || die "No rclone here yet: scripts/offsite-host.sh setup --cloud first."
new=$CLOUD/rclone.conf.new
printf '[cloud]\ntype = drive\nscope = drive.file\nclient_id = %s\nclient_secret = %s\n' "$id" "$secret" |
  sudo install -o rest-server -g rest-server -m 600 /dev/stdin "$new"
rclone() { sudo runuser -u rest-server -- env HOME="$CLOUD" /usr/local/bin/rclone --config "$new" "$@" < /dev/null; }
sudo pkill -u rest-server -f "config reconnect" || true  # One left waiting would hold the port.
rclone config reconnect cloud: --auto-confirm 2>&1 | grep --line-buffered -v '^Edit' || true
folder() { rclone lsjson cloud: --dirs-only | python3 -c 'import json, sys; print(*[d["ID"] for d in json.load(sys.stdin) if d["Name"] == "homeserver-backups"])'; }
if known=$(sudo cat "$CLOUD/folder" 2>/dev/null); then
  # Another account or OAuth client doesn't see the folder with the backups, and an empty one in its place
  # would take new backups as if nothing had happened.
  [[ $(folder) == "$known" ]] || die "This access doesn't reach the folder with the backups so far (another Google account, or another OAuth client?). The access it had before stays. To start again with an empty folder: sudo rm $CLOUD/folder"
else
  rclone mkdir cloud:homeserver-backups || die "Google Drive didn't let rclone in; the access it had before stays."
  id=$(folder)
  [[ $id =~ ^[A-Za-z0-9_-]+$ ]] || die "Google Drive has no single folder homeserver-backups; the access it had before stays."
  sudo tee "$CLOUD/folder" >/dev/null <<< "$id"
fi
sudo mv "$new" "$CLOUD/rclone.conf"
start "$(tailscale ip -4 | head -n1):$port"
echo "Google Drive is ready, in its folder homeserver-backups."
BODY
)
EOF
    ;;

  password)
    [[ ! -t 1 ]] || { echo "This writes the new password to its output: pipe it, for example into ./homeserver env set OFFSITE_REPO_PASSWORD -" >&2; exit 2; }
    remote "$user" <<EOF
$PRELUDE
$(cat <<'BODY'
user=$1
[[ $user =~ ^[a-z][a-z0-9_-]*$ ]] || die "A login is lowercase letters, digits, - and _."
sudo test -e "$HTPASSWD" || die "No rest-server here yet: scripts/offsite-host.sh setup first."
password=$(head -c 64 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 40)
printf '%s' "$password" | sudo htpasswd -iBC 10 "$HTPASSWD" "$user" >/dev/null 2>&1 || die "htpasswd couldn't save the login."
sudo chown root:rest-server "$HTPASSWD" && sudo chmod 640 "$HTPASSWD"
printf '%s\n' "$password"
BODY
)
EOF
    ;;

  prune)
    if [[ -t 0 ]]; then read -rsp "The repository's password (RESTIC_REPO_PASSWORD on the server): " secret; echo >&2
    else read -r secret; fi
    [[ -n $secret ]] || { echo "No password given." >&2; exit 2; }
    printf '%s\n' "$secret" | "${ssh_command[@]}" "$host" "sudo -n /usr/local/sbin/offsite-prune $(printf %q "$user")"
    ;;

  schedule)
    server=${3:-} user=${4:-homeserver}
    [[ -n $server ]] || usage
    units=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
    unit=homeserver-offsite-prune-${host//[^A-Za-z0-9.]/-}  # One for each machine with backups.
    mkdir -p "$units"
    cat > "$units/$unit.service" <<EOF
[Unit]
Description=Thin out the backups on $host (homeserver)
After=network-online.target

[Service]
Type=oneshot
ExecStart="$(cd "$(dirname "$0")" && pwd)/offsite-host.sh" monthly "$host" "$server" "$user"
EOF
    cat > "$units/$unit.timer" <<EOF
[Unit]
Description=Monthly thinning of the backups on $host

[Timer]
# Away from the night, when the backups run.
OnCalendar=*-*-01 13:00
Persistent=true

[Install]
WantedBy=timers.target
EOF
    systemctl --user daemon-reload
    systemctl --user enable --now "$unit.timer"
    ;;

  monthly)
    server=${3:-} user=${4:-homeserver}
    [[ -n $server ]] || usage
    if ! said=$({ "${ssh_command[@]}" "$server" 'cd ~/homeserver && ./homeserver env get RESTIC_REPO_PASSWORD' \
                  | "$0" prune "$host" "$user"; } 2>&1); then
      echo "$said" >&2
      env=$(dirname "$0")/../.env
      net=$(sed -n 's/^TS_TAILNET=//p' "$env" 2>/dev/null | tr -d '"') || true
      topic=$(sed -n 's/^NTFY_TOPIC=//p' "$env" 2>/dev/null | tr -d '"') || true
      [[ -z $net ]] || python3 -c 'import json, sys; print(json.dumps({"topic": sys.argv[1], "priority": 4, "title": "The old backups were not thinned out",
        "message": sys.argv[2] + "\nThe backups still run, until their disk is full. Again: scripts/offsite-host.sh monthly " + " ".join(sys.argv[3:]),
        "sequence_id": "offsite-prune-" + sys.argv[3]}))' "${topic:-homeserver}" "$(tail -n1 <<< "$said")" "$host" "$server" "$user" \
        | curl -fsS -m 15 -o /dev/null -H 'Content-Type: application/json' -d @- "https://ntfy.$net/" || echo "Couldn't reach ntfy" >&2
      exit 1
    fi
    echo "$said"
    ;;

  status)
    remote <<EOF
$PRELUDE
$(cat <<'BODY'
systemctl is-active rest-server || true
if sudo test -e "$CLOUD/rclone.conf"; then
  sudo runuser -u rest-server -- env HOME="$CLOUD" /usr/local/bin/rclone --config "$CLOUD/rclone.conf" about cloud:
  sudo runuser -u rest-server -- env HOME="$CLOUD" /usr/local/bin/rclone --config "$CLOUD/rclone.conf" size cloud:homeserver-backups
  exit
fi
findmnt -no SOURCE,FSTYPE,UUID "$MOUNT" || grep -q -- --max-size /etc/systemd/system/rest-server.service || echo "The disk isn't mounted at $MOUNT."
df -h --output=size,used,avail,pcent "$MOUNT"
sudo du -sh "$DATA"/* 2>/dev/null || true
BODY
)
EOF
    ;;

  *) usage ;;
esac
