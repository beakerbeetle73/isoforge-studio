#!/bin/bash
set -e

PKG_NAME="isoforge-studio"
VERSION="${1:-1.1.0}"
ARCH="all"
BUILD_ROOT="build/deb-pkg"
OUT_DIR="dist"

rm -rf "$BUILD_ROOT"
mkdir -p "$BUILD_ROOT/DEBIAN"
mkdir -p "$BUILD_ROOT/opt/$PKG_NAME"
mkdir -p "$BUILD_ROOT/usr/bin"
mkdir -p "$BUILD_ROOT/usr/share/applications"
mkdir -p "$BUILD_ROOT/usr/share/mime/packages"
mkdir -p "$BUILD_ROOT/usr/share/icons/hicolor/128x128/apps"
mkdir -p "$OUT_DIR"

# 1. Copy application files (excluding backups and __pycache__)
cp -f app.py "$BUILD_ROOT/opt/$PKG_NAME/"
[ -f theme.css ] && cp -f theme.css "$BUILD_ROOT/opt/$PKG_NAME/"
rsync -a --exclude='__pycache__' --exclude='*.bak' --exclude='*~' isoforge/ "$BUILD_ROOT/opt/$PKG_NAME/isoforge/"

# Bundle app icon if present on host
ICON_SRC="$HOME/ScaraLinux-Branding-Assets/icons/scaralinux-logo-128x128.png"
if [ -f "$ICON_SRC" ]; then
    cp -f "$ICON_SRC" "$BUILD_ROOT/usr/share/icons/hicolor/128x128/apps/isoforge-studio.png"
    ICON_NAME="isoforge-studio"
else
    ICON_NAME="media-optical"
fi

# 2. Create /usr/bin/isoforge-studio launcher
cat << 'LAUNCHER' > "$BUILD_ROOT/usr/bin/isoforge-studio"
#!/bin/bash
xhost +SI:localuser:root >/dev/null 2>&1 || true
cd /opt/isoforge-studio
exec python3 /opt/isoforge-studio/app.py "$@"
LAUNCHER
chmod 755 "$BUILD_ROOT/usr/bin/isoforge-studio"

# 3. Create .desktop entry for application menus & double-clicking .isoforge files
cat << DESKTOP > "$BUILD_ROOT/usr/share/applications/org.isoforge.Studio.desktop"
[Desktop Entry]
Type=Application
Name=IsoForge Studio
Comment=Build, theme, and test custom Ubuntu/Debian-based Linux ISOs
Exec=/usr/bin/isoforge-studio %F
Icon=${ICON_NAME}
Terminal=false
Categories=System;Utility;
MimeType=application/x-isoforge-project;
StartupWMClass=org.isoforge.Studio
DESKTOP

# 4. Register .isoforge project MIME type
cat << 'MIME' > "$BUILD_ROOT/usr/share/mime/packages/isoforge-project.xml"
<?xml version="1.0" encoding="UTF-8"?>
<mime-info xmlns="http://www.freedesktop.org/standards/shared-mime-info">
  <mime-type type="application/x-isoforge-project">
    <comment>IsoForge Studio Project</comment>
    <glob pattern="*.isoforge"/>
  </mime-type>
</mime-info>
MIME

# 5. Create DEBIAN/control with all system dependencies
cat << CONTROL > "$BUILD_ROOT/DEBIAN/control"
Package: ${PKG_NAME}
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: ${ARCH}
Maintainer: ScaraLinux Team <dev@scaralinux.org>
Depends: python3, python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1, xorriso, squashfs-tools, systemd-container, qemu-system-x86, ovmf, polkitd | policykit-1, rsync, psmisc
Description: IsoForge Studio - Custom Linux ISO Builder & QEMU Tester
 Visual Libadwaita studio for extracting, customizing, branding,
 mastering hybrid UEFI/BIOS ISOs, and previewing them in QEMU/KVM.
CONTROL

# 6. Post-install & post-remove scripts to refresh desktop/MIME caches
cat << 'POSTINST' > "$BUILD_ROOT/DEBIAN/postinst"
#!/bin/sh
set -e
update-desktop-database -q /usr/share/applications 2>/dev/null || true
update-mime-database /usr/share/mime 2>/dev/null || true
gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor 2>/dev/null || true
POSTINST
chmod 755 "$BUILD_ROOT/DEBIAN/postinst"

cat << 'POSTRM' > "$BUILD_ROOT/DEBIAN/postrm"
#!/bin/sh
set -e
update-desktop-database -q /usr/share/applications 2>/dev/null || true
update-mime-database /usr/share/mime 2>/dev/null || true
POSTRM
chmod 755 "$BUILD_ROOT/DEBIAN/postrm"

# 7. Build the .deb package
dpkg-deb --build --root-owner-group "$BUILD_ROOT" "$OUT_DIR/${PKG_NAME}_${VERSION}_${ARCH}.deb"
echo "✓ Built package: $OUT_DIR/${PKG_NAME}_${VERSION}_${ARCH}.deb"
