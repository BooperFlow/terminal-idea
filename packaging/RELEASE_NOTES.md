Terminal IDEA — IntelliJ-style IDE for Java, Kotlin, C, C++, Python, Rust, Go, JavaScript, TypeScript and assembly that runs in a terminal
(Linux, macOS and Windows).

## Install

### Debian / Ubuntu (recommended, ~100 KB)

```sh
wget https://github.com/BooperFlow/terminal-idea/releases/latest/download/terminal-idea_all.deb
sudo apt install ./terminal-idea_all.deb
```

Java, Python, C, C++ and assembly work right away. More languages: `tidea --install-languages rust,go,javascript,kotlin`.

Uses the system `python3` and JDK (`openjdk-25-jdk-headless`) from apt. The package adds a signed APT
repository, so later versions arrive with `sudo apt upgrade`.

### Other distributions: AppImage (self-contained, ~68 MB)

```sh
chmod +x Terminal_IDEA-x86_64.AppImage && ./Terminal_IDEA-x86_64.AppImage --install    # ARM: Terminal_IDEA-aarch64.AppImage
```
Bundles Python and Java 25 but prefers a system JDK when one is installed; updates itself from these releases.

### Windows

`TerminalIDEA-Setup-x64.exe` (per-user installer, no admin rights) or the portable `TerminalIDEA-windows-x64.zip`.
Setup asks which programming languages you want to use and downloads them. Run the IDE in Windows Terminal.
With the zip: `tidea --install-languages java,python`.

### macOS

`TerminalIDEA-macos-arm64.zip` (Apple silicon) or `TerminalIDEA-macos-x64.zip` (Intel): unzip, then `xattr -dr com.apple.quarantine tidea && ./tidea/tidea`
(the app is not signed by Apple). Needs a JDK 17+ (`brew install openjdk`). Or with Homebrew:

```sh
brew tap booperflow/terminal-idea https://github.com/BooperFlow/terminal-idea && brew install terminal-idea
```

All changes: [CHANGELOG.md](https://github.com/BooperFlow/terminal-idea/blob/main/CHANGELOG.md).
Checksums of every file: `SHA256SUMS`.
