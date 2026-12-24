# Changelog

## 2.18.2
- Fixed: a line without spaces (a minified file, a long key) stopped the IDE for seconds or minutes at every key while its spelling was checked. Now it takes milliseconds.
- Fixed: a settings file with something else than expected in it (`settings.json`, `keymap.json`, `.tidea/project.json`, `.tidea/workspace.json`…) ended the IDE at the start or left the screen empty. What cannot be used is left out, and a file with a mistake is kept as `….broken` when the IDE writes it anew.
- **Security**: a project counts as trusted only when `trusted.json` says a real `true`: `"false"` in quotes was taken for a yes.
- Fixed: with a file whose name is not UTF-8 open, Ctrl+S did not save the files after it, the IDE ended without saving the open tabs and with its servers left running, and a Python file with such a name could not be debugged.
- Fixed: a big paste into the terminal, a running program or a debugged one that was not reading its input stopped the IDE until it did. Ctrl+C in the terminal now gets past such a paste too, and the rest of it does not go to the shell.
- Fixed: some sequences (a digit like `²` in a code, a cursor saved before the window became smaller) ended the output of a terminal for good; long strings for the terminal (OSC 52, pictures) that came in pieces were shown as text; after `reset` the terminal no longer answered the questions of programs.
- Fixed: setting a breakpoint, Pause or Stop while a Python program was inside one long call (a sort, a regular expression) stopped the IDE for up to 20 seconds.
- Fixed: attached to a running Java program that came to a breakpoint at once, the IDE showed a stop without a stack while the program went on.
- Fixed: a debugged C, C++, Rust or Go program that had not stopped yet was shown as "starting" while it ran.
- Fixed: a search like `(a+)+$` stopped the IDE for ever. Such a search, replacement or Vim command is given up after a moment and says so; a replacement with a group that is not there says so too and changes nothing.
- Fixed: opening a pipe or a device, or searching a project with one in it, stopped the IDE.
- **Security**: the control characters U+0080–U+009F of a file were sent to the terminal as they were, and some terminals obey them. Now they are drawn as spaces.
- Letters written in two parts (й and é from macOS file names, Thai, Hindi, Korean) are drawn whole, and what follows them stands in its place.
- Fixed: a byte order mark before text that is not UTF-8 was lost when the file was saved.
- Fixed: errors with odd numbers in `.editorconfig`, Go to Line, logs, key codes and Vim commands (also the key `²` of French keyboards in Vim mode), and with notebooks that are not quite notebooks.

## 2.18.1
- **Faster drawing**: a frame takes about half the time (code with Cyrillic and other non-English text included), and moving the mouse over the text no longer redraws the whole screen; a selection follows the mouse.
- Fixed: what happened in the background (a window of its own, the output of a terminal or a program, a language server) was shown up to a quarter of a second late, so a tool window in a window of its own lagged at every key. Now it is shown at once.
- Fixed: in a window of its own, pasting text did nothing, and text could not be selected or copied. Now pasting works, a drag selects (and copies when you let go), Ctrl+C copies the selection, and the wheel scrolls Claude instead of bringing back the last question.
- Fixed: in Claude Code in full screen (Alt+Shift+A), every click, drag and turn of the wheel was an internal error. Now the wheel scrolls, a drag selects and copies, and Ctrl+C with a selection copies it instead of interrupting Claude.

## 2.18.0
- **Tool windows in windows of their own** (View → Open in a New Window…): the Terminal, Claude, the output of a program, Problems, Tests… in a new terminal window, on another screen if you like. They take keys and clicks and are drawn live; Ctrl+Q there closes that window only. A new window of tmux inside tmux; without a graphical session the IDE shows the command to run in another terminal.
- Fixed: in Settings and other dialogs, Enter on a choice (theme, language, assistant…) closed the dialog at once. Now Enter keeps the choice and goes to the next field; Ctrl+S or the new **OK** button saves from anywhere.
- **The mouse in dialogs and windows**: a click chooses a choice or a field, OK and Cancel are buttons; in the commit window a click on the box takes a file in or out and a click on the message goes there; lists with boxes, the changes of a file (hunks), patches and tables of notebooks answer clicks and the wheel. What the mouse is over is lit there too.
- **Claude Code in full screen** (Alt+Shift+A) now runs in a terminal of the IDE: Alt+Shift+A goes back to the IDE while it goes on, and Alt+Shift+A again comes back to it; when it ends, the IDE is shown again.
- Fixed: when Claude answered in the chat, the files it writes for itself (its memory in `~/.claude`) were opened in the editor and offered for review. Now they are not; a file outside the project is not opened by itself either (it stays in the review).

## 2.17.4
- Fixed: in a remote project copied over ssh, a file saved while a sync was talking to the server could be overwritten by the server's version, or deleted when the server had deleted it. Now your file is kept and the server's version goes next to it (`….from-server`).
- Fixed: a Jupyter kernel that ended at once and was being started again could be left running after it was stopped.
- Fixed: reverting an assistant's change (Revert, Revert All) undid what you had changed after it without a word and closed a tab with unsaved text. Now it asks when a file was changed since, keeps what was there in Local History, and leaves a tab with unsaved text open.
- **Security**: the messages of the IDE to its session (Guests May Type, Share Session, Detach) carry a key of the session, so a program whose output reaches the terminal (git clone, Claude Code full screen) cannot forge them.
- Fixed: an escape code with a huge number (`printf '\e[2000000000@'`, or `cat` of such a file) in the terminal ate the memory, and one with thousands of digits stopped the terminal.
- Fixed: a Jupyter kernel that did not answer was left running when the IDE ended, and connection files of restarted kernels stayed in the temporary folder.
- gdb: a line break in a file name or a condition cannot end a command and start another.

## 2.17.3
- **Security**: a `"release"` setting in a project's `.tidea/project.json` could carry javac flags, so checking the project ran an annotation processor of one of its jars, without any question. The value is a number now, and the Java helper takes only the flags the IDE itself makes.
- **Security**: a project could put links where the IDE writes its temporary and own files (`.tidea/…`) and so overwrite files outside it. Temporary files now have names nobody can guess and are made new; the IDE's own files replace a link instead of writing through it; a `.tidea` that is a link is not used.
- **Security**: reading the classpath with Maven or Gradle (after adding a library, after a build) waits for trust, and a project with Maven or Gradle files is asked about even without a language server.
- **Security** (Windows): programs are no longer looked for in the current folder first, so a `python3.bat` or `git.cmd` of a project is not run instead of the real one.
- A project is trusted only when you said so: one opened before without a question is asked when files that run programs appear in it (you may be asked once for projects you know).
- Saving a linked file keeps the link and saves its target; Change Signature treats a file and a link to it as one, and keeps the unsaved text of an open file. Saved files are on the disk (fsync) before they replace the old ones.
- **Security**: in a project that is not trusted, Claude Code could run the hooks of the project's `.claude/settings.json` and the MCP servers of its `.mcp.json` (`claude -p` asks nothing), also by itself with completion while typing. Now Claude reads only your own settings there; OpenCode and the assistants of `assistants.json` start only in trusted projects; a project with settings of AI assistants is asked about.

## 2.17.2
- **Security**: opening a Git repository of someone else could run a program named in its `.git/config` (`core.fsmonitor` runs at every `git status`, and the IDE asks git for the changes at once). Now a Git repository opened for the first time is asked about like other projects that can run code, Git does not run in it until you trust it, and `core.fsmonitor` never runs by itself.

## 2.17.1
- Fixed: in a shared session, "Guests May Type" (and Detach, Share) could be missed when its message to the session came in two pieces, and the piece showed in the terminals.
- Fixed: in a Java project with classes like `C1`, a number followed by Enter (`int q = 1` ⏎) was replaced by a class name and an import was added. Numbers get no suggestions now.
- One Java process instead of two for a Java project (about 130 MB less on a big project); a question asked while typing does not wait for the check of the project.
- For developers: tests on a project of 2000 classes; refactorings and generated code are tested by compiling and running the result; worktrees and bisect, Java threads and memory, live profiling, interactive rebase, the session and trusted projects are objects of their own (`hooks.Part`) instead of mixins of App.

## 2.17.0
- **Signed updates**: the AppImage and Windows install an update only when its checksums and version carry the signature of the Terminal IDEA key (the key of the APT repository); a release made by someone else, or an old one under a new name, is not installed.
- A project without Java or Kotlin starts no Java (about 180 MB less memory); the first Java or Kotlin file starts it.
- The texts of the AI functions name the assistant you use (Gemini, Aider…) correctly, with the right article, and in Russian too.
- Fixed: the Russian interface showed English texts for the assistants of `assistants.json`.
- For developers: the editor tests run in groups at once (about half the time); `packaging/release.py` tags a release only after CI has passed on main, and CI publishes nothing else; functions of the IDE may not grow past 120 lines.

## 2.16.1
- Fixed, on Python 3.8 to 3.10: new code in a running Python program (Ctrl+F9) missed the methods of classes; debugging a notebook cell failed; a child Python program under the debugger had a wrong name.
- Fixed: Java did not compile with JDK 17.
- Tests run on Python 3.8 and JDK 17 too, the oldest the IDE supports.
- **AI Effort** (File menu): how hard the assistant thinks, chosen separately for the chat, code completion, edits, commit messages and reviews (`--effort` of Claude Code, `--variant` of OpenCode, any arguments for the assistants of `assistants.json`).
- The spelling of a commit message is checked in the background: the window no longer stops for up to five seconds.
- Fixed: closing the commit window while the spelling or the AI review was checked still made the commit.
- A part of the IDE that fails while the menus are built or while the IDE stops no longer keeps the others from working; such errors are written once to `error.log`.
- The README lists every feature.

## 2.15.1
- Fixed: a program that answers for an AI assistant and edits a file at once could do it before the IDE noted the files, so the edit was not offered for review.
- **AI review before a commit** (a setting, off by default): the assistant reads the diff, possible bugs are marked on their lines and in Problems; committing again commits anyway.
- **Notebooks**: View → Notebook Variables lists the variables of the kernel; a table (DataFrame of pandas or polars, NumPy array, list of dicts) opens in a viewer that sorts, filters and scrolls page by page.
- **Profiling a running program** (Run → Profile a Running Program…): Java through a Flight Recording started by jcmd, Python 3.14 through `sys.remote_exec`; CPU and memory, for as many seconds as you choose.
- **Containers**: images, volumes and networks; `up`, `up --build` and `down` of the project's compose file; live CPU and memory of containers and pods.
- **Several programs under the debugger at once** (a server and its client, services), and the Python programs a debugged program starts.
- **Logpoints** print without stopping the program (Java, Python, Node.js, C, C++, Rust, Go); **Smart Step Into** (Shift+F7) chooses the call of the line.
- **JSON logs**: shown as a table, filtered by a field (`user_id=42`), errors and warnings over time; also for containers and pods.
- Fixed: two scans of the same log at once counted its lines twice.
- **Windows**: sessions that survive a closed console or a dropped SSH connection; spelling with the spell checker of Windows.
- **Two people in one session**: `tidea --join` watches a session; the owner lets guests type and shares it with another user (File menu).
- **Remote projects without sshfs**: the project is copied over ssh and kept in step both ways (Windows and macOS too); editing and searching do not wait for the server.

## 2.14.1
- Fixed: a kernel of Jupyter that ended at once (a port taken meanwhile) left the cell waiting; now it is started again, and one that cannot start says why in the cell.
- Fixed: an IDE whose terminal was closed while it ignored hang-ups went on reading nothing and used a whole processor.
- A session that is told to end (SIGTERM) ends its IDE, which saves its files, and waits for it: no process is left behind, also in containers without init.

## 2.14.0
- **Big files and logs**: files of any size open for reading; follow the end of a log (tail -f), also on a server; show only some lines (text, warnings, errors); colours for `.log` files.
- **Containers window** (View → Containers): containers of Docker and Podman, Docker Compose projects and Kubernetes pods; logs, a terminal inside, start, stop, remove, port forwarding, the debugger for Java and Node.js in them.
- **Several terminals**: tabs in the Terminal window; `+` opens another shell.
- **Mouse hover**: menus, their items, buttons, tabs, rows of the tree and of the tool windows are highlighted under the mouse; in a menu the mouse chooses the item.
- **More AI assistants**: any program that answers a prompt (Gemini CLI, Codex, Aider, Ollama…) is added in File → AI Assistants…; the assistants are one list in the code, so new ones need no changes elsewhere.
- **Spelling** (Russian, English) in comments, strings, Markdown and commit messages; Alt+Enter corrects it.
- **Sessions over SSH**: a dropped connection does not end the IDE and its programs; `tidea` shows it again.
- **Java threads and memory** (Run menu): a thread dump that finds deadlocks, the memory by class; also on servers and in containers.
- **Several folders**: builds and tests run in the folder of the file; Git works in its repository.
- **Notebooks**: R, Julia, Kotlin and other languages in their Jupyter kernels (Run → Notebook Kernel…); the debugger in Python cells (Shift+F9); Export to HTML; Stop keeps the variables on Windows too.
- **New code in a running Python program**: Ctrl+F9 while debugging.
- Fixed: a breakpoint set while a Python program ran under the debugger without breakpoints did not stop it.
- **Attach to Python 3.14** and newer on Linux, macOS and Windows, without gdb.
- **Debugger**: Restart Frame (Java, Python, Node.js, and C, C++, Rust, Go in a recording); memory watchpoints for C, C++, Rust and Go; going back (Step Back, Continue Backwards) with gdb's recording or rr.

## 2.13.0
- **Java in containers and on servers**: programs are compiled for the Java version there.
- **Jupyter notebooks**: cells are edited like Python and run with F5; results, tables and pictures are beside them.
- **Several folders in one window**: File > Add Folder to the Window…
- **Attach to Process…** in the Run menu: Java, Python, Node.js, C, C++, Rust and Go, also on servers.
- **New code in a running Java program**: Ctrl+F9 while debugging.
- **Run Tests on Save**: the failed tests and those of the changed file.
- **SQL**: colours, and suggestions with the tables and columns of the database.
- **Git**: worktrees, and bisect finds the commit that has brought a mistake.
- Fixed: Pause and new breakpoints did not work while a C, C++, Rust or Go program was running; long menus were cut off on low screens.
- **macOS on Intel**: `TerminalIDEA-macos-x64.zip`.

## 2.12.0
- **Project tree**: copy, cut, paste and move files (packages, imports and includes are corrected), colours of Git, and it follows the editor.
- **Clone** a repository from the start screen.
- **.editorconfig**. Without it the indentation is the one the file already has: tabs in Go and Makefiles, two spaces where the rest has two.
- **Projects over SSH are debugged on the server.** Dev containers work with **Docker Compose**.
- **MySQL and MariaDB** in the Database window.
- **Trusted projects**: build tools and language servers do not start in a project of someone else before you agree.
- The **Project panel** has a button « that hides it; » Project in the toolbar brings it back (Alt+1 does both).
- Fixed: git asked for passwords in the middle of the screen; now the terminal opens for it. Warnings no longer spoil the screen.
- Fixed: results of PostgreSQL with line breaks; GitHub and SSH connections no longer stop the IDE while they wait.
- Fixed: a macro that plays itself, Backspace deleting several tabs, renaming a folder left its packages and imports as they were.

## 2.11.0
- **Debug one test**: Shift+F9 with the caret in a test, or D in the Tests window (JUnit, Maven, Gradle, pytest, cargo, go test, Node.js).
- **The debugger works in containers**; gdb is installed there on request. Maven and Gradle libraries are available in them.
- **Projects over SSH** are built and tested on the server, and Stop ends the program there.
- **Language servers** start again after a crash and can create, rename and delete files (for example "Extract module to file" in Rust).
- The Russian menu is translated completely.
- Fixed: language servers kept the old text of closed files; Enter in the Tests window did not find tests of Go and JavaScript.

## 2.10.1
- **Containers**: File > Run in Container… builds, runs and tests in a dev container, a Dockerfile or any image (Docker or Podman, Linux and macOS).
- **Language servers**: file structure and Search Everywhere use them; Code > Install Language Server…
- **Copying over SSH** reaches the clipboard of your computer (terminals with OSC 52, tmux 3.2+).
- The full guide in English: docs/guide.md.
- Fixed on macOS: closing the built-in terminal could end the IDE, and Ctrl+C did not work in it.
- Fixed: navigation, renaming and errors from language servers were shifted in lines with emoji.
- Fixed: a file deleted by OpenCode could be missing from the review of its changes.
- Fixed: Alt+Shift+Z is Redo again; the distraction-free mode is Alt+Shift+X.

## 2.9.0
- **OpenCode** works like Claude Code: chat with the Ask, Code and Full modes, live edits with review and revert, conversations, full screen,
  commit messages and Alt+I. File > Settings > AI assistant: Claude Code, OpenCode or both. Needs OpenCode 2.3 or newer.
- Fixed: after pressing New while Claude was answering, the new chat could continue the old conversation.

## 2.8.1
- **Debian and Ubuntu**: the package brings gcc, g++, gdb, nasm and git, so C, C++ and assembly work right away; `apt upgrade` adds them too.
- **`tidea --install-languages rust,go,javascript,kotlin`** works on Linux and macOS as well, and reports tools the IDE cannot find.
- Fixed: TypeScript on Ubuntu 26.04 (its Node.js has no TypeScript support); Kotlin and, after a repeated installation, gcc, gdb and nasm
  were not found on Windows; installation hints for macOS.

## 2.8.0
- **Assembly**: NASM (`.asm`) and GNU as (`.s`, `.S`). Highlighting, errors as you type, completion of instructions and registers, F5 to
  assemble, link and run, line by line debugging with the registers in the Variables list, formatting (Ctrl+Alt+L) and extracting
  lines into a procedure (Ctrl+Alt+M). Windows setup can install it.

## 2.7.1
- **The built-in terminal is about 5 times faster** with a lot of output; a program that prints megabytes in one line no longer freezes
  the screen.
- **Searching for symbols** in big projects does not hold up typing: files are read in the background.
- Fixed: lines of program output could disappear (Windows line breaks); progress lines like `50%` were not shown in the Run window;
  a letter was lost when text was printed over a wide character in the terminal.

## 2.7.0
- **Big projects open at once**: 1500 Java files took 4 seconds and froze the screen for 1.5 seconds now and then; now 0.4 seconds
  and no pauses. Classes are read in the background and remembered for the next start.
- **The Russian interface is complete**: messages, dialogs, questions and hints.
- **Vim mode**: visual block (Ctrl+V) with I, A, c, d, y, p, r and $.
- Fixed: Tab right after a word in Python inserted spaces instead of the suggestion (since 2.6.1); Open in Terminal in the project view
  and terminal commands of plugins did nothing; an error when cutting or pasting without an open file; on Windows the debugger waited up to 20 seconds after the program was stopped.

## 2.6.1
- **Typing is fast in big files**: in a Python file of 1700 lines a letter took up to 0.7 s to appear, now about 0.01 s. Git marks,
  unused names, parameter hints and suggestions are computed in the background.
- Fixed: a project with the same main class twice in a file did not open; a file could show the classes of one closed before it.
- New README with pictures, in English and Russian.

## 2.6.0
- **Windows setup asks which languages you want to use** and downloads them: Java, Python, C/C++, JavaScript/TypeScript,
  Kotlin, Go, Rust. Later: run Setup again, or `tidea --install-languages python,go`.
- **Your files are safe from overwriting**: when another program changed a file you are editing, autosave leaves it alone
  and Ctrl+S asks (show the difference, keep your edits, load from disk).
- **Encodings and line endings are kept**: windows-1251 and other sources, BOM, CRLF and mixed line endings are saved as they
  were — also by Replace in Files, renaming and other project-wide edits, which used to damage such files. Java builds them.
  File > File Encoding… reads a file in another encoding or converts it.
- **Vim mode** (View > Vim Mode): motions, operators, text objects, visual mode, registers, macros, `.`, `:s` and more; works in
  the Russian keyboard layout.
- **Interactive rebase** (Git > Interactive Rebase…): reorder, reword, squash, fix up and drop commits.
- **Highlighting of JSON, YAML, TOML, INI, CSS, SCSS, HTML and XML**; Ctrl+/ uses the right comments there.
- Fixed: a tab closed or the IDE exited although saving failed; recovered text of deleted files was lost; breakpoints did not
  follow undo; crashes with several carets after undo and when moving a selection below the last line; partial commits of
  windows-1251 files.

## 2.5.0
- **Lombok** works: its processor runs during analysis, build and tests; completion and go to declaration know the
  generated getters, setters, builders and loggers.

## 2.4.1
- **Settings** and other tall dialogs scroll when they do not fit in the terminal (mouse wheel, PgUp/PgDn, Tab).

## 2.4.0
- **Push without a remote** asks where to send the project: a repository URL, or a new GitHub repository created
  with `gh` (private or public); Git > Remotes… changes the address.
- **Commit window** like IntelliJ: files with checkboxes, the diff of the selected file, the message, commit / commit and push /
  amend, ✦ Claude message and ✦ Claude review before committing, hunks and rollback (Ctrl+K).
- **Input/output tests** for contest-style programs (Run > Input/Output Tests, Ctrl+Alt+F10): ✓/✗ per test, expected vs actual diff.
- **Hierarchies**: types (Ctrl+H / Alt+Shift+T), callers (Ctrl+Alt+H / Alt+Shift+C); Java: go to implementation (Ctrl+Alt+B),
  super method (Ctrl+U), ↑/↓ marks next to overriding and overridden methods.
- **Scrollbar map**: git changes, search hits, bookmarks, problems; click to jump.
- **Debugger**: exception breakpoints by class (Java, Python), field watchpoints (Java), Set Value (F2; Java, Python, gdb).
- **Profiler** (Run > Profile): Python (cProfile), Java (Flight Recorder), native code (perf).
- **Compound run configurations**, several programs running at once with tabs in the Run window.
- **Compare** with another file or the clipboard; **macros** (Alt+Shift+O record, Alt+Shift+I play); **user live templates**
  and file templates; **Problems** filters (errors, warnings, TODO) with Alt+Enter and ✦ Claude from the list.
- **Claude**: attach the selection or `@file` to a chat message; "✦ Why?" in problem tooltips.
- **Pinned tabs** and a tab limit; **themes** imported from IntelliJ (.icls) or VS Code (.json); **Recent Changes**;
  tips in the status bar, an interactive tour and a terminal check (Help).
## 2.3.1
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
