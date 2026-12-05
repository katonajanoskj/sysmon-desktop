#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PKG_NAME="sysmon-desktop"
VERSION="1.0.0"
ARCH="all"
BUILD_ROOT="${SCRIPT_DIR}/build/${PKG_NAME}_${VERSION}_${ARCH}"
DIST_DIR="${SCRIPT_DIR}/dist"
OUT_DEB="${DIST_DIR}/${PKG_NAME}_${VERSION}_${ARCH}.deb"

rm -rf "${BUILD_ROOT}"
mkdir -p \
  "${BUILD_ROOT}/DEBIAN" \
  "${BUILD_ROOT}/usr/bin" \
  "${BUILD_ROOT}/usr/share/applications" \
  "${BUILD_ROOT}/usr/share/icons/hicolor/scalable/apps" \
  "${BUILD_ROOT}/usr/share/doc/${PKG_NAME}" \
  "${BUILD_ROOT}/etc/xdg/autostart" \
  "${DIST_DIR}"

# Futtatható program
install -m 0755 "${SCRIPT_DIR}/sysmon_desktop.py" "${BUILD_ROOT}/usr/bin/${PKG_NAME}"

# Ikon (fehér chip sötétzöld alapon)
install -m 0644 "${SCRIPT_DIR}/assets/${PKG_NAME}.svg" \
  "${BUILD_ROOT}/usr/share/icons/hicolor/scalable/apps/${PKG_NAME}.svg"

# Dokumentáció és licenc
install -m 0644 "${SCRIPT_DIR}/README.md" "${BUILD_ROOT}/usr/share/doc/${PKG_NAME}/README.md"
install -m 0644 "${SCRIPT_DIR}/LICENSE" "${BUILD_ROOT}/usr/share/doc/${PKG_NAME}/copyright"

# Start menü bejegyzés
cat << 'EOF' > "${BUILD_ROOT}/usr/share/applications/${PKG_NAME}.desktop"
[Desktop Entry]
Type=Application
Name=Asztali Rendszerfigyelő
Name[en]=Desktop System Monitor
Comment=CPU szálankénti terhelés, hőmérséklet és RAM kijelzés az asztalon
Comment[en]=Lightweight desktop system monitor (per-thread CPU, temperature, RAM)
Exec=/usr/bin/sysmon-desktop
Icon=sysmon-desktop
Terminal=false
Categories=System;Monitor;Utility;
Keywords=cpu;ram;memory;temperature;monitor;sysmon;
StartupNotify=false
EOF
chmod 0644 "${BUILD_ROOT}/usr/share/applications/${PKG_NAME}.desktop"

# Automatikus indítás bejelentkezéskor (a tálcamenüből kikapcsolható)
cat << 'EOF' > "${BUILD_ROOT}/etc/xdg/autostart/${PKG_NAME}.desktop"
[Desktop Entry]
Type=Application
Name=Asztali Rendszerfigyelő
Comment=CPU, RAM és hőmérséklet kijelzés az asztalon
Exec=/usr/bin/sysmon-desktop
Icon=sysmon-desktop
Terminal=false
X-GNOME-Autostart-enabled=true
EOF
chmod 0644 "${BUILD_ROOT}/etc/xdg/autostart/${PKG_NAME}.desktop"

# DEBIAN/control
INSTALLED_SIZE=$(du -sk "${BUILD_ROOT}/usr" "${BUILD_ROOT}/etc" | awk '{s+=$1} END {print s}')
cat << EOF > "${BUILD_ROOT}/DEBIAN/control"
Package: ${PKG_NAME}
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: ${ARCH}
Installed-Size: ${INSTALLED_SIZE}
Maintainer: Katona <katona@localhost>
Depends: python3, python3-gi, python3-cairo, python3-psutil, gir1.2-gtk-3.0, gir1.2-ayatanaappindicator3-0.1 | gir1.2-appindicator3-0.1
Description: Asztali rendszerfigyelo widget tálcaikonnal (CPU, RAM, hőmérséklet)
 Könnyűsúlyú, átlátszó, átkattintható asztali rendszerfigyelő Linuxra.
 Folyamatosan mutatja a szálankénti CPU-terhelést, a CPU-hőmérsékletet
 és a memória (RAM) állapotát, tálcaikonos vezérléssel.
EOF

# DEBIAN/postinst
cat << 'EOF' > "${BUILD_ROOT}/DEBIAN/postinst"
#!/bin/sh
set -e
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
exit 0
EOF
chmod 0755 "${BUILD_ROOT}/DEBIAN/postinst"

# DEBIAN/prerm
cat << 'EOF' > "${BUILD_ROOT}/DEBIAN/prerm"
#!/bin/sh
set -e
pkill -TERM -f '/usr/bin/sysmon-desktop' >/dev/null 2>&1 || true
exit 0
EOF
chmod 0755 "${BUILD_ROOT}/DEBIAN/prerm"

# DEBIAN/postrm
cat << 'EOF' > "${BUILD_ROOT}/DEBIAN/postrm"
#!/bin/sh
set -e
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
exit 0
EOF
chmod 0755 "${BUILD_ROOT}/DEBIAN/postrm"

# Könyvtárjogosultságok normalizálása (dpkg-deb 0755-öt vár el)
find "${BUILD_ROOT}" -type d -exec chmod 0755 {} +

# .deb csomag legyártása (--root-owner-group biztosítja a helyes root:root tulajdonost)
dpkg-deb --root-owner-group --build "${BUILD_ROOT}" "${OUT_DEB}"

echo "Elkészült: ${OUT_DEB}"
