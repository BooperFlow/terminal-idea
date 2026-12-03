Terminal IDEA — IntelliJ-style IDE for Java, C, C++ and Python that runs in a terminal.

## Debian / Ubuntu (recommended, ~100 KB)

```sh
wget https://github.com/BooperFlow/terminal-idea/releases/latest/download/terminal-idea_all.deb
sudo apt install ./terminal-idea_all.deb
```

Uses the system `python3` and JDK (`openjdk-25-jdk-headless`) from apt. The package adds a signed APT
repository, so later versions arrive with `sudo apt upgrade`.

## Other distributions: AppImage (self-contained, ~68 MB)

```sh
chmod +x Terminal_IDEA-x86_64.AppImage && ./Terminal_IDEA-x86_64.AppImage --install
```
Bundles Python and Java 25 but prefers a system JDK when one is installed; updates itself from these releases.

### 1.5.0
- New frame renderer: no more black blocks or jerks while scrolling (ncurses' hardware scrolling is gone; frames are
  diffed and sent in one write), exact 24-bit Darcula colors on truecolor terminals, wavy red underline for errors.
- Unused code is drawn semi-transparent: unused functions/methods, private fields, locals and imports
  (Java), pyflakes and gcc "unused" warnings (Python, C/C++).
- The symbol at the caret highlights all its occurrences in the file (with marks on the scrollbar); the status
  bar shows how often it is used in the file and in the project.

### 1.4.0
- **Debugger** for Java (JDI), C/C++ (gdb) and Python: breakpoints with conditions (Ctrl+F8 / gutter click),
  step over/into/out (F8/F7/Shift+F8), resume (F9), run to cursor, evaluate expressions and watches (Alt+F8),
  call stack and variables tree, inline values in the editor, stop on uncaught exceptions / signals. Shift+F9 starts.
- **C, C++ and Python**: highlighting, on-the-fly errors (gcc/g++, Python syntax + pyflakes), completion
  (jedi for Python), templates, run with F5, file structure, find usages, rename.
- Project language is detected automatically (asks for mixed folders); choose it in Open Project or File > Settings.
- Smoother scrolling: no black flashes (themed background, synchronized frame output), coalesced input.

### 1.3.2
- Same as 1.3.1 (menu-launch fix); republished because the APT repository deployment of 1.3.1 failed.

### 1.3.1
- Fix: starting Terminal IDEA from the application menu opened an empty terminal on Debian/Ubuntu
  (x-terminal-emulator expects `-T title -e command`).

### 1.3.0
- **Claude in the IDE** (Alt+A) through your own Claude Code login — no API key. Code mode (default): Claude writes
  and edits project files live in the editor (changed lines marked, Ctrl+Z undoes), compiles and runs Java;
  Ask mode is read-only; Full mode allows any command after confirmation. Editor context (file, caret, selection,
  compiler errors, build/run commands for the project JDK) is attached automatically.
- Alt+Enter on an error: "Ask Claude: explain this error". Continue existing Claude Code conversations (⟲ Sessions).
- Alt+Shift+A: full-screen Claude Code in the project, the IDE reloads changed files afterwards.

### 1.2.1
- Debian package now recommends `openjdk-25-jdk-headless` and `openjdk-25-jre` directly, so apt installs
  Java 25 even when an older default JDK is already present. The IDE suggests the apt command when a
  project needs a newer Java.

### 1.2.0
- Debian package + APT repository: everything (Python, Java, ncurses) comes from system packages.
- System JDKs (`/usr/lib/jvm`, installed by apt) are preferred; IntelliJ's `~/.jdks` next; bundled last.
- Cyrillic: identifiers, packages, class and file names, project paths, console I/O, `LANG=C` terminals,
  Alt-shortcuts with the Russian keyboard layout.
- Errors in `obj.method(...)` calls highlight the method name.

### 1.1.0
- Java 25 compact source files, `import static` (e.g. `karel.Karel.*`), Project SDK selection, preview features on by default.
- Open Project via the system file dialog or a built-in file browser. Self-update from GitHub Releases.
