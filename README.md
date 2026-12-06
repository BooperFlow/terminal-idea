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

The [full list of features](#all-features) is below.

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

## All features

Each item is in the menus (F10) and described in the [guide](docs/guide.md).

<details open>
<summary><b>Projects and files</b></summary>

- New project from templates (Java, Kotlin, C, C++, Python, Rust, Go, JavaScript, TypeScript, assembly, Karel), new class, file and package
- Open a folder (typed path with Tab completion, the system dialog or a built-in browser), recent projects, clone from Git (`owner/name` means GitHub)
- Several folders in one window; builds, tests and Git work in the folder of the open file
- Project tree: Git colours, follows the editor, copy, cut, paste and move files with packages, imports and includes corrected
- Trusted projects: build tools and language servers do not start in a project of someone else before you agree
- Project SDK: the JDKs found on the computer; Maven, Gradle, CMake and Makefile detected; `*.jar` in `lib/` on the classpath; Lombok
- Autosave, unsaved text survives a crash, local history of every saved version, recent changes
- Encoding, BOM and line endings are kept; File Encoding… changes them; `.editorconfig`
- Files changed by another program: autosave leaves them alone, Ctrl+S asks what to keep
- Big files of any size open read-only; follow the end of a log (tail -f), also on a server; filter lines; colours of log levels
- JSON logs as a table, filtered by a field (`user_id=42`, `level!=info`), errors and warnings over time
- Pinned tabs, tab limit, split editor, Markdown preview, pictures in kitty, Ghostty, WezTerm and iTerm2
</details>

<details open>
<summary><b>Writing code</b></summary>

- Completion as you type and with Ctrl+Space; live templates (`psvm`, `sout`, `fori`…) and postfix templates (`.var`, `.for`, `.sout`…), your own templates
- Errors and warnings as you type; quick fixes and improvements with Alt+Enter; unused code faded; the name under the caret highlighted
- Parameter info, inlay hints, quick documentation, semantic highlighting, rainbow brackets, indent guides, sticky lines
- Refactorings: rename, extract variable, extract method, inline, change signature, surround with; Refactor This…
- Generate constructors, getters and setters, `toString`, `equals` and `hashCode`
- Reformat code, optimize imports, comment lines, duplicate, delete and move lines
- Navigation: class or file, symbol, Search Everywhere, Find Action, declaration, implementations, super method, usages,
  type and call hierarchy, file structure, recent files and locations, back and forward, bookmarks, next and previous error
- Find and replace in the file and in the whole project, with regular expressions
- Language servers (clangd, pyright, pylsp, rust-analyzer, gopls, jdtls, typescript-language-server, kotlin-language-server, asm-lsp),
  installed from the menu; the IDE works without them
- Spelling in Russian and English in comments, strings, Markdown and commit messages; Alt+Enter corrects it or adds the word to your dictionary
</details>

<details open>
<summary><b>Editor</b></summary>

- Several carets (next occurrence, all occurrences, Alt+Shift+click), column selection, extend selection
- Folding, soft wrap, split editor, distraction-free and presentation modes
- Compare with a file or the clipboard, macros (record and play)
- Vim mode: motions, operators, text objects, registers, marks, macros and `:` commands
- Mouse: clicks, selection, wheel, menus, and highlight of what the mouse is over
- Your own keymap, themes (Darcula, IntelliJ Light, High Contrast) and themes imported from IntelliJ and VS Code
</details>

<details open>
<summary><b>Run and test</b></summary>

- F5 runs the current file, F6 chooses a configuration; run configurations with arguments, environment and working folder
- Input to a running program in the Run window; Ctrl+D ends it
- Build and rebuild; Maven and Gradle tasks; add a library from Maven Central
- Tests (JUnit 5, pytest, CTest, `cargo test`, `go test`, `node --test`) as a tree; run one test, rerun the failed ones, test history
- Run tests on save: the failed ones and those of the saved file
- Input/output tests: compare the output of a program with `NN.in` / `NN.out` files
- Coverage (Java, Python, C, C++, Rust) shown in the editor
- Profiler (Python, Java, C, C++, Rust), and profiling of a program that runs already (Java through a Flight Recording, Python 3.14+): CPU and memory
- HTTP client for `.http` files with variables from `http-client.env.json`
- Databases: SQLite, PostgreSQL, MySQL and MariaDB; run the SQL statement at the caret, tables and columns suggested as you type
- Jupyter notebooks as `# %%` cells: run, debug a cell, variables and a table viewer for DataFrames, R, Julia, Kotlin and other kernels, export to HTML
- Terminal with tabs, also inside containers and on servers
- Karel (Stanford): runs the program step by step in the IDE
</details>

<details open>
<summary><b>Debugger</b></summary>

- Java, Kotlin, Python, C, C++, Rust, Go, JavaScript, TypeScript and assembly (JDI, own Python debugger, gdb, lldb-dap, Delve, Node.js inspector)
- Breakpoints with conditions, logpoints that print without stopping, exception breakpoints, field watchpoints (Java), memory watchpoints (C, C++, Rust, Go)
- Step over, into, out, Smart Step Into, run to cursor, evaluate expressions, watches, change values, mute breakpoints
- Debug one test; several programs under the debugger at once (a server and its client), and the Python programs a debugged program starts
- Attach to a running process (Java, Python, Node.js, C, C++, Rust, Go), also on servers
- New code in a running program: changed Java methods and Python functions without a restart
- Restart Frame (Java, Python, Node.js; C, C++, Rust, Go in a recording)
- Going back: Step Back and Continue Backwards with gdb's recording or rr
- Java threads and memory: a thread dump that finds deadlocks, memory by class
- Registers for assembly
</details>

<details open>
<summary><b>Git</b></summary>

- Commit window: choose files or single changes, commit and push, amend; changed lines marked next to the line numbers
- Push, pull, branches, remotes, stash, rollback, diff and history of a file, history of the project, blame
- Log of all branches with cherry-pick and revert; interactive rebase
- Merge conflicts in three columns
- Worktrees, and bisect that finds the commit that brought a mistake
- Pull requests of GitHub (with `gh`): read, comment, check out, approve
- Name and e-mail for commits, init a repository; passwords asked for in the terminal
</details>

<details open>
<summary><b>AI assistants</b></summary>

- Claude Code and OpenCode, and any program that answers a prompt (Gemini CLI, Codex, Aider, Ollama…) added in `assistants.json`
- Chat with modes Ask, Code and Full; the context of the editor is sent with the question; continue earlier conversations; full screen
- Review of the assistant's edits: keep or revert each file
- Edit the selection, fix all problems, generate tests, explain code, find bugs, explain a failed test
- Commit messages written from the diff; AI review before a commit that marks possible bugs on their lines
- Code completion by the assistant as you type (a setting)
- **AI Effort** (File menu): how hard the assistant thinks, separately for the chat, completion, edits, commit messages and reviews
</details>

<details open>
<summary><b>Containers and servers</b></summary>

- Run, build, debug and test in Docker or Podman: dev containers, Docker Compose services, a Dockerfile or an image
- Containers window: containers, Compose projects, Kubernetes pods, images, volumes and networks; logs, terminal, start, stop,
  remove, port forwarding, the debugger in them, live CPU and memory; `up`, `up --build` and `down` of the project's compose file
- Remote projects over SSH: copied and kept in step both ways (only `ssh` is needed), or mounted with sshfs; programs, tests and the debugger run on the server
- Sessions that survive a dropped SSH connection (`tidea` shows the session again), also on Windows
- Two people in one session: `tidea --join` watches; the owner lets guests type or shares the session with another user
- Clipboard over SSH through OSC 52
</details>

<details open>
<summary><b>Settings and more</b></summary>

- Interface in English and Russian
- Export and import of settings, settings kept in a Git repository
- Plugins in Python: commands, event handlers, tool windows and assistants
- Updates of the IDE from the releases (ask, install automatically or never)
- Tips, an interactive tour, a check of the terminal, the reference of all shortcuts (F1)
- Errors of the IDE are written to `error.log` in the cache folder
</details>

## Development

Python 3.8+ without third-party packages. Run from the sources with `python3 -m tidea`, test with `python3 tests/run_tests.py`
(the editor tests alone: `python3 tests/editor_tests.py --jobs 3`; static checks: `python3 tests/lint.py`),
redraw the pictures on this page with `python3 packaging/screenshots.py`.
Release with `python3 packaging/release.py X.Y.Z`: it pushes the version to main, waits for CI there and only then tags it.
