#!/usr/bin/env bash
# Builds dist/Terminal_IDEA-x86_64.AppImage: a self-contained app with its own
# Python (python-build-standalone) and a jlink'ed Java 25 runtime (Eclipse Temurin).
# Requirements on the build machine: bash, curl, tar, sha256sum, mksquashfs (squashfs-tools).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUILD="$ROOT/build"
DL="$BUILD/downloads"
APPDIR="$BUILD/AppDir"
DIST="$ROOT/dist"
VERSION="$(sed -n "s/^__version__ = '\(.*\)'/\1/p" "$ROOT/tidea/__init__.py")"
# Stable file name: in-place self-updates keep the `tidea` symlink and menu entry valid.
OUT="$DIST/Terminal_IDEA-x86_64.AppImage"

# Pinned inputs (immutable release files, verified by SHA-256).
PY_FILE="cpython-3.12.16+20261201-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
PY_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20261201/cpython-3.12.16%2B20261201-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
PY_SHA="9c494efad4224aa6f6ed2e0083ff26abd2a743c6698451fd99758974b453a617"
JDK_FILE="OpenJDK25U-jdk_x64_linux_hotspot_25.0.5.1_2.tar.gz"
JDK_URL="https://github.com/adoptium/temurin25-binaries/releases/download/jdk-25.0.5.1%2B2/OpenJDK25U-jdk_x64_linux_hotspot_25.0.5.1_2.tar.gz"
JDK_SHA="760f91b22c3efc9bd1b64ff950598231be82928cc807e30691a0e7a2995a62c0"
# AppImage type2 runtime (static, needs no libfuse2 on the user's machine). Set RUNTIME_SHA to pin it.
RUNTIME_URL="https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-x86_64"
RUNTIME_SHA="${RUNTIME_SHA:-}"

# Java modules: all of Java SE + compiler (code analysis), JDI/JDWP (debugging), locales, crypto.
JAVA_MODULES="java.se,jdk.compiler,jdk.jdi,jdk.jdwp.agent,jdk.zipfs,jdk.unsupported,jdk.charsets,jdk.localedata,jdk.crypto.ec,jdk.crypto.cryptoki,jdk.httpserver,jdk.random,jdk.management,jdk.attach,jdk.net,jdk.jfr,jdk.jshell,jdk.editpad"

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }

fetch() {  # url file sha256(optional)
    local url="$1" file="$DL/$2" sha="${3:-}"
    if [ ! -f "$file" ]; then
        log "Downloading $2"
        curl -fL --retry 3 --connect-timeout 20 -o "$file.part" "$url"
        mv "$file.part" "$file"
    fi
    if [ -n "$sha" ]; then
        echo "$sha  $file" | sha256sum -c --quiet - || { echo "Checksum mismatch for $2" >&2; rm -f "$file"; exit 1; }
    else
        log "sha256 $(sha256sum "$file" | cut -d' ' -f1)  $2 (unpinned)"
    fi
}

for tool in curl tar sha256sum mksquashfs; do
    command -v "$tool" >/dev/null || { echo "Missing build tool: $tool" >&2; exit 1; }
done
mkdir -p "$DL" "$DIST"

fetch "$PY_URL" "$PY_FILE" "$PY_SHA"
fetch "$JDK_URL" "$JDK_FILE" "$JDK_SHA"
fetch "$RUNTIME_URL" "runtime-x86_64" "$RUNTIME_SHA"

log "Preparing AppDir"
rm -rf "$APPDIR" "$BUILD/python" "$BUILD/jdk"
mkdir -p "$APPDIR/usr/lib/tidea" "$APPDIR/usr/share/terminfo" "$BUILD/jdk"

log "Unpacking Python"
tar -xzf "$DL/$PY_FILE" -C "$BUILD"                    # -> $BUILD/python
mv "$BUILD/python" "$APPDIR/usr/python"
PYLIB="$(echo "$APPDIR"/usr/python/lib/python3.*)"
rm -rf "$PYLIB"/{test,idlelib,tkinter,turtledemo,ensurepip,lib2to3,pydoc_data,unittest/test,sqlite3/test} \
       "$PYLIB"/site-packages/pip* "$PYLIB"/config-3.* \
       "$APPDIR"/usr/python/{include,share} "$APPDIR"/usr/python/lib/{tcl*,tk*,itcl*,thread*,libtcl*,libtk*,pkgconfig} \
       "$PYLIB"/lib-dynload/_tkinter* "$APPDIR"/usr/python/bin/{idle3*,pip*,pydoc3*,2to3*,python3*-config}
"$APPDIR/usr/python/bin/python3" -c "import curses, _curses; print('bundled python', __import__('sys').version.split()[0], 'with curses')"

log "Creating Java runtime with jlink"
tar -xzf "$DL/$JDK_FILE" -C "$BUILD/jdk" --strip-components=1
# keep only modules that exist in this JDK version
AVAILABLE="$("$BUILD/jdk/bin/java" --list-modules | sed 's/@.*//' | tr '\n' ' ')"
MODS=""
for m in ${JAVA_MODULES//,/ }; do
    case " $AVAILABLE " in *" $m "*) MODS="$MODS${MODS:+,}$m" ;; *) log "skipping module $m (not in this JDK)" ;; esac
done
"$BUILD/jdk/bin/jlink" --add-modules "$MODS" --strip-debug --no-header-files --no-man-pages \
    --include-locales=en,ru,uk,de,fr --generate-cds-archive --output "$APPDIR/usr/jre"
"$APPDIR/usr/jre/bin/java" -version 2>&1 | head -1

log "Adding Terminal IDEA $VERSION"
cp -r "$ROOT/tidea" "$APPDIR/usr/lib/tidea/"
find "$APPDIR/usr/lib/tidea" -name '__pycache__' -prune -exec rm -rf {} +
rm -rf "$APPDIR/usr/lib/tidea/tidea/java/classes"
"$BUILD/jdk/bin/javac" --release 17 -nowarn -d "$APPDIR/usr/lib/tidea/tidea/java/classes" "$ROOT/tidea/java/IdeaHelper.java" "$ROOT/tidea/java/IdeaDebugger.java"
"$APPDIR/usr/python/bin/python3" -m compileall -q -j0 "$APPDIR/usr/lib/tidea" "$PYLIB" >/dev/null || true

log "Bundling fallback terminfo entries"
for name in xterm xterm-256color xterm-color xterm-direct screen screen-256color tmux tmux-256color linux \
            vt100 vt220 dumb rxvt-unicode rxvt-unicode-256color xterm-kitty alacritty foot foot-direct \
            wezterm st-256color konsole konsole-256color gnome gnome-256color putty putty-256color; do
    for dir in /lib/terminfo /usr/share/terminfo /etc/terminfo; do
        f="$dir/${name:0:1}/$name"
        if [ -f "$f" ]; then
            mkdir -p "$APPDIR/usr/share/terminfo/${name:0:1}"
            cp -L "$f" "$APPDIR/usr/share/terminfo/${name:0:1}/"
            break
        fi
    done
done

log "AppRun, desktop entry, icon"
install -m 755 "$ROOT/packaging/AppRun" "$APPDIR/AppRun"
cp "$ROOT/packaging/terminal-idea.desktop" "$ROOT/packaging/terminal-idea.svg" "$APPDIR/"
ln -sf terminal-idea.svg "$APPDIR/.DirIcon"
mkdir -p "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/scalable/apps" "$APPDIR/usr/share/metainfo"
cp "$ROOT/packaging/terminal-idea.desktop" "$APPDIR/usr/share/applications/"
cp "$ROOT/packaging/terminal-idea.svg" "$APPDIR/usr/share/icons/hicolor/scalable/apps/"

log "Self-test inside the AppDir"
TIDEA_SPAWNED=1 "$APPDIR/AppRun" --selftest

log "Packing squashfs"
rm -f "$BUILD/app.squashfs" "$OUT"
mksquashfs "$APPDIR" "$BUILD/app.squashfs" -root-owned -noappend -comp zstd -Xcompression-level 19 -b 1M -quiet
cat "$DL/runtime-x86_64" "$BUILD/app.squashfs" > "$OUT"
chmod +x "$OUT"
log "Done: $OUT ($(du -h "$OUT" | cut -f1))"
