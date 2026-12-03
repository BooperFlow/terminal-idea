# Changelog

## Unreleased
- When git does not know your name and e-mail, the commit dialog opens **Git identity** (also Git > Name and E-mail
  for Commits…) and suggests your private GitHub no-reply address.

## 2.3.0
- **macOS build** (Apple silicon): `TerminalIDEA-macos-arm64.zip` in the release — unzip and run `tidea/tidea`.
- **Built-in terminal is now xterm-compatible** (`TERM=xterm-256color`, truecolor): Starship and other prompts,
  vim, less, htop and mc work — alternate screen, scroll regions, background colors, line drawing, wide characters.
  Esc and function keys go to full-screen programs; the mouse wheel scrolls inside them.
- Select text with the mouse in every bottom tool window (Run, Terminal, Claude, Debug, Build, Tests…): it is copied
  to the clipboard; Ctrl+C copies the selection too.
- The Run console input and the Claude input have a movable caret: ←/→, Home/End, Ctrl+←/→, Delete, Ctrl+K/U.
- Settings sync: changing the repository URL re-clones it.

## 2.2.0
- **Debugging** JavaScript and TypeScript (Node.js inspector), Kotlin (JDI), Go with Delve, and C/C++/Rust through
  lldb-dap where gdb is missing (macOS) — via a Debug Adapter Protocol client.
- **Language servers while typing**: completion adds imports, renaming a file updates references, semantic highlighting.
- **Structure** tool window (Alt+7) that follows the caret.
- **HTTP client** for `.http` files (▶ in the gutter, `{{variables}}` from http-client.env.json, response window).
- **Database** window: SQLite and PostgreSQL (psql), tables, `.sql` statements run with F5, result tables.
- **Maven / Gradle tasks** and **Add Library from Maven Central** (pom.xml, build.gradle or a verified jar in lib/).
- **Remote projects over SSH** (sshfs): programs and the terminal run on the server.
- **GitHub pull requests** (gh): list, description and comments, diff with line comments, checkout, approve.
- **Log of all branches** as a graph with cherry-pick, revert, checkout, new branch.
- **Claude**: fix all problems, generate tests; optional suggestions while typing (Settings, off by default).
- **Settings** export / import and sync through a git repository; **plugins** in Python (~/.config/terminal-idea/plugins).
- **Images** in kitty, Ghostty, WezTerm and iTerm2; **distraction-free** (Alt+Shift+Z) and **presentation** (Alt+Shift+P) modes.

## 2.1.0
- **New languages**: Go (build, run, gdb debugging, go test, gofmt), JavaScript and TypeScript (Node.js, node --test),
  Kotlin (kotlinc); language servers gopls, typescript-language-server, kotlin-language-server when installed.
- **Refactorings** for every language: Extract Variable/Method, Inline Variable, Change Signature, plus the language
  server's quick fixes and refactorings in Alt+Enter.
- **Inlay hints**, indent guides, rainbow brackets, sticky lines, soft wrap, column selection, Markdown preview,
  right-click menus, hover documentation.
- **Search Everywhere**, Find Action, Recent Locations, bookmarks, Find/Replace in Path with preview.
- **Coverage** for Java, Python, C/C++ and Rust; rerun failed tests; test history.
- **Debugger**: breakpoint pass count, logging breakpoints, disable/mute.
- **Run configurations** with environment variables and working directory.
- **Git**: three-way conflict resolver, commit selected hunks, stash, branch compare/merge/rebase.
- **Claude**: Alt+I edits code in place (reviewed diff), commit messages from the diff, explain failing tests.
- Autosave and crash recovery; **Russian interface** (Settings → Interface language; follows the system locale).
- **macOS** (Homebrew tap), **Linux ARM64** AppImage, Scoop bucket and winget manifests.

## 2.0.0
- **Windows port**: own terminal layer (no curses), installer and portable zip, Java/C/C++/Python debugging,
  built-in terminal (ConPTY), clipboard, file dialogs, self-update.
- **Rust**: highlighting, cargo/rustc builds, live diagnostics (cargo check on unsaved text), run, gdb debugging,
  `cargo test`, rustfmt, templates and new-project wizard.
- **Language servers** (clangd, pylsp/pyright, rust-analyzer, jdtls): completion, go to declaration, usages,
  project-wide rename, Ctrl+Q documentation, Ctrl+P parameter info, diagnostics.
- **Git**: gutter change marks, Git window, commit/push/pull, branches, file and project history, blame, rollback.
- **Local history** with a diff viewer; **review Claude's edits** (Keep / Revert) after each answer.
- **Karel in the IDE**: every command is recorded and replayed step by step on a board view.
- **Tests and build tools**: JUnit 5, pytest, CTest, cargo test with a pass/fail tree; Maven, Gradle, CMake, Make.
- **Editor**: multiple carets (Alt+J, Alt+Shift+click), code folding, split editor, tab drag & reorder,
  themes (Darcula, IntelliJ Light, High Contrast), custom keymap.
- The mouse wheel scrolls the Claude window; Cyrillic names and strings show correctly in the gdb debugger.

## 1.5.0
- New frame renderer: no more black blocks or jerks while scrolling (ncurses' hardware scrolling is gone; frames are
  diffed and sent in one write), exact 24-bit Darcula colors on truecolor terminals, wavy red underline for errors.
- Unused code is drawn semi-transparent: unused functions/methods, private fields, locals and imports
  (Java), pyflakes and gcc "unused" warnings (Python, C/C++).
- The symbol at the caret highlights all its occurrences in the file (with marks on the scrollbar); the status
  bar shows how often it is used in the file and in the project.

## 1.4.0
- **Debugger** for Java (JDI), C/C++ (gdb) and Python: breakpoints with conditions (Ctrl+F8 / gutter click),
  step over/into/out (F8/F7/Shift+F8), resume (F9), run to cursor, evaluate expressions and watches (Alt+F8),
  call stack and variables tree, inline values in the editor, stop on uncaught exceptions / signals. Shift+F9 starts.
- **C, C++ and Python**: highlighting, on-the-fly errors (gcc/g++, Python syntax + pyflakes), completion
  (jedi for Python), templates, run with F5, file structure, find usages, rename.
- Project language is detected automatically (asks for mixed folders); choose it in Open Project or File > Settings.
- Smoother scrolling: no black flashes (themed background, synchronized frame output), coalesced input.

## 1.3.2
- Same as 1.3.1 (menu-launch fix); republished because the APT repository deployment of 1.3.1 failed.

## 1.3.1
- Fix: starting Terminal IDEA from the application menu opened an empty terminal on Debian/Ubuntu
  (x-terminal-emulator expects `-T title -e command`).

## 1.3.0
- **Claude in the IDE** (Alt+A) through your own Claude Code login — no API key. Code mode (default): Claude writes
  and edits project files live in the editor (changed lines marked, Ctrl+Z undoes), compiles and runs Java;
  Ask mode is read-only; Full mode allows any command after confirmation. Editor context (file, caret, selection,
  compiler errors, build/run commands for the project JDK) is attached automatically.
- Alt+Enter on an error: "Ask Claude: explain this error". Continue existing Claude Code conversations (⟲ Sessions).
- Alt+Shift+A: full-screen Claude Code in the project, the IDE reloads changed files afterwards.

## 1.2.1
- Debian package now recommends `openjdk-25-jdk-headless` and `openjdk-25-jre` directly, so apt installs
  Java 25 even when an older default JDK is already present. The IDE suggests the apt command when a
  project needs a newer Java.

## 1.2.0
- Debian package + APT repository: everything (Python, Java, ncurses) comes from system packages.
- System JDKs (`/usr/lib/jvm`, installed by apt) are preferred; IntelliJ's `~/.jdks` next; bundled last.
- Cyrillic: identifiers, packages, class and file names, project paths, console I/O, `LANG=C` terminals,
  Alt-shortcuts with the Russian keyboard layout.
- Errors in `obj.method(...)` calls highlight the method name.

## 1.1.0
- Java 25 compact source files, `import static` (e.g. `karel.Karel.*`), Project SDK selection, preview features on by default.
- Open Project via the system file dialog or a built-in file browser. Self-update from GitHub Releases.
