#!/usr/bin/env bash
# ARCWYRE Flex + BluePhoenix Hybrid UEFI/BIOS Live ISO Builder (Debian 12 bookworm amd64)
#
# Replaces the Phase 0 stub with a complete, reproducible Phase 1-7 build pipeline:
#   Phase 1: Bootstrap Debian 12 (bookworm) amd64 rootfs via debootstrap
#   Phase 2: Install mainline Debian kernel, live-boot, firmware, XFCE, LightDM & recovery tools
#   Phase 3: Apply ARCWYRE Flex + BluePhoenix / PhoenixCore branding, launchers & wallpaper
#   Phase 4: Configure live user 'arc', LightDM autologin, ChromeOS SOF audio UCM & boot marker
#   Phase 5: Compress rootfs into /live/filesystem.squashfs (xz)
#   Phase 6: Build Hybrid MBR + GPT + El Torito BIOS + UEFI ESP ISO via grub-mkrescue / xorriso
#   Phase 7: Verify El Torito / Hybrid GPT-ESP boot structures & emit SHA-256 digest
#
# Writes only under $WORK and $BUILD_DIR; never writes to any block device.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROFILE_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
PHOENIX_OS_DIR="$(cd -- "$PROFILE_DIR/../.." && pwd)"
REPO_ROOT="$(cd -- "$PHOENIX_OS_DIR/../.." && pwd)"
LIVE_CHROOT="$PHOENIX_OS_DIR/live-build/config/includes.chroot"
BLUE_EDITION="$REPO_ROOT/editions/blue-phoenix"

RELEASE="${RELEASE:-bookworm}"
ARC_PASSWD="${ARC_PASSWD:-arc}"
BUILD_DIR="${BUILD_DIR:-$PROFILE_DIR/build}"
WORK="${WORK:-$BUILD_DIR/work}"
ISO_OUT="${ISO_OUT:-$BUILD_DIR/arcwyre-flex-0.1.iso}"
ROOTFS="$WORK/rootfs"
ISO_STAGE="$WORK/iso-stage"

if [[ "${1:-}" == "--audit-only" ]]; then
  echo "=== ARCWYRE Flex OS — Prerequisite Audit ==="
  for tool in debootstrap mksquashfs xorriso grub-mkrescue mformat; do
    if command -v "$tool" >/dev/null 2>&1; then
      echo "  [FOUND]   $tool"
    else
      echo "  [MISSING] $tool"
    fi
  done
  exit 0
fi

[[ $EUID -eq 0 ]] || { echo "[FAIL] Run as root (sudo $0)"; exit 1; }

for tool in debootstrap mksquashfs xorriso grub-mkrescue mformat; do
  command -v "$tool" >/dev/null 2>&1 || {
    echo "[FAIL] Missing prerequisite '$tool'. Install: debootstrap squashfs-tools xorriso mtools grub-common grub-pc-bin grub-efi-amd64-bin"
    exit 1
  }
done

cleanup_mounts() {
  for mp in "$ROOTFS/dev/pts" "$ROOTFS/dev" "$ROOTFS/proc" "$ROOTFS/sys"; do
    if mountpoint -q "$mp" 2>/dev/null; then
      umount -lf "$mp" 2>/dev/null || true
    fi
  done
}
trap cleanup_mounts EXIT

echo "=== ARCWYRE Flex + BluePhoenix Hybrid Live ISO Build ==="
echo "[INFO] Release:    $RELEASE (amd64)"
echo "[INFO] Work dir:   $WORK"
echo "[INFO] Output ISO: $ISO_OUT"

cleanup_mounts
rm -rf "$ROOTFS" "$ISO_STAGE"
mkdir -p "$BUILD_DIR" "$ROOTFS" "$ISO_STAGE/live" "$ISO_STAGE/boot/grub"

# Phase 1: Bootstrap Debian bookworm amd64 base
echo "[PHASE 1] Bootstrapping Debian $RELEASE (amd64)..."
debootstrap --arch=amd64 "$RELEASE" "$ROOTFS" http://deb.debian.org/debian

cat > "$ROOTFS/etc/apt/sources.list" <<EOF
deb http://deb.debian.org/debian $RELEASE main contrib non-free non-free-firmware
deb http://deb.debian.org/debian $RELEASE-updates main contrib non-free non-free-firmware
deb http://security.debian.org/debian-security $RELEASE-security main contrib non-free non-free-firmware
EOF

echo "arcwyre-flex" > "$ROOTFS/etc/hostname"
cat > "$ROOTFS/etc/hosts" <<'EOF'
127.0.0.1   localhost
127.0.1.1   arcwyre-flex
::1         localhost ip6-localhost ip6-loopback
EOF
cp -L /etc/resolv.conf "$ROOTFS/etc/resolv.conf"

mount --bind /dev "$ROOTFS/dev"
mount -t devpts devpts "$ROOTFS/dev/pts"
mount -t proc proc "$ROOTFS/proc"
mount -t sysfs sysfs "$ROOTFS/sys"

cat > "$ROOTFS/usr/sbin/policy-rc.d" <<'EOF'
#!/bin/sh
exit 101
EOF
chmod 0755 "$ROOTFS/usr/sbin/policy-rc.d"

# Phase 2: Install kernel, live-boot, firmware, XFCE desktop & recovery utilities
echo "[PHASE 2] Installing Linux kernel, live-boot, hardware firmware, XFCE & diagnostic tools..."
chroot "$ROOTFS" apt-get update -qq
chroot "$ROOTFS" env DEBIAN_FRONTEND=noninteractive apt-get install -y \
  linux-image-amd64 \
  live-boot \
  live-boot-initramfs-tools \
  initramfs-tools \
  systemd-sysv \
  dbus \
  udev \
  sudo \
  ca-certificates \
  curl \
  wget \
  iputils-ping \
  openssh-client \
  network-manager \
  network-manager-gnome \
  firmware-linux-free \
  firmware-misc-nonfree \
  firmware-iwlwifi \
  firmware-realtek \
  firmware-sof-signed \
  alsa-utils \
  alsa-ucm-conf \
  task-xfce-desktop \
  firefox-esr \
  python3-pyqt6 \
  python3-psutil \
  gparted \
  testdisk \
  smartmontools \
  htop \
  inxi \
  pciutils \
  usbutils

chroot "$ROOTFS" update-initramfs -u -k all

# Phase 3: Apply ARCWYRE Flex + BluePhoenix / PhoenixCore branding & applications
echo "[PHASE 3] Applying ARCWYRE Flex & BluePhoenix overlays..."
cp -a "$PROFILE_DIR/includes.chroot/." "$ROOTFS/"
chmod 0755 "$ROOTFS/usr/bin/recovery-center" "$ROOTFS/usr/bin/web-app-center"
install -Dm644 "$PROFILE_DIR/branding/arcwyre-flex.svg" \
  "$ROOTFS/usr/share/pixmaps/arcwyre-flex.svg"

if [[ -d "$LIVE_CHROOT/opt" ]]; then
  install -d -m 0755 "$ROOTFS/opt"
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

# Overlay ChromeOS SOF ALSA UCM profiles for unlocked UEFI Chromebooks (RW_LEGACY / Full ROM)
if command -v git >/dev/null 2>&1; then
  UCM_TMP="$WORK/alsa-ucm-conf-cros"
  rm -rf "$UCM_TMP"
  if git clone --depth 1 -q https://github.com/WeirdTreeThing/alsa-ucm-conf-cros "$UCM_TMP" 2>/dev/null; then
    install -d -m 0755 "$ROOTFS/usr/share/alsa/ucm2/conf.d"
    cp -a "$UCM_TMP/ucm2/." "$ROOTFS/usr/share/alsa/ucm2/"
    cp -a "$UCM_TMP/overrides/." "$ROOTFS/usr/share/alsa/ucm2/conf.d/"
    rm -rf "$UCM_TMP"
    echo "[INFO] Applied ChromeOS SOF ALSA UCM profiles."
  fi
fi

# Phase 4: Configure live user 'arc', LightDM autologin, and serial boot verification marker
echo "[PHASE 4] Configuring live user 'arc' and LightDM autologin..."
if ! chroot "$ROOTFS" id -u arc >/dev/null 2>&1; then
  chroot "$ROOTFS" useradd -m -s /bin/bash arc
fi
echo "arc:${ARC_PASSWD}" | chroot "$ROOTFS" chpasswd
for grp in sudo audio video plugdev netdev input render dialout; do
  chroot "$ROOTFS" usermod -a -G "$grp" arc 2>/dev/null || true
done

install -d -m 0750 "$ROOTFS/etc/sudoers.d"
cat > "$ROOTFS/etc/sudoers.d/90-arc-live" <<'EOF'
arc ALL=(ALL:ALL) NOPASSWD: ALL
EOF
chmod 0440 "$ROOTFS/etc/sudoers.d/90-arc-live"

if [[ -d "$ROOTFS/etc/skel" && -d "$ROOTFS/home/arc" ]]; then
  cp -a "$ROOTFS/etc/skel/." "$ROOTFS/home/arc/"
  chroot "$ROOTFS" chown -R arc:arc /home/arc
fi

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

cat > "$ROOTFS/etc/systemd/system/arcwyre-boot-marker.service" <<'EOF'
[Unit]
Description=ARCWYRE Flex Live Userspace Boot Verification Marker
After=multi-user.target

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'msg="[ARCWYRE_LIVE_BOOT_OK] hostname=$(hostname) kernel=$(uname -r)"; echo "$msg"; [ -w /dev/ttyS0 ] && echo "$msg" > /dev/ttyS0 || true'
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
install -d -m 0755 "$ROOTFS/etc/systemd/system/multi-user.target.wants"
ln -sf /etc/systemd/system/arcwyre-boot-marker.service \
  "$ROOTFS/etc/systemd/system/multi-user.target.wants/arcwyre-boot-marker.service"

cat > "$ROOTFS/etc/arcwyre-release" <<EOF
EDITION="ARCWYRE Flex + BluePhoenix Hybrid Live ISO"
ARCH="amd64"
DEBIAN_RELEASE="$RELEASE"
DEFAULT_USER="arc"
EOF
cat >> "$ROOTFS/etc/motd" <<'EOF'

ARCWYRE Flex / BluePhoenix Hybrid UEFI & BIOS Live USB
- Live User: arc (passwordless sudo in live session; default password: arc)
- Recovery diagnostics: recovery-center sysinfo | disk-health | network | export-logs
- Web App launchers: web-app-center list | install <app-id>
EOF

rm -f "$ROOTFS/usr/sbin/policy-rc.d"
chroot "$ROOTFS" apt-get clean
rm -rf "$ROOTFS/var/lib/apt/lists/"* "$ROOTFS/tmp/"* "$ROOTFS/var/tmp/"*
cleanup_mounts

# Phase 5: Extract kernel/initrd & compress squashfs
echo "[PHASE 5] Extracting kernel/initrd and compressing /live/filesystem.squashfs..."
VMLINUZ="$(ls -1 "$ROOTFS"/boot/vmlinuz-* | sort -V | tail -n1)"
INITRD="$(ls -1 "$ROOTFS"/boot/initrd.img-* | sort -V | tail -n1)"
[[ -f "$VMLINUZ" && -f "$INITRD" ]] || { echo "[FAIL] Missing kernel or initrd in $ROOTFS/boot"; exit 1; }
cp "$VMLINUZ" "$ISO_STAGE/live/vmlinuz"
cp "$INITRD" "$ISO_STAGE/live/initrd.img"

mksquashfs "$ROOTFS" "$ISO_STAGE/live/filesystem.squashfs" \
  -comp xz -b 1M -noappend

# Phase 6: Assemble Hybrid UEFI + Legacy BIOS ISO
echo "[PHASE 6] Building Hybrid UEFI + BIOS ISO with grub-mkrescue..."
cat > "$ISO_STAGE/boot/grub/grub.cfg" <<'EOF'
set default=0
set timeout=3

insmod all_video
insmod gfxterm
terminal_output console

menuentry "ARCWYRE Flex + BluePhoenix Live (x86_64 Desktop)" {
    linux /live/vmlinuz boot=live components quiet console=ttyS0,115200n8 console=tty0
    initrd /live/initrd.img
}

menuentry "ARCWYRE Flex + BluePhoenix Live (Safe Graphics / nomodeset)" {
    linux /live/vmlinuz boot=live components nomodeset console=ttyS0,115200n8 console=tty0
    initrd /live/initrd.img
}

menuentry "ARCWYRE Flex + BluePhoenix Recovery Console (Text Mode)" {
    linux /live/vmlinuz boot=live components systemd.unit=multi-user.target console=ttyS0,115200n8 console=tty0
    initrd /live/initrd.img
}
EOF

rm -f "$ISO_OUT"
grub-mkrescue -o "$ISO_OUT" "$ISO_STAGE" -- -volid "ARCWYRE_FLEX"

# Phase 7: Verify hybrid boot records & emit SHA-256
echo "[PHASE 7] Verifying El Torito BIOS/UEFI + Hybrid GPT/MBR layout..."
xorriso -indev "$ISO_OUT" -report_el_torito plain -report_system_area plain
ls -lh "$ISO_OUT"
sha256sum "$ISO_OUT"
echo "=== Build Complete: $ISO_OUT ==="
