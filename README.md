# Terminal IDEA

**English** · [Русский](README.ru.md)

An IDE that runs in your terminal and works like IntelliJ IDEA: the same layout, the same shortcuts.
For **Java, Kotlin, C, C++, Python, Rust, Go, JavaScript, TypeScript and assembly** on Linux, macOS and Windows.

![Writing and running a Java program in Terminal IDEA](docs/demo.svg)

- **Code**: completion, errors as you type, quick fixes (Alt+Enter), refactorings, go to declaration, search everywhere.
  Uses language servers (clangd, pyright, rust-analyzer, gopls, jdtls…) when they are installed and works without them.
- **Run, test, debug**: one key runs the current file; test results as a tree, coverage, a profiler and a real debugger.
- **Git**: commit window, branches, conflict resolution, interactive rebase, blame, pull requests, and a local history of every file.
- **Also inside**: a terminal, Claude, an HTTP client, SQLite and PostgreSQL, Maven and Gradle, remote projects over SSH.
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

Java, Python, C, C++ and assembly work right away. More languages: `tidea --install-languages rust,go,javascript,kotlin`.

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

Compilers and runtimes (a JDK, gcc, Python, Node.js, Go, Rust…) are the ones installed on your computer.
Every feature is described in the [full guide (in Russian)](README.ru.md); what changed is in the [changelog](CHANGELOG.md).
to install other languages, type tidea --install-languages rust,go,javascript,kotlin in your terminal.

## Development

Python 3.8+ without third-party packages. Run from the sources with `python3 -m tidea`, test with `python3 tests/run_tests.py`,
redraw the pictures on this page with `python3 packaging/screenshots.py`.
