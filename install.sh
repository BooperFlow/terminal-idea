#!/bin/sh
# Installs the `tidea` command into ~/.local/bin and a desktop entry (opens in your terminal).
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
BIN="${HOME}/.local/bin"
mkdir -p "$BIN"
ln -sf "$DIR/bin/tidea" "$BIN/tidea"
echo "Installed: $BIN/tidea -> $DIR/bin/tidea"

APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$APPS"
cat > "$APPS/terminal-idea.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Terminal IDEA
Comment=Java IDE in the terminal
Exec=$BIN/tidea
Terminal=true
Categories=Development;IDE;Java;
EOF
echo "Desktop entry: $APPS/terminal-idea.desktop"

command -v python3 >/dev/null || echo "WARNING: python3 not found"
command -v java >/dev/null || echo "WARNING: java not found: sudo apt install openjdk-21-jdk"
case ":$PATH:" in
  *":$BIN:"*) ;;
  *) echo "NOTE: add $BIN to PATH (e.g. in ~/.bashrc: export PATH=\"\$HOME/.local/bin:\$PATH\")" ;;
esac
