#!/bin/sh
# Per-user install, no root needed: ~/.local/bin/ferrisnap + menu entry.
set -e
cd "$(dirname "$0")"
mkdir -p ~/.local/bin ~/.local/share/applications ~/.local/share/icons/hicolor/256x256/apps
install -m755 ferrisnap.py ~/.local/bin/ferrisnap
install -m644 packaging/ferrisnap.desktop ~/.local/share/applications/ferrisnap.desktop
install -m644 packaging/ferrisnap.png ~/.local/share/icons/hicolor/256x256/apps/ferrisnap.png
echo "Installed. Launch: ferrisnap  (or find FerriSnap in your app menu)"
echo "Needs: snapd running, python3-tk. On openSUSE:"
echo "  sudo zypper install snapd python3-tk"
echo "  sudo systemctl enable --now snapd snapd.apparmor"
