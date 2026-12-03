# Terminal IDEA

IDE для **Java, C, C++ и Python** в терминале Linux с логикой и раскладкой в стиле IntelliJ IDEA:
дерево проекта, вкладки, подсветка Darcula, анализ ошибок «на лету», автодополнение,
quick fixes (Alt+Enter), Generate, рефакторинг Rename, запуск/сборка, консоль с вводом,
встроенный терминал. Работает поверх `curses` (Python 3, без сторонних библиотек).

## Установка (Debian / Ubuntu) — рекомендуется

```sh
wget https://github.com/BooperFlow/terminal-idea/releases/latest/download/terminal-idea_all.deb
sudo apt install ./terminal-idea_all.deb
tidea                       # или «Terminal IDEA» в меню приложений
```

Пакет весит ~100 КБ: в нём только сама IDE. Всё остальное — системные пакеты, которые обновляет
`sudo apt upgrade`: `python3` (с curses/ncurses), `openjdk-25-jdk-headless` (компилятор и анализ кода),
рекомендуемые `openjdk-25-jre` (окна Swing, например Karel), `zenity` (системный выбор папок), `xclip`.
Пакет подключает APT-репозиторий https://booperflow.github.io/terminal-idea (подписан ключом
`/usr/share/keyrings/terminal-idea-archive-keyring.gpg`), поэтому новые версии IDE тоже приходят
через `sudo apt upgrade`. Удаление: `sudo apt remove terminal-idea`.

Запуск:
```sh
tidea                         # экран приветствия: новый проект / открыть / недавние
tidea ~/IdeaProjects/app      # открыть папку как проект
tidea src/Main.java           # открыть файл (корень проекта найдётся сам)
```

## AppImage (для других дистрибутивов, всё своё внутри)

```sh
packaging/build-appimage.sh        # -> dist/Terminal_IDEA-x86_64.AppImage
```
Скрипт скачивает (с проверкой SHA-256) портативный Python 3.12 (python-build-standalone),
JDK Temurin 25 LTS (из него через `jlink` собирается урезанная Java-среда с компилятором,
JDI и Swing для Karel) и рантайм AppImage. Нужны `curl`, `tar`, `mksquashfs` (пакет squashfs-tools).
Скачанное кэшируется в `build/downloads`.

Готовый файл не требует ни Python, ни Java на целевой машине (нужен только Linux x86_64 с glibc ≥ 2.17):
```sh
chmod +x Terminal_IDEA-x86_64.AppImage
./Terminal_IDEA-x86_64.AppImage [проект]   # из терминала
./Terminal_IDEA-x86_64.AppImage --install  # команда tidea + ярлык в меню приложений
./Terminal_IDEA-x86_64.AppImage --uninstall
./Terminal_IDEA-x86_64.AppImage --selftest # проверка Java/компилятора
```
При запуске двойным кликом или из меню приложение само открывает окно терминала (берёт `$TERMINAL`,
GNOME Console/Terminal, Konsole, kitty, Alacritty, foot, xterm…). Встроенную Java можно заменить своей:
`TIDEA_JAVA_HOME=/usr/lib/jvm/jdk-25 ./Terminal_IDEA-…AppImage`.

### Обновления

Раз в сутки приложение проверяет страницу релизов на GitHub и предлагает обновиться (**Help → Check for Updates**).
Новый AppImage скачивается рядом с текущим, сверяется с `.sha256` из релиза и заменяет файл; запускается
после **Restart Now** или при следующем старте. **Help → Updates** переключает режим: спрашивать /
устанавливать автоматически / не проверять. Последняя версия всегда здесь:
`https://github.com/BooperFlow/terminal-idea/releases/latest/download/Terminal_IDEA-x86_64.AppImage`

## Java (Project SDK)

Как в IntelliJ, у проекта своя версия Java — **File → Project SDK…** (Ctrl+Alt+S, или клик по «Java NN»
в строке состояния). Найденные JDK: встроенный в AppImage (25 LTS), `~/.jdks` (скачанные IntelliJ),
`/usr/lib/jvm`, SDKMAN, `JAVA_HOME`. Если проект создан в IntelliJ, берётся его SDK из `.idea/misc.xml`
(или JDK, подходящий под language level). Preview-возможности (`--enable-preview`) включены по умолчанию; выключаются там же.

Поддерживаются компактные исходники Java 25 (`void main()` без класса) и `import static`, например
Karel, который подключается как `import static karel.Karel.*;` + папка `src/karel/Karel.java`.

## Без AppImage

Нужно: Python 3.8+, Java 17+ (JDK). Если в системе только JRE без `javac`, IDE использует
модуль `jdk.compiler` самой JVM; если нет и его — `sudo apt install openjdk-25-jdk`.

В окне **Open Project** (экран приветствия → Open, или File → Open Project…) путь можно ввести
(Tab дополняет), выбрать в системном проводнике — **Folder… (Ctrl+O)** / **File… (Ctrl+F)**
(zenity / kdialog / yad) — или во встроенном браузере файлов **Browse here… (Ctrl+B)**, который работает
и без графики (например, по SSH).

## Структура проекта

- исходники: `src/main/java` (Maven/Gradle-раскладка) или `src/`, иначе корень;
- библиотеки: все `*.jar` в корне проекта и в `lib/` — попадают в classpath для анализа,
  автодополнения, сборки и запуска;
- сборка: `out/production/<имя>` (как в IntelliJ), ресурсы из `src/main/resources`;
- настройки: `.tidea/project.json` (конфигурации запуска), `.tidea/workspace.json` (открытые вкладки).

## Karel (Stanford)

1. Создайте проект: экран приветствия → **New Project** → шаблон **Karel (Stanford)**
   (или откройте существующую папку с заданием).
2. Положите `karel.jar` в `lib/` (или в корень проекта), миры (`*.w`) — в `worlds/`.
3. Классы `extends SuperKarel` / `Karel` (а также ACM `ConsoleProgram`, `GraphicsProgram`)
   запускаются без `main()` — значок ▶ стоит у класса и у `run()`; **F5** / **Shift+F10**.
   Окно Karel откроется в графической сессии (нужен `DISPLAY`/Wayland).
4. Автодополнение знает методы Karel (`move()`, `turnLeft()`, `frontIsClear()` …), новый класс:
   **Alt+Insert → Java Class → Karel program**.

## Подсветка использований

Неиспользуемые функции, методы, приватные поля, локальные переменные и импорты рисуются полупрозрачными (как в IntelliJ).
Курсор на имени подсвечивает все его вхождения в файле и ставит метки на полосе прокрутки; в строке состояния —
сколько раз оно встречается в файле и в проекте (Alt+F7 — полный список).

## Языки

Java, C, C++, Python: подсветка, отступы и комментарии по правилам языка, ошибки на лету (javac; gcc/g++;
Python — синтаксис и pyflakes), подсказки (Java — по типам; Python — jedi; C/C++ — по словам, ключевым словам и
стандартной библиотеке), переход к объявлению, шаблоны (`main`, `fori`, `cout`, `pf`, `ifm`…), запуск по F5.
C/C++: файл с `main()` собирается вместе с остальными `.c/.cpp` из той же папки (`-g -O0 -Wall -Wextra`,
стандарт и флаги — в настройках), бинарник в `out/build/`. Python запускается системным `python3`
(или выбранным интерпретатором) из папки скрипта.

Язык проекта IDE определяет сама по файлам; если в папке несколько языков — спрашивает при открытии.
В окне **Open Project** язык можно выбрать заранее, а сменить — в **File → Settings… (Ctrl+Alt+S)**: там же
стандарты C/C++, флаги компилятора, интерпретатор Python, Java SDK, preview-возможности и режим обновлений.

## Отладчик

**Shift+F9** — отладка текущего файла (Java — JDI, C/C++ — gdb, Python — встроенный отладчик на bdb).
- Точки останова: **Ctrl+F8** или клик в гуттере слева от номера строки; условия — **Run → Breakpoint Condition…**,
  список — **Run → View Breakpoints…**; по умолчанию остановка и на необработанных исключениях (C/C++ — на сигналах вроде SIGSEGV).
- **F8** шаг через, **F7** шаг внутрь, **Shift+F8** шаг наружу, **F9** продолжить, **Alt+F9** до курсора,
  **Alt+F8** вычислить выражение (и добавить в наблюдаемые), **Ctrl+F2** остановить.
- Окно **Debug (Alt+5)**: стек вызовов, дерево переменных (объекты, массивы, списки, словари, структуры),
  наблюдаемые выражения, консоль программы с вводом (Tab переключает Frames / Variables / Console).
- В редакторе подсвечена текущая строка, значения переменных показываются серым прямо после кода.

## Claude в IDE

Окно **Claude** (Alt+A) — чат с Claude прямо в IDE через ваш Claude Code (команда `claude`) и его текущий вход
по подписке: API-ключ и повторный вход не нужны. Если Claude Code ещё не установлен:
`curl -fsSL https://claude.ai/install.sh | bash`, затем один раз `claude` для входа.

- К каждому сообщению автоматически прикладываются открытый файл, строка, выделение, ошибки компилятора и
  команды сборки/запуска проекта с нужным JDK.
- Режимы (Tab в окне Claude):
  - **Code** (по умолчанию) — Claude сам пишет код и меняет файлы проекта; правки сразу появляются в редакторе,
    изменённые строки отмечены зелёной чертой в гуттере, **Ctrl+Z** в файле откатывает правку. Может
    компилировать и запускать Java (`javac`, `java`), `ls`, `mkdir`, `git status/diff` и т. п.;
  - **Ask** — только читает проект и объясняет;
  - **Full** — любые команды терминала и интернет, включается с подтверждением.
- **Alt+Enter** на ошибке → «Ask Claude: explain this error»; меню **Code** → Explain Code / Find Bugs with Claude.
- **⟲ Sessions** — продолжить разговор, начатый в Claude Code в этой папке (ответвляется, исходный не трогается).
- **Alt+Shift+A** — полноэкранный Claude Code в проекте; после выхода IDE перечитывает изменённые файлы.

## Основные клавиши (как в IntelliJ)

| Действие | Клавиши |
|---|---|
| Автодополнение | Ctrl+Space (и автоматически при наборе / после `.`) |
| Quick fix / интенции | Alt+Enter |
| Generate (конструктор, геттеры/сеттеры, toString, equals/hashCode) | Alt+Insert |
| Live templates: `psvm`, `sout`, `fori`, `iter`, `ifn`, `try`, `scan` … | набрать + Tab |
| Postfix: `expr.var`, `.sout`, `.for`, `.fori`, `.if`, `.nn`, `.return` … | набрать + Tab |
| Запуск / выбрать что запустить / стоп / перезапуск | Shift+F10 или F5 / Alt+Shift+F10 или F6 / Ctrl+F2 / Ctrl+F5 |
| Сборка | Ctrl+F9 или F9 |
| Перейти к классу/файлу, недавние, структура файла | Ctrl+N, Ctrl+E, Ctrl+F12 |
| К объявлению, назад/вперёд | Ctrl+B или Ctrl+клик, Ctrl+Alt+←/→ |
| Найти / заменить / в файлах / использования | Ctrl+F, Ctrl+R, Alt+Shift+F, Alt+F7 |
| Rename | Shift+F6 |
| Reformat, Optimize imports, Surround with | Ctrl+Alt+L, Ctrl+Alt+O, Ctrl+Alt+T |
| Комментарий, дублировать, удалить строку, перенести строку | Ctrl+/, Ctrl+D, Ctrl+Y, Alt+Shift+↑/↓ |
| Undo / Redo | Ctrl+Z / Alt+Shift+Z |
| Окна: Project, Run, Problems, Terminal | Alt+1, Alt+4, Alt+6, Alt+F12 или Alt+T |
| Claude: чат / полноэкранный Claude Code | Alt+A / Alt+Shift+A |
| Меню | F10 или Alt+F/E/V/N/C/B/U/H |
| Вернуться в редактор / скрыть окно | Esc / Shift+Esc |
| Сохранить всё / выход | Ctrl+S / Ctrl+Q |

Полный список — **Help → Keymap Reference** (F1).

Подсказки по терминалу: если эмулятор перехватывает F10/Shift+F10/F1 (GNOME Terminal), используйте
F5/Alt+F или отключите эти сочетания в его настройках. Выделять текст мышью для системного буфера
можно с зажатым Shift.

## Как это устроено

- `tidea/app.py`, `tidea/actions.py` — интерфейс и действия IDE;
- `tidea/java/IdeaHelper.java` — фоновый Java-процесс: компиляция и диагностика через `javax.tools`,
  reflection для автодополнения по JDK и jar-библиотекам (компилируется сам в `~/.cache/terminal-idea`);
- `tidea/codeinsight.py` — разрешение типов, автодополнение, переход к объявлению;
- `tidea/codegen.py` — шаблоны, Generate, импорты, форматирование;
- `tidea/terminal.py` — встроенный терминал (pty).

Ошибки самой IDE пишутся в `~/.cache/terminal-idea/error.log`.

Ограничения: нет отладчика и интеграции с Maven/Gradle-зависимостями (кладите jar-файлы в `lib/`);
Rename для полей/методов работает в пределах файла, для классов — по всему проекту.
