# Terminal IDEA

**English** · [Русский](README.ru.md)

An IDE that runs in your terminal and works like IntelliJ IDEA: the same layout, the same shortcuts.
For **Java, Kotlin, C, C++, Python, Rust, Go, JavaScript, TypeScript and assembly** on Linux, macOS and Windows.

![Writing and running a Java program in Terminal IDEA](docs/demo.svg)

- **Code**: completion, errors as you type, quick fixes (Alt+Enter), refactorings, go to declaration, search everywhere.
  Uses language servers (clangd, pyright, rust-analyzer, gopls, jdtls…) when they are installed and works without them.
- **Run, test, debug**: one key runs the current file; test results as a tree, coverage, a profiler and a real debugger.
- **Git**: commit window, branches, conflict resolution, interactive rebase, blame, pull requests, and a local history of every file.
- **Also inside**: a terminal, Claude Code and OpenCode, an HTTP client, SQLite, PostgreSQL and MySQL, Maven and Gradle, remote projects over SSH, Docker and dev containers.
- **Yours**: mouse support, themes, your own keymap, Vim mode, plugins in Python. The interface is in English and Russian.

| Debugger | Interactive rebase |
|---|---|
| ![Debugger with variables](docs/debugger.svg) | ![Interactive rebase window](docs/rebase.svg) |

## Install

**Windows**: run [TerminalIDEA-Setup-x64.exe](https://github.com/BooperFlow/terminal-idea/releases/latest/download/TerminalIDEA-Setup-x64.exe).
It asks which languages you want to use and downloads them. Then start `tidea` in Windows Terminal.

**Debian, Ubuntu** (updates come with `apt upgrade`):

```sh
wget https://github.com/BooperFlow/terminal-idea/releases/latest/download/terminal-idea_all.deb
sudo apt install ./terminal-idea_all.deb
```

Java, Python, C, C++ and assembly work right away; the others are [one command away](#languages).

**Other Linux** (an AppImage with everything inside; for ARM take `aarch64`):

```sh
wget https://github.com/BooperFlow/terminal-idea/releases/latest/download/Terminal_IDEA-x86_64.AppImage
chmod +x Terminal_IDEA-x86_64.AppImage && ./Terminal_IDEA-x86_64.AppImage --install
```

**macOS**:

```sh
brew tap booperflow/terminal-idea https://github.com/BooperFlow/terminal-idea
brew install terminal-idea
```

## Languages

Terminal IDEA uses the compilers and runtimes installed on your computer. To add the missing ones, list them in one command:

```sh
tidea --install-languages rust,go,javascript,kotlin
```

| Language | Name in the command | On Debian and Ubuntu |
|---|---|---|
| Java | `java` | comes with the IDE |
| Python | `python` | comes with the IDE |
| C, C++ | `cpp` | comes with the IDE |
| Assembly (NASM, GNU as) | `asm` | comes with the IDE |
| Rust | `rust` | run the command |
| Go | `go` | run the command |
| JavaScript, TypeScript | `javascript` | run the command |
| Kotlin | `kotlin` | run the command |

On Windows the setup program offers all of them. What is already installed is skipped.
The command uses `apt` on Debian and Ubuntu, `winget` on Windows and Homebrew on macOS; on other systems it shows where to download each language.

## Start

```sh
tidea                  # welcome screen: new project, open, recent
tidea ~/projects/app   # open a folder
tidea src/Main.java    # open a file
```

| Key | Action | Key | Action |
|---|---|---|---|
| F5 | Run | Alt+Enter | Fix or improve the code here |
| Shift+F9 | Debug | Ctrl+N | Go to a class or file |
| Ctrl+Space | Completion | Ctrl+B | Go to the declaration |
| Ctrl+K | Commit | Shift+F6 | Rename |
| F10 | Menu | F1 | All shortcuts |

Every feature is described in the [full guide](docs/guide.md); what changed is in the [changelog](CHANGELOG.md).

## Development

Python 3.8+ without third-party packages. Run from the sources with `python3 -m tidea`, test with `python3 tests/run_tests.py`,
redraw the pictures on this page with `python3 packaging/screenshots.py`.
