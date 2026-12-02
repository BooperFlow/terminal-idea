Terminal IDEA — IntelliJ-style Java IDE that runs in a terminal (Linux x86_64).

**Download** `Terminal_IDEA-x86_64.AppImage`, then:

```sh
chmod +x Terminal_IDEA-x86_64.AppImage
./Terminal_IDEA-x86_64.AppImage            # welcome screen
./Terminal_IDEA-x86_64.AppImage ~/project  # open a project
./Terminal_IDEA-x86_64.AppImage --install  # `tidea` command + app menu entry
```

Self-contained: bundles Python 3.12 and a Java 25 LTS runtime (Eclipse Temurin, with compiler and Swing for Karel).
Nothing else is required on the target machine (glibc 2.17+). Double-clicking the file opens it in a terminal window.

Features: project view, tabs, Darcula highlighting, on-the-fly error analysis, type-aware completion with auto-import,
live & postfix templates, Alt+Enter quick fixes, Generate, Rename, Reformat, Find in Files / Usages,
Run with console input and clickable stack traces, built-in terminal, Stanford Karel support.

The app checks this page for new releases once a day and offers to update itself
(Help > Check for Updates; Help > Updates to switch between ask / automatic / off).
