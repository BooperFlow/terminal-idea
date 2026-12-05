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
automatically and not checking.

## Projects

Any folder is a project. **File → Open Project…** accepts a typed path (Tab completes it), the folder dialog of the system, or the built-in browser,
which also works without graphics. The language is detected from the files; change it in **File → Settings…**.

- **File → Clone Repository…** (C on the start screen) gets a project from Git; `owner/name` means GitHub.
- A new project with build files, Lombok or settings that name programs is opened for viewing first: the IDE asks whether you trust it, because build
  tools and language servers run code from it. **File → Trust This Project…** does it later.
- **The project tree** follows the editor (File → Settings… turns that off) and shows the changes of Git in colour. Ctrl+C, Ctrl+X and Ctrl+V copy
  and move files; right click → Move… Packages, imports and includes of Java, Python, JavaScript, TypeScript, C and C++ are corrected.
- **File → Add Folder to the Window…** shows and searches more folders. Builds, tests and commits belong to the main folder; right click on another
  folder → **Make It the Main Folder**.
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

- Several carets: Alt+J adds the next occurrence, Alt+Shift+click adds a caret. Alt+drag selects a column.
- Folding with Alt+- and Alt+=, split editor with Ctrl+Alt+\\, soft wrap with Alt+Shift+W, Markdown preview with Alt+Shift+M.
- **View → Vim Mode**: motions, operators, text objects, registers, marks, macros and commands; `:help` lists them. Menus and shortcuts with Alt keep working.
- Files are saved after 15 seconds without typing and when the terminal loses focus. Unsaved text survives a crash.
- Indentation comes from `.editorconfig`, or is the same as in the rest of the file. `trim_trailing_whitespace`, `insert_final_newline`, and for new
  files `end_of_line` and `charset` are used too.
- The encoding, BOM and line endings of a file stay as they were; **File → File Encoding…** changes them.
- If another program changed a file you are editing, autosave leaves it alone and Ctrl+S asks what to keep.
- **File → Local History…** (Alt+Shift+H) has every saved version of a file.

## Running and tests

- F5 runs the current file, F6 lets you choose, Ctrl+F2 stops. Type in the **Run** window to send input; Ctrl+D ends it.
- **Ctrl+Alt+R** runs the tests; ▶ next to a test runs only that one. In the **Tests** window (Alt+8) F repeats the failed ones and H shows earlier runs.
- **Run → Run Tests on Save** runs the failed tests and those of the saved file. The window opens only when one fails.
- **Run → Run with Coverage**: Java, Python, C, C++ and Rust. **Run → Profile**: Python, Java, C, C++ and Rust.
- **Run → Input/Output Tests…** compares the output of a program with files: `NN.in` is the input, `NN.out` the expected answer.

## Debugger

Click left of a line number or press Ctrl+F8 to set a breakpoint, then Shift+F9 to start.

- F8 steps over, F7 into, Shift+F8 out, F9 continues, Alt+F9 runs to the caret, Alt+F8 evaluates an expression.
- The **Debug** window (Alt+5) has the call stack, variables, watches and the console; Tab switches between them, F2 changes a value.
- **One test**: put the caret into it and press Shift+F9, or press D in the **Tests** window.
- **Run → Attach to Process…** debugs a program that is running already; Ctrl+F2 disconnects and the program goes on. Java needs
  `-agentlib:jdwp=transport=dt_socket,server=y,suspend=n,address=5005`, Python needs gdb and Linux.
- **Java**: Ctrl+F9 puts changed methods into the program you are debugging.
- Breakpoints can have conditions. The program also stops at unhandled exceptions, and for Java at changes of a field (**Run → Field Watchpoints (Java)…**).

## Containers and servers

**File → Run in Container…** builds, runs, debugs and tests in Docker or Podman on Linux and macOS. New terminals open there too. Choose:

- a **dev container** (`devcontainer.json`): image or Dockerfile, environment variables, forwarded ports, user and `postCreateCommand` are used,
  also with Docker Compose; features are not supported;
- a service of a **Docker Compose** file; the services it depends on start too;
- the **Dockerfile** of the project, or any **image**.

The IDE asks before it starts the container of a project you have just opened, and stops it when you leave. Debugging C, C++, Rust, Go and
assembly needs gdb in the container; the IDE offers to install it. The checks while you type work on your computer. Java is compiled by the IDE
for the version that the container or server has; preview features need the same version in **Project SDK**.

**File → Open Remote Project (SSH)…** mounts a folder of a server with `sshfs`. Programs are built, tested and run on the server; the terminal opens there too. The debugger works there too;
C, C++, Rust, Go and assembly need gdb on the server, otherwise the IDE offers to debug on your computer. Log in without a password first (`ssh-copy-id`).

**The IDE itself on a server.** Copied text reaches the clipboard of your computer if the terminal supports OSC 52 (kitty, WezTerm, Windows Terminal;
iTerm2 after you allow it). tmux has to be 3.2 or newer. Paste with the shortcut of the terminal, usually Ctrl+Shift+V.

## Git

- **Ctrl+K** opens the commit window: choose files or single changes, write the message, Alt+P commits and pushes. Alt+Shift+K pushes, Ctrl+T pulls.
- The **Git** window (Alt+9) lists the changes: Space marks, Enter shows the difference. Changed lines are marked next to the line numbers.
- Branches, stash, blame (**Git → Annotate with Git Blame**), the log of all branches with cherry-pick and revert, and **Interactive Rebase…**
- **Worktrees…** checks out another branch in its own folder. **Find the Commit with the Mistake (Bisect)…** asks you, or a command, about old versions.
- Merge conflicts open in three columns: ←/→ take a side, b takes both.
- **Pull Requests (GitHub)…** needs the program `gh`: read, comment, check out and approve.

## Claude and OpenCode

**File → Settings… → AI assistant** chooses Claude Code, OpenCode or both. They use your installation and its login; no API key is needed.

- **Alt+A** opens the chat. Tab switches the mode: **Ask** only reads, **Code** changes files of the project, **Full** may run any command once you have confirmed the mode.
- After changes **Review** shows every difference; keep or revert each file. Earlier versions are in the local history.
- **Alt+I** rewrites the selected code, Ctrl+G in the commit window writes the message, **Alt+Shift+A** opens the assistant in full screen.

## Other tools

- **Terminal**: Alt+F12 or Alt+T.
- **HTTP client**: write `GET https://…` in a `.http` file and press F5. Variables like `{{host}}` come from `http-client.env.json`.
- **Jupyter notebooks** (Python): every cell begins with `# %%`, text with `# %% [markdown]`. F5 runs the cell, Shift+Enter also goes to the next one, Ctrl+F2 stops it.
  Click a result to see all of it. Jupyter is not needed; of its commands `!…`, `%pip`, `%cd`, `%time` and `%%bash` work.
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
