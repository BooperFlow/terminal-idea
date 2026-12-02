#!/usr/bin/env bash
# Usage: build-apt-repo.sh <dir with .deb files> <output dir>
# Creates a signed APT repository (suite "stable", component "main") for GitHub Pages.
# The signing key must already be imported into gpg (CI: secret APT_SIGNING_KEY).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEBS="$1"; OUT="$2"
rm -rf "$OUT" && mkdir -p "$OUT/pool/main/t/terminal-idea"
cp "$DEBS"/*.deb "$OUT/pool/main/t/terminal-idea/"
cd "$OUT"
for arch in all amd64 arm64 armhf i386 riscv64; do
    mkdir -p "dists/stable/main/binary-$arch"
    apt-ftparchive packages pool > "dists/stable/main/binary-$arch/Packages"
    gzip -9kn "dists/stable/main/binary-$arch/Packages"
done
apt-ftparchive \
    -o APT::FTPArchive::Release::Origin="Terminal IDEA" \
    -o APT::FTPArchive::Release::Label="Terminal IDEA" \
    -o APT::FTPArchive::Release::Suite=stable \
    -o APT::FTPArchive::Release::Codename=stable \
    -o APT::FTPArchive::Release::Components=main \
    -o "APT::FTPArchive::Release::Architectures=all amd64 arm64 armhf i386 riscv64" \
    -o APT::FTPArchive::Release::Description="Terminal IDEA - Java IDE for the terminal" \
    release dists/stable > dists/stable/Release
gpg --batch --yes --clearsign -o dists/stable/InRelease dists/stable/Release
gpg --batch --yes -abs -o dists/stable/Release.gpg dists/stable/Release
cp "$ROOT/packaging/apt/terminal-idea-archive-keyring.gpg" terminal-idea.gpg
DEB="$(ls pool/main/t/terminal-idea/*.deb | head -1)"
cat > index.html <<HTML
<!doctype html><meta charset="utf-8"><title>Terminal IDEA APT repository</title>
<style>body{font:16px/1.5 sans-serif;max-width:46em;margin:2em auto;padding:0 1em}pre{background:#2b2b2b;color:#a9b7c6;padding:1em;overflow:auto}</style>
<h1>Terminal IDEA — APT repository</h1>
<p>Install once; afterwards <code>sudo apt upgrade</code> keeps the IDE up to date.</p>
<pre>wget https://booperflow.github.io/terminal-idea/$DEB
sudo apt install ./$(basename "$DEB")</pre>
<p>The package adds this repository (<code>/etc/apt/sources.list.d/terminal-idea.sources</code>, signed by
<a href="terminal-idea.gpg">terminal-idea.gpg</a>). Source: <a href="https://github.com/BooperFlow/terminal-idea">GitHub</a>.</p>
HTML
touch .nojekyll
echo "APT repository ready in $OUT"
