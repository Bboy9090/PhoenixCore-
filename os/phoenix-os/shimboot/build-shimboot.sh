#!/usr/bin/env bash
# ARCWYRE Flex shimboot builder. Run on a Debian/Ubuntu x86_64 Linux host as root.
# UNTESTED by the author of this script: validate on real hardware before relying on it.
#
#   sudo ARC_PASSWD='choose-one' ./build-shimboot.sh nissa
#
# Writes only image files under $WORK. It never writes to a block device; flash
# the resulting image yourself after verifying the target device.
set -euo pipefail

BOARD="${1:?usage: sudo ARC_PASSWD=... $0 <board>   (craask -> nissa)}"
: "${ARC_PASSWD:?set ARC_PASSWD (password for the 'arc' user)}"
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROFILE="$HERE/../profiles/arc-flex"
WORK="${WORK:-$PWD/shimboot-work}"
RELEASE="${RELEASE:-bookworm}"
[[ $EUID -eq 0 ]] || { echo "run as root"; exit 1; }

mkdir -p "$WORK"; cd "$WORK"
[[ -d shimboot ]] || git clone https://github.com/ading2210/shimboot
cd shimboot

# 1. Base Debian rootfs with XFCE (matches Flex) and the arc user.
ROOTFS="$WORK/flex-rootfs"
./build_rootfs.sh "$ROOTFS" "$RELEASE" \
  hostname=arcwyre-flex username=arc user_passwd="$ARC_PASSWD" \
  custom_packages="task-xfce-desktop network-manager sudo smartmontools"

# 2. Flex overlay (skel, /usr/bin recovery-center, web-app-center, ...) + branding.
cp -a "$PROFILE/includes.chroot/." "$ROOTFS/"
install -Dm644 "$PROFILE/branding/arcwyre-flex.svg" \
  "$ROOTFS/usr/share/pixmaps/arcwyre-flex.svg"
echo 'ARCWYRE Flex (shimboot)' > "$ROOTFS/etc/arcwyre-release"
chmod +x "$ROOTFS"/usr/bin/* 2>/dev/null || true

# 3. Download shim + recovery image, patch drivers/firmware, assemble image.
#    rootfs_dir is copied by upstream before its patches are applied.
./build_complete.sh "$BOARD" rootfs_dir="$ROOTFS" release="$RELEASE" compress_img=1

echo "Done. Image is under $WORK/shimboot/data/. SHA-256:"
sha256sum data/shimboot_"$BOARD".bin* 2>/dev/null || true
