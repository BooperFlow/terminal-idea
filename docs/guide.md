# Terminal IDEA: the guide

[Short description and installation](../README.md) · [Русский](../README.ru.md) · [Changelog](../CHANGELOG.md)

- [Installation details](#installation-details) · [Projects](#projects) · [Languages](#languages) · [Writing code](#writing-code) · [Editor](#editor)
- [Running and tests](#running-and-tests) · [Debugger](#debugger) · [Containers and servers](#containers-and-servers) · [Git](#git)
- [Claude and OpenCode](#claude-and-opencode) · [Other tools](#other-tools) · [Settings and plugins](#settings-and-plugins) · [Shortcuts](#shortcuts)

## Installation details

**Windows.** The setup program installs for the current user and needs no administrator rights. `TerminalIDEA-windows-x64.zip` is the portable
version. Start `tidea` in Windows Terminal. With Scoop:

```powershell
scoop bucket add terminal-idea https://github.com/BooperFlow/terminal-idea
scoop install terminal-idea
```

**Debian and Ubuntu.** The package adds an APT repository, so `sudo apt upgrade` brings new versions. Remove it with `sudo apt remove terminal-idea`.

**Other Linux distributions.** The AppImage has its own Python and Java (x86_64 and aarch64):

```sh
./Terminal_IDEA-x86_64.AppImage [project]     # start
./Terminal_IDEA-x86_64.AppImage --install     # the command tidea and an entry in the application menu
./Terminal_IDEA-x86_64.AppImage --uninstall
```

`TIDEA_JAVA_HOME=/usr/lib/jvm/jdk-25` replaces the built-in Java.

**macOS.** Use Homebrew, or unpack `TerminalIDEA-macos-arm64.zip` (Apple silicon) or `TerminalIDEA-macos-x64.zip` (Intel) and run `xattr -dr com.apple.quarantine tidea && ./tidea/tidea`:
the application is not signed by Apple. It needs JDK 17 or newer (`brew install openjdk`).

**From the sources.** Python 3.8+ and JDK 17+: `python3 -m tidea`.

**Updates.** The AppImage and the Windows version look for new releases once a day. **Help → Updates: …** chooses between asking, installing
automatically and not checking. An update is installed only when its checksums and its version are signed with the key of Terminal IDEA
(the key of the APT repository, `packaging/apt/terminal-idea-archive-keyring.asc`).

## Projects

Any folder is a project. **File → Open Project…** accepts a typed path (Tab completes it), the folder dialog of the system, or the built-in browser,
which also works without graphics. The language is detected from the files; change it in **File → Settings…**.

- **File → Clone Repository…** (C on the start screen) gets a project from Git; `owner/name` means GitHub.
- A new project with build files (Maven, Gradle), Lombok, settings that name programs or a Git repository is opened for viewing first: the IDE asks whether
  you trust it, because build tools, language servers, Git (through the configuration of the repository) and AI assistants (hooks and MCP
  servers in `.claude/settings.json`, `.mcp.json`, `opencode.json`) run code from it. Until then Git does not run in it, Claude reads only your
  own settings, and OpenCode and the assistants of `assistants.json` wait. **File → Trust This Project…** does it later. A worktree of a trusted project is trusted.
- **The project tree** follows the editor (File → Settings… turns that off) and shows the changes of Git in colour. Ctrl+C, Ctrl+X and Ctrl+V copy
  and move files; right click → Move… Packages, imports and includes of Java, Python, JavaScript, TypeScript, C and C++ are corrected.
- **File → Add Folder to the Window…** shows and searches more folders. A file of another folder is built (Ctrl+F9) and tested in its folder,
  and Git (commits, history, the Git window, the branch) works in the repository of the file that is open. Java and Kotlin programs are built
  by the IDE in the main folder only: right click on another folder → **Make It the Main Folder**.
- Sources are in `src/main/java`, `src/` or the project folder itself. All `*.jar` files in the project folder and in `lib/` are on the classpath.
- Lombok works when its jar is on the classpath; completion knows the generated methods. Other annotation processors are not run.
- Maven, Gradle, CMake and Makefile are detected. Ctrl+F9 builds with them.
- Run configurations are in `.tidea/project.json`, open tabs in `.tidea/workspace.json`.

**Java version.** **File → Project SDK (Java version)…** lists the JDKs found on the computer (the built-in one, `~/.jdks`, `/usr/lib/jvm`, SDKMAN, `JAVA_HOME`).
A project created in IntelliJ keeps its SDK.

## Languages

| Language | Run and build | Debugger | Tests | Language server (optional) |
|---|---|---|---|---|
| Java | JDK; compact source files of Java 25 | JDI | JUnit 5 | jdtls |
| Kotlin | `kotlinc` | JDI | through Gradle or Maven | kotlin-language-server |
| Python | `python3` or the chosen interpreter | built in | pytest | pylsp, pyright, basedpyright |
| C, C++ | gcc or clang | gdb, or lldb-dap | CTest | clangd |
| Rust | cargo, or rustc for single files | gdb, or lldb-dap | `cargo test` | rust-analyzer |
| Go | `go build` | Delve, or gdb | `go test` | gopls |
| JavaScript | Node.js | Node.js inspector | `node --test` | typescript-language-server |
| TypeScript | Node.js 22.6+, tsx, ts-node or tsc | Node.js inspector | `node --test` | typescript-language-server |
| Assembly | NASM, GNU as | gdb | | asm-lsp |

JSON, YAML, TOML, INI, CSS, SCSS, HTML, XML and Markdown are highlighted too.

Without a language server the IDE uses its own completion, navigation and checks. **Code → Install Language Server…** installs the one for the
open file. With it you also get renaming in the whole project, its quick fixes and, except for Java, Python and assembly, its file structure.

C and C++ programs are compiled together with the other sources of the folder that have no `main()`. The standard and compiler flags are in the settings.

**Assembly.** F5 assembles and runs a program with the label `main` or `_start`. While debugging, the **Debug** window shows the registers.
Ctrl+Alt+L aligns the code; Ctrl+Alt+M turns the selected lines into a procedure.

**Karel (Stanford).** Create a project from the template **Karel (Stanford)**, put `karel.jar` in `lib/` and the worlds in `worlds/`.
**Run → Run Karel in IDE** (Ctrl+Alt+K) records the program: ←/→ go through the steps, Space plays them.

## Writing code

- **Completion** appears while you type and with Ctrl+Space. Templates: `psvm`, `sout`, `fori`… and Tab; postfix forms: `expr.var`, `.sout`, `.for`…
- **Alt+Enter** fixes the error under the caret or offers improvements, including those of the language server.
- **Refactorings** (Ctrl+Alt+Shift+T): rename Shift+F6, extract variable Ctrl+Alt+V, extract method Ctrl+Alt+M, inline Ctrl+Alt+N, change signature Ctrl+F6.
- **Generate** (Alt+Insert): constructors, getters and setters, `toString`, `equals` and `hashCode`.
- **Navigation**: declaration Ctrl+B, implementations Ctrl+Alt+B, usages Alt+F7, classes and files Ctrl+N, everything Alt+Shift+N, file structure Ctrl+F12,
  type hierarchy Ctrl+H, call hierarchy Ctrl+Alt+H.
- Unused code is faded. The name under the caret is highlighted everywhere in the file.

## Editor

- **View → Open in a New Window…** shows a tool window (Terminal, Claude, Run, Problems, Tests…) in a new terminal window,
  for another screen: it is drawn live and takes keys and clicks; Ctrl+Q there closes it. The Terminal there is a shell of its own.
  Inside tmux it opens a new window of tmux; without a graphical session the command to run elsewhere is shown and copied.

- What the mouse is over (menus, buttons, tabs, rows of the project tree and of the tool windows) is highlighted; in a menu the mouse
  chooses the item. Terminals that do not report the moves of the mouse show no highlight.
- Several carets: Alt+J adds the next occurrence, Alt+Shift+click adds a caret. Alt+drag selects a column.
- Folding with Alt+- and Alt+=, split editor with Ctrl+Alt+\\, soft wrap with Alt+Shift+W, Markdown preview with Alt+Shift+M.
- **View → Vim Mode**: motions, operators, text objects, registers, marks, macros and commands; `:help` lists them. Menus and shortcuts with Alt keep working.
- Files are saved after 15 seconds without typing and when the terminal loses focus. Unsaved text survives a crash.
- Indentation comes from `.editorconfig`, or is the same as in the rest of the file. `trim_trailing_whitespace`, `insert_final_newline`, and for new
  files `end_of_line` and `charset` are used too.
- The encoding, BOM and line endings of a file stay as they were; **File → File Encoding…** changes them.
- If another program changed a file you are editing, autosave leaves it alone and Ctrl+S asks what to keep.
- **File → Local History…** (Alt+Shift+H) has every saved version of a file.
- **Spelling** in Russian and English: comments and strings of code, Markdown and text files are checked, words that look like code
  (names of the code around, `camelCase`, `snake_case`, abbreviations, paths, addresses) are not. Misspelled words are underlined;
  Alt+Enter offers corrections or keeps the word in your dictionary (`words.txt` in the settings folder; a project can have
  `.tidea/words.txt`). A commit message with a mistake is stopped once. It uses hunspell or aspell with their dictionaries
  (`sudo apt install hunspell hunspell-en-us hunspell-ru`, `brew install hunspell`); on Windows the spell checker of Windows is
used, with the languages added in its settings. **View → Spelling** turns it off.
- **Big files and logs.** A file over 8 MB opens for reading only, whatever its size: the lines are read from disk when they are shown.
  **View → Follow the End of File (tail -f)** shows what is added to a file (also a small one, and on the server of a remote project);
  a log that is replaced or cut is read again. **View → Filter Lines…** shows only the lines with a text or a regular expression, or only
  warnings and errors; the line numbers stay those of the file. Ctrl+F and F3 find text in the whole file. `.log` files have colours for
  times and levels; colour codes of terminals are hidden.
  **View → Show a JSON Log as a Table** shows a log written as JSON (one object a line) in columns: time, level, the fields most lines have,
  the message, the other fields as `key=value`. **Filter Lines…** then takes a field: `user_id=42`, `level!=info`, `msg~timeout`, also
  `http.status=500` inside objects. **View → Errors over Time…** counts errors and warnings by time; Enter goes to the first of a moment.
  The same works for the logs of containers and pods.

## Running and tests

- F5 runs the current file, F6 lets you choose, Ctrl+F2 stops. Type in the **Run** window to send input; Ctrl+D ends it.
- **Ctrl+Alt+R** runs the tests; ▶ next to a test runs only that one. In the **Tests** window (Alt+8) F repeats the failed ones and H shows earlier runs.
- **Run → Run Tests on Save** runs the failed tests and those of the saved file. The window opens only when one fails.
- **Run → Run with Coverage**: Java, Python, C, C++ and Rust. **Run → Profile**: Python, Java, C, C++ and Rust.
- **Run → Profile a Running Program…** measures a Java or Python program that runs already, for the seconds you choose, without
  stopping it: CPU (where the time goes) and memory (what is allocated, and where in the project). Java needs `jcmd` of a JDK
  (a Flight Recording is made); Python needs Python 3.14 or newer (`sys.remote_exec`; on macOS only root may do it).
- **Run → Input/Output Tests…** compares the output of a program with files: `NN.in` is the input, `NN.out` the expected answer.

## Debugger

Click left of a line number or press Ctrl+F8 to set a breakpoint, then Shift+F9 to start.

- F8 steps over, F7 into, Shift+F8 out, F9 continues, Alt+F9 runs to the caret, Alt+F8 evaluates an expression.
- The **Debug** window (Alt+5) has the call stack, variables, watches and the console; Tab switches between them, F2 changes a value.
- **One test**: put the caret into it and press Shift+F9, or press D in the **Tests** window.
- **Run → Attach to Process…** debugs a program that is running already; Ctrl+F2 disconnects and the program goes on. Java needs
  `-agentlib:jdwp=transport=dt_socket,server=y,suspend=n,address=5005`. Python 3.14 and newer is reached on Linux, macOS and Windows
  (`sys.remote_exec`; macOS allows it only to root, so the IDE asks for the password of sudo in the Terminal); older Pythons need gdb and Linux.
- **Java**: Ctrl+F9 puts changed methods into the program you are debugging.
- **Run → Java Threads and Memory…** asks a Java program that runs (here, in the container or on the server) with `jcmd` for its threads,
  and shows a deadlock first; or for its memory by class, the biggest first.
- **Python**: Ctrl+F9 gives the changed functions and methods of the saved files their new code in the program you are debugging,
  also one you attached to; new functions, classes and methods are added. The code at the top of a module does not run again, and
  calls that have begun end with the old code.
- Breakpoints can have conditions. The program also stops at unhandled exceptions, and for Java at changes of a field (**Run → Field Watchpoints (Java)…**).
- **Logpoints**: in the properties of a breakpoint (Ctrl+Shift+F8) give a log expression and choose not to suspend: the debugger
  itself prints its value on every pass (Java, Python, Node.js, gdb, lldb-dap) and the program does not stop at all.
- **Several programs at once**: debug a server, then its client (or several services): the one that runs goes on.
  The Debug window shows a tab for each program; the program that stops at a breakpoint is the one shown, and
  Run → Next Debugged Program switches. A breakpoint is given to every program of its language.
  A Python program started by the one that is debugged (`subprocess`, `multiprocessing` with spawn) is debugged too,
  as a program of its own (copies made by `fork` are not).
- **Smart Step Into** (Shift+F7): of the calls of the line (`add(sq(i), sq(2))`) you choose the one to step into; the others are passed.
- **Run → Restart Frame** (`r` in the Frames of the Debug window) starts the selected function again: Java drops the frames and calls
  the method again with the same arguments, Node.js does the same; Python goes back to the first line of the function that runs
  (its variables keep their values); C, C++, Rust and Go do it in a recording.
- **Run → Watch Memory…** (`w` on a variable) stops a C, C++, Rust or Go program when an expression is written or read, and shows the
  old and new value. Hardware watchpoints are few: four on x86.
- **Going back** in C, C++, Rust and Go: **Run → Record from Here** records the program from where it stopped (gdb's own recording,
  Linux, for a short part of a program: it is slow), **Run → Debug with Recording (rr)** records the whole program with rr and replays it.
  Then **Step Back** (`b`), **Step Back Into**, **Step Back Out** and **Continue Backwards** (`B`) go back to earlier lines, values and
  breakpoints. rr needs `kernel.perf_event_paranoid` 1 or lower, and does not work in most virtual machines.

## Containers and servers

**File → Run in Container…** builds, runs, debugs and tests in Docker or Podman on Linux and macOS. New terminals open there too. Choose:

- a **dev container** (`devcontainer.json`): image or Dockerfile, environment variables, forwarded ports, user and `postCreateCommand` are used,
  also with Docker Compose; features are not supported;
- a service of a **Docker Compose** file; the services it depends on start too;
- the **Dockerfile** of the project, or any **image**.

The IDE asks before it starts the container of a project you have just opened, and stops it when you leave. Debugging C, C++, Rust, Go and
assembly needs gdb in the container; the IDE offers to install it. The checks while you type work on your computer. Java is compiled by the IDE
for the version that the container or server has; preview features need the same version in **Project SDK**.

**View → Containers** lists the containers of Docker or Podman, grouped by their Docker Compose project, and the pods of the current
Kubernetes context (`n` changes the namespace). Enter shows what can be done with the selected one; the keys are `l` logs (in the log view:
they are followed and can be filtered), `t` a terminal in it (a new tab of the Terminal window; `+` there opens another shell), `s` start
or stop, `Del` remove, `d` connect the debugger to a Java or Node.js program in it (a pod is reached through `kubectl port-forward`, a
container through its published port or, on Linux, its address), `p` forward a port of a pod. In a project on a server the commands run there.
Running containers and pods show their CPU and memory (pods need the metrics server of the cluster). `v` switches the list to
**images** (run a container of one, pull it again, remove it), **volumes** and **networks**. When the project has a `compose.yaml`
(or `docker-compose.yml`), its row offers `up`, `up --build` and `down`; they run in a terminal tab, so their output is seen.

**File → Open Remote Project (SSH)…** copies the project to this computer and keeps both copies in step (only `ssh` is needed, also on
Windows and macOS; editing and searching do not wait for the server): what you save goes there within seconds and before every run,
what changes there comes here. Folders that tools make again (`node_modules`, `target`, `build`…) stay on the server. A file changed on
both sides keeps your version; the server's one is saved next to it as `….from-server`. The other choice, **mounted with sshfs**, uses the folder of the server itself. Either way programs are built, tested and run on the server; the terminal opens there too. The debugger works there too;
C, C++, Rust, Go and assembly need gdb on the server, otherwise the IDE offers to debug on your computer. Log in without a password first (`ssh-copy-id`).

**Sessions over SSH.** Started over SSH, the IDE runs in a session of its own: when the connection drops, it goes on with the programs,
debuggers and terminals it runs, and `tidea` (the same command, after logging in again) shows it as it was. **File → Detach (Keep Running)**
leaves it on purpose, Ctrl+Q ends it. `tidea --sessions` lists the sessions; `tidea --no-session` (or `"ssh_sessions": false` in the settings)
starts the IDE the old way, `tidea --session` starts a session also without SSH. On Windows the IDE of a session runs in a console of its own (it needs
pywinpty, which the installer has); its terminals reach it through a local port with a key that only your account can read.

**Two people in one session.** `tidea --join` shows a session of your account in another terminal: the guest sees what the owner does
and leaves with Ctrl+]. Guests only watch until the owner chooses **File → Guests May Type**. **File → Share Session…** lets one more user
of the computer join (`tidea --join /tmp/tidea-share-…/s.sock`, the IDE copies the command); the session checks who connects. The size of
the screen is the owner's.

**The IDE itself on a server.** Copied text reaches the clipboard of your computer if the terminal supports OSC 52 (kitty, WezTerm, Windows Terminal;
iTerm2 after you allow it). tmux has to be 3.2 or newer. Paste with the shortcut of the terminal, usually Ctrl+Shift+V.

## Git

- **Ctrl+K** opens the commit window: choose files or single changes, write the message, Alt+P commits and pushes. Alt+Shift+K pushes, Ctrl+T pulls.
- The **Git** window (Alt+9) lists the changes: Space marks, Enter shows the difference. Changed lines are marked next to the line numbers.
- Branches, stash, blame (**Git → Annotate with Git Blame**), the log of all branches with cherry-pick and revert, and **Interactive Rebase…**
- **Worktrees…** checks out another branch in its own folder. **Find the Commit with the Mistake (Bisect)…** asks you, or a command, about old versions.
- Merge conflicts open in three columns: ←/→ take a side, b takes both.
- **Pull Requests (GitHub)…** needs the program `gh`: read, comment, check out and approve.

**AI review before a commit** is a setting (Settings → "Claude reviews the changes before a commit", off unless you turn it on).
When it is on, Commit first gives the diff to the assistant chosen in Settings: the possible bugs it finds are marked ▲ on their
lines and listed in the Problems window, and the commit waits; committing again commits anyway, and with nothing found it commits
at once. The marks follow their lines while you edit; Git → Clear AI Review Marks removes them. Alt+R in the commit window asks
for a review in words at any time.

## AI assistants

**File → Settings… → AI assistant** chooses Claude Code, OpenCode, another assistant or all of them. They use your installation and its login;
no API key is needed.

**More assistants.** **File → AI Assistants…** opens `assistants.json` in the settings folder; every entry is a program that answers a
question, for example Gemini CLI, Codex, Aider or a model of Ollama:

```json
[{"name": "Gemini", "product": "Gemini CLI", "command": ["gemini", "-p", "{prompt}"], "interactive": ["gemini"], "edits": true}]
```

`{prompt}` is the question with what the editor shows (without it the question goes to the program's input); `"edits": true` shows the
files it changes and offers them for review; `"interactive"` opens it full screen (Alt+Shift+A); `"ask"` is the command for one question
and `"env"` adds environment variables. Saved, the assistant is in the Settings at once. A plugin can add an assistant with code:
`tidea.assistants.register(SomeChat)`, a class like `ClaudeChat` in `claude.py` (see `assistants.py`).

- **Alt+A** opens the chat. Tab switches the mode: **Ask** only reads, **Code** changes files of the project, **Full** may run any command once you have confirmed the mode.
- After changes **Review** shows every difference; keep or revert each file. Earlier versions are in the local history.
- **Alt+I** rewrites the selected code, Ctrl+G in the commit window writes the message, **Alt+Shift+A** opens the assistant in full screen.
- **File → AI Effort…** sets how hard the assistant thinks, separately for the chat, code completion, edits, commit messages and reviews:
  a weaker level answers sooner. `default` leaves it to the assistant. Claude Code gets `--effort`, OpenCode `--variant`; a level an
  assistant does not have becomes the nearest weaker one. An assistant of `assistants.json` takes it with `"effort": ["-c",
  "model_reasoning_effort={effort}"]` (and `"efforts"`, the levels it knows).

## Other tools

- **Terminal**: Alt+F12 or Alt+T.
- **HTTP client**: write `GET https://…` in a `.http` file and press F5. Variables like `{{host}}` come from `http-client.env.json`.
- **Jupyter notebooks**: every cell begins with `# %%` (`// %%` in Kotlin and other languages with `//` comments), text with `# %% [markdown]`.
  F5 runs the cell, Shift+Enter also goes to the next one, Ctrl+F2 stops it; the variables stay, also on Windows. Click a result to see all of it.
  Python runs in the IDE's own kernel: Jupyter is not needed; of its commands `!…`, `%pip`, `%cd`, `%time` and `%%bash` work, and **Shift+F9
  debugs the cell**: breakpoints in the notebook stop it, F8 and F7 step through it.
  Other languages (R with IRkernel, Julia with IJulia, Kotlin, Scala…) run in the kernels that Jupyter has installed; **Run → Notebook Kernel…**
  chooses one, also a Python with ipykernel. **Run → Export to HTML** saves the notebook with its results as one page.
  **View → Notebook Variables** lists what the cells have made (type, size, value), also while a cell runs; Enter on a table
  (a DataFrame of pandas or polars, a NumPy array, a list of dicts) opens it in a viewer: ←→ choose a column, `s` sorts by it
  (again: the other way), `/` keeps rows with a text or `column=value`; only the rows shown are sent by the kernel.
- **Databases**: SQLite, PostgreSQL (through `psql`), MySQL and MariaDB (through `mysql`). In a `.sql` file F5 runs the statement under the caret;
  tables and columns are suggested while you type.
- **Build → Add Library from Maven Central…**, **Build → Maven / Gradle Tasks…**
- Pictures open in kitty, Ghostty, WezTerm and iTerm2.

## Settings and plugins

- **File → Settings…** has the theme, language and compilers; **File → Keymap…** changes shortcuts; **File → Import Theme…** reads IntelliJ and VS Code themes.
- **File → Settings Repository…** keeps the settings in Git.
- Plugins are Python files in `~/.config/terminal-idea/plugins/`. Their function `register(ide)` adds commands, event handlers and windows;
  **File → Plugins…** creates an example.
- Errors of the IDE are written to `~/.cache/terminal-idea/error.log`.

## Shortcuts

| Action | Keys |
|---|---|
| Run / choose / stop / run again | F5 / F6 / Ctrl+F2 / Ctrl+F5 |
| Debug / build | Shift+F9 / Ctrl+F9 |
| Completion / fixes / generate | Ctrl+Space / Alt+Enter / Alt+Insert |
| Class or file / recent files / structure | Ctrl+N / Ctrl+E / Ctrl+F12 |
| Declaration / back / forward | Ctrl+B / Ctrl+Alt+← / Ctrl+Alt+→ |
| Find / replace / find in files / usages | Ctrl+F / Ctrl+R / Alt+Shift+F / Alt+F7 |
| Rename / format / optimize imports | Shift+F6 / Ctrl+Alt+L / Ctrl+Alt+O |
| Comment / duplicate / delete / move a line | Ctrl+/ / Ctrl+D / Ctrl+Y / Alt+Shift+↑↓ |
| Undo / redo | Ctrl+Z / Alt+Shift+Z |
| Project (or « in its title, » in the toolbar) / Run / Problems / Terminal | Alt+1 / Alt+4 / Alt+6 / Alt+F12 |
| Distraction-free / presentation | Alt+Shift+X / Alt+Shift+P |
| Menu / all shortcuts | F10 / F1 |
| Back to the editor / hide the window | Esc / Shift+Esc |
| Save all / exit | Ctrl+S / Ctrl+Q |

If the terminal takes F10 or F1 for itself (GNOME Terminal does), use Alt+F for the menu or turn those shortcuts off in its settings.
Hold Shift to select text with the mouse for the system clipboard.
