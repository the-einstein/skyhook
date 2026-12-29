#!/bin/sh
# Installs Skyhook for this user: the command, a user service and niri shortcuts. No root needed.
set -eu
cd "$(dirname "$0")"
command -v uv >/dev/null || { echo "uv is needed: https://docs.astral.sh/uv/"; exit 1; }
uv tool install --quiet --force --reinstall-package skyhook -p 3.12 .
bin="$(uv tool dir --bin)/skyhook"

unit="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$unit"
sed "s|@BIN@|$bin|g" packaging/skyhook.service > "$unit/skyhook.service"

niri="${XDG_CONFIG_HOME:-$HOME/.config}/niri"
if [ -f "$niri/config.kdl" ]; then
    sed "s|@BIN@|$bin|g" packaging/skyhook.kdl > "$niri/skyhook.kdl"
    if ! grep -q 'include "./skyhook.kdl"' "$niri/config.kdl"; then
        backup="$niri/config.kdl.before-skyhook"
        [ -e "$backup" ] || cp "$niri/config.kdl" "$backup"
        printf 'include "./skyhook.kdl"\n' >> "$niri/config.kdl"
    fi
    if ! niri validate -c "$niri/config.kdl" >/dev/null 2>&1; then
        sed -i '\|include "./skyhook.kdl"|d' "$niri/config.kdl"
        echo "niri did not accept the shortcuts, so they were left out. Check: niri validate"
    fi
fi

systemctl --user daemon-reload
systemctl --user enable --quiet skyhook.service
systemctl --user restart skyhook.service
echo "Installed. Super+Space talks, Super+A types, Super+Backspace stops."
