#!/usr/bin/env bash
# ARCWYRE Flex / BluePhoenix shimboot builder for ChromeOS RMA shim targets.
# Run on a Debian/Ubuntu x86_64 Linux host (or GitHub Actions runner) as root.
# NOTE: Hardware boot validation must still be performed on the target Chromebook.
#
#   sudo ./build-shimboot.sh nissa
#   # Optional custom password for user 'arc' (defaults to 'arc' like upstream shimboot):
#   sudo ARC_PASSWD='choose-one' ./build-shimboot.sh nissa
#
# Writes only image files under $WORK. Never writes to any block device; flash
# the resulting image yourself after verifying the target removable drive.
set -euo pipefail

BOARD="${1:?usage: sudo [ARC_PASSWD=...] $0 <board>   (Acer Spin 511 craask/craaskbowl -> nissa)}"
ARC_PASSWD="${ARC_PASSWD:-arc}"
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PHOENIX_OS_DIR="$(cd -- "$HERE/.." && pwd)"
REPO_ROOT="$(cd -- "$PHOENIX_OS_DIR/../.." && pwd)"
PROFILE="$PHOENIX_OS_DIR/profiles/arc-flex"
LIVE_CHROOT="$PHOENIX_OS_DIR/live-build/config/includes.chroot"
BLUE_EDITION="$REPO_ROOT/editions/blue-phoenix"
WORK="${WORK:-$PWD/shimboot-work}"
RELEASE="${RELEASE:-bookworm}"

[[ $EUID -eq 0 ]] || { echo "run as root"; exit 1; }

mkdir -p "$WORK"
cd "$WORK"
[[ -d shimboot ]] || git clone https://github.com/ading2210/shimboot
cd shimboot

# 1. Base Debian bookworm XFCE rootfs with the 'arc' user and required runtime packages.
ROOTFS="$WORK/flex-rootfs"
./build_rootfs.sh "$ROOTFS" "$RELEASE" \
  hostname=arcwyre-flex \
  username=arc \
  user_passwd="$ARC_PASSWD" \
  custom_packages="task-xfce-desktop network-manager network-manager-gnome sudo smartmontools iputils-ping firefox-esr python3-pyqt6 python3-psutil curl"

# 2. Apply ARCWYRE Flex overlay (skel XFCE panel, /usr/bin/recovery-center, /usr/bin/web-app-center).
cp -a "$PROFILE/includes.chroot/." "$ROOTFS/"
chmod 0755 "$ROOTFS/usr/bin/recovery-center" "$ROOTFS/usr/bin/web-app-center"
install -Dm644 "$PROFILE/branding/arcwyre-flex.svg" \
  "$ROOTFS/usr/share/pixmaps/arcwyre-flex.svg"

# 3. Apply PhoenixCore / BluePhoenix apps & artwork from the repo if present.
if [[ -d "$LIVE_CHROOT/opt" ]]; then
  cp -a "$LIVE_CHROOT/opt/." "$ROOTFS/opt/"
fi
if [[ -f "$LIVE_CHROOT/usr/local/bin/phoenix-gamemode" ]]; then
  install -Dm755 "$LIVE_CHROOT/usr/local/bin/phoenix-gamemode" \
    "$ROOTFS/usr/local/bin/phoenix-gamemode"
fi
if [[ -f "$LIVE_CHROOT/usr/share/applications/phoenix-gamemode.desktop" ]]; then
  install -Dm644 "$LIVE_CHROOT/usr/share/applications/phoenix-gamemode.desktop" \
    "$ROOTFS/usr/share/applications/phoenix-gamemode.desktop"
fi
if [[ -f "$ROOTFS/opt/phoenix-apps/arcwyre/main.py" ]]; then
  install -d -m 0755 "$ROOTFS/usr/share/applications"
  cat > "$ROOTFS/usr/share/applications/arcwyre-control-center.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Arcwyre Control Center
Comment=PhoenixCore / Arcwyre application suite hub
Exec=python3 /opt/phoenix-apps/arcwyre/main.py
Icon=/usr/share/pixmaps/arcwyre-flex.svg
Terminal=false
Categories=System;Utility;
EOF
fi
if [[ -d "$BLUE_EDITION/assets" ]]; then
  install -d -m 0755 "$ROOTFS/usr/share/backgrounds/phoenixcore"
  cp -a "$BLUE_EDITION/assets/." "$ROOTFS/usr/share/backgrounds/phoenixcore/"
  if [[ -f "$ROOTFS/usr/share/backgrounds/phoenixcore/blue-horizon.png" ]]; then
    chroot "$ROOTFS" update-alternatives --install \
      /usr/share/images/desktop-base/desktop-background \
      desktop-background \
      /usr/share/backgrounds/phoenixcore/blue-horizon.png 200 || true
    chroot "$ROOTFS" update-alternatives --set \
      desktop-background \
      /usr/share/backgrounds/phoenixcore/blue-horizon.png || true
  fi
fi

# 4. Seed /home/arc from /etc/skel (since build_rootfs.sh created /home/arc before overlay copy)
#    and configure LightDM autologin + branding.
if [[ -d "$ROOTFS/etc/skel" && -d "$ROOTFS/home/arc" ]]; then
  cp -a "$ROOTFS/etc/skel/." "$ROOTFS/home/arc/"
  chroot "$ROOTFS" chown -R arc:arc /home/arc
fi
chroot "$ROOTFS" usermod -a -G audio,video,plugdev,netdev,input,render,dialout arc 2>/dev/null || true

install -d -m 0755 "$ROOTFS/etc/lightdm/lightdm.conf.d" "$ROOTFS/etc/lightdm/lightdm-gtk-greeter.conf.d"
cat > "$ROOTFS/etc/lightdm/lightdm.conf.d/50-arcwyre-autologin.conf" <<'EOF'
[Seat:*]
autologin-user=arc
autologin-user-timeout=0
EOF
if [[ -f "$ROOTFS/usr/share/backgrounds/phoenixcore/blue-horizon.png" ]]; then
  cat > "$ROOTFS/etc/lightdm/lightdm-gtk-greeter.conf.d/50-arcwyre.conf" <<'EOF'
[greeter]
background=/usr/share/backgrounds/phoenixcore/blue-horizon.png
EOF
fi

cat > "$ROOTFS/etc/arcwyre-release" <<EOF
EDITION="ARCWYRE Flex + BluePhoenix Overlay (Shimboot)"
BOARD="$BOARD"
DEBIAN_RELEASE="$RELEASE"
DEFAULT_USER="arc"
EOF
cat >> "$ROOTFS/etc/motd" <<'EOF'

ARCWYRE Flex / PhoenixCore Shimboot Live USB
- User: arc (change default password after first boot with: passwd)
- Expand USB root filesystem to fill drive: sudo expand_rootfs
- Recovery diagnostics: recovery-center sysinfo | disk-health | network | export-logs
- Web App launchers: web-app-center list | install <app-id>
EOF

# 5. Download ChromeOS recovery image + RMA shim, patch firmware/kernel modules, assemble disk image.
./build_complete.sh "$BOARD" rootfs_dir="$ROOTFS" release="$RELEASE" compress_img=1 quiet=1

echo "Done. Images under $WORK/shimboot/data/:"
ls -lh data/shimboot_"$BOARD".*
sha256sum data/shimboot_"$BOARD".* 2>/dev/null || true
