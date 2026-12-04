#!/usr/bin/env bash
# Builds dist/terminal-idea_<version>_all.deb: only the IDE itself (~100 KB).
# Python, Java and terminal libraries come from Debian/Ubuntu packages and are updated by `apt upgrade`.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="$(sed -n "s/^__version__ = '\(.*\)'/\1/p" "$ROOT/tidea/__init__.py")"
PKG="$ROOT/build/deb/terminal-idea"
OUT="$ROOT/dist/terminal-idea_${VERSION}_all.deb"
KEYRING="$ROOT/packaging/apt/terminal-idea-archive-keyring.gpg"

if command -v javac >/dev/null 2>&1; then JAVAC=(javac); else JAVAC=(java -m jdk.compiler/com.sun.tools.javac.Main); fi

rm -rf "$PKG" && mkdir -p "$PKG/DEBIAN" "$PKG/usr/bin" "$PKG/usr/share/terminal-idea" "$PKG/usr/share/applications" \
    "$PKG/usr/share/icons/hicolor/scalable/apps" "$PKG/usr/share/doc/terminal-idea" "$ROOT/dist"

cp -r "$ROOT/tidea" "$PKG/usr/share/terminal-idea/"
find "$PKG" -name '__pycache__' -prune -exec rm -rf {} +
"${JAVAC[@]}" --release 17 -nowarn -d "$PKG/usr/share/terminal-idea/tidea/java/classes" "$ROOT/tidea/java/IdeaHelper.java" "$ROOT/tidea/java/IdeaDebugger.java"
install -m 755 "$ROOT/packaging/deb/tidea" "$PKG/usr/bin/tidea"
install -m 644 "$ROOT/packaging/terminal-idea.desktop" "$PKG/usr/share/applications/terminal-idea.desktop"
install -m 644 "$ROOT/packaging/terminal-idea.svg" "$PKG/usr/share/icons/hicolor/scalable/apps/terminal-idea.svg"
install -m 644 "$ROOT/README.md" "$PKG/usr/share/doc/terminal-idea/README.md"
printf 'Terminal IDEA\nSource: https://github.com/BooperFlow/terminal-idea\n' > "$PKG/usr/share/doc/terminal-idea/copyright"
install -m 755 "$ROOT/packaging/deb/postinst" "$ROOT/packaging/deb/prerm" "$PKG/DEBIAN/"

if [ -f "$KEYRING" ]; then   # the package registers its own APT repository -> updates via `apt upgrade`
    mkdir -p "$PKG/usr/share/keyrings" "$PKG/etc/apt/sources.list.d"
    install -m 644 "$KEYRING" "$PKG/usr/share/keyrings/terminal-idea-archive-keyring.gpg"
    install -m 644 "$ROOT/packaging/deb/terminal-idea.sources" "$PKG/etc/apt/sources.list.d/terminal-idea.sources"
    echo "/etc/apt/sources.list.d/terminal-idea.sources" > "$PKG/DEBIAN/conffiles"
fi

cat > "$PKG/DEBIAN/control" <<CONTROL
Package: terminal-idea
Version: $VERSION
Section: devel
Priority: optional
Architecture: all
Depends: python3 (>= 3.8), openjdk-25-jdk-headless | java-sdk-headless
Recommends: openjdk-25-jdk-headless, openjdk-25-jre, gcc, g++, gdb, nasm, git, python3-pyflakes, python3-jedi, zenity | kdialog, xclip | wl-clipboard
Suggests: clangd, python3-pylsp, rustc, cargo, rust-analyzer, rustfmt, maven, cmake, golang-go, gopls, nodejs, node-typescript
Installed-Size: $(du -sk "$PKG" | cut -f1)
Maintainer: BooperFlow <357369894+BooperFlow@users.noreply.github.com>
Homepage: https://github.com/BooperFlow/terminal-idea
Description: IntelliJ-style IDE for the terminal: Java, Python, C, C++, assembly and more
 Project view, tabs, Darcula highlighting, on-the-fly javac error analysis,
 type-aware completion with auto-import, live/postfix templates, quick fixes,
 Generate, Rename, Reformat, run with console input, a debugger (JDI, gdb,
 Python bdb) with breakpoints, stepping, variables and watches, built-in
 terminal, Claude Code and OpenCode, Java 25 compact source files and Karel.
 Uses the system python3 (curses), JDK, gcc/g++ and gdb.
CONTROL

dpkg-deb --root-owner-group --build "$PKG" "$OUT" >/dev/null
echo "Built $OUT ($(du -h "$OUT" | cut -f1))"
