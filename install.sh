#!/bin/sh
# Per-user install, no root needed: ~/.local/bin/susnap + menu entry.
set -e
cd "$(dirname "$0")"
mkdir -p ~/.local/bin ~/.local/share/applications ~/.local/share/icons/hicolor/256x256/apps
install -m755 susnap.py ~/.local/bin/susnap
install -m644 packaging/susnap.desktop ~/.local/share/applications/susnap.desktop
install -m644 packaging/susnap.png ~/.local/share/icons/hicolor/256x256/apps/susnap.png
echo "Installed. Launch: susnap  (or find SuSnap in your app menu)"
echo "Needs: snapd running, python3-tk. On openSUSE:"
echo "  sudo zypper install snapd python3-tk"
echo "  sudo systemctl enable --now snapd snapd.apparmor"
