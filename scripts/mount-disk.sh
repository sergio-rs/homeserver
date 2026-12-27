#!/usr/bin/env bash
# Mount a disk partition permanently (fstab by UUID), optionally formatting it as ext4 first.
#
#   sudo scripts/mount-disk.sh                                  # list disks and partitions
#   sudo scripts/mount-disk.sh /dev/sda2 /srv/media              # mount as it is (ext4 or exFAT)
#   sudo scripts/mount-disk.sh --format /dev/nvme1n1p1 /srv/data # ERASE it, make ext4, mount
#
# Entries use nofail + a short device timeout, so a missing disk never blocks boot, and an ext4
# disk mounts again by itself when it is plugged back in; the media services then refuse to
# start instead of indexing an empty folder. Docker waits for the mount,
# and the empty mount point is made immutable, so nothing can write to the internal disk in its
# place while the disk is missing.
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "Run with sudo."; exit 1; }
user=${SUDO_USER:-root}

if [[ $# -eq 0 ]]; then
  lsblk -o NAME,SIZE,FSTYPE,LABEL,UUID,MOUNTPOINTS
  echo; echo "Usage: sudo $0 [--format] /dev/PARTITION /mount/point"
  exit 0
fi

format=false
[[ $1 == --format ]] && { format=true; shift; }
[[ $# -eq 2 ]] || { echo "Usage: sudo $0 [--format] /dev/PARTITION /mount/point"; exit 1; }
dev=$1 target=$2
[[ -b $dev ]] || { echo "$dev is not a block device."; exit 1; }
[[ $(lsblk -no TYPE "$dev") == part ]] || { echo "$dev is a whole disk: create a partition first (e.g. with fdisk)."; exit 1; }
findmnt -S "$dev" >/dev/null && { echo "$dev is mounted at $(findmnt -no TARGET -S "$dev"): unmount it first."; exit 1; }

if $format; then
  lsblk -o NAME,SIZE,FSTYPE,LABEL,MOUNTPOINTS "$dev"
  read -rp "Everything on $dev will be erased. Type its name ($dev) to continue: " answer
  [[ $answer == "$dev" ]] || { echo "Cancelled."; exit 1; }
  mkfs.ext4 -F -L "$(basename "$target")" "$dev"
fi

fstype=$(blkid -s TYPE -o value "$dev")
uuid=$(blkid -s UUID -o value "$dev")
uid=$(id -u "$user") gid=$(id -g "$user")
opts="nofail,x-systemd.device-timeout=10s,x-systemd.before=docker.service"
case $fstype in
  # Wanted by the boot (as nofail was, which these replace) and by the disk, so plugging it back
  # in mounts it again.
  ext4)  opts="noatime,$opts,x-systemd.wanted-by=local-fs.target,x-systemd.wanted-by=$(systemd-escape -p --suffix=device "/dev/disk/by-uuid/$uuid")" ;;
  # exFAT has no owners: give everything to the server user, readable by its group only.
  exfat) opts="$opts,x-systemd.automount,uid=$uid,gid=$gid,fmask=0137,dmask=0027" ;;
  *) echo "$dev is '$fstype'; only ext4 and exfat are supported (use --format for ext4)."; exit 1 ;;
esac

mkdir -p "$target"
if ! mountpoint -q "$target" && [[ -z $(ls -A "$target") ]]; then chattr +i "$target"; fi
sed -i "\|^UUID=$uuid |d; \|[[:space:]]${target}[[:space:]]|d" /etc/fstab
printf 'UUID=%s  %s  %s  %s  0 %s\n' "$uuid" "$target" "$fstype" "$opts" "$([[ $fstype == ext4 ]] && echo 2 || echo 0)" >> /etc/fstab
systemctl daemon-reload
mount "$target"
[[ $fstype == ext4 ]] && chown "$user:$user" "$target"
findmnt "$target"
