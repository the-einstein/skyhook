#!/bin/sh
# Removes what install.sh added. Settings and history stay in ~/.config/skyhook and ~/.local/share/skyhook.
set -eu
conf="${XDG_CONFIG_HOME:-$HOME/.config}"
systemctl --user disable --now skyhook.service 2>/dev/null || true
rm -f "$conf/systemd/user/skyhook.service"
[ ! -f "$conf/niri/config.kdl" ] || sed -i '\|include "./skyhook.kdl"|d' "$conf/niri/config.kdl"
rm -f "$conf/niri/skyhook.kdl"
systemctl --user daemon-reload
uv tool uninstall skyhook
