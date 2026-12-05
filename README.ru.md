# Terminal IDEA

[English](README.md) · **Русский**

![Terminal IDEA: автодополнение и запуск программы на Java](docs/demo.svg)

IDE для **Java, Kotlin, C, C++, Python, Rust, Go, JavaScript, TypeScript и ассемблера** в терминале Linux, macOS и Windows
с логикой и раскладкой в стиле IntelliJ IDEA: дерево проекта, вкладки, темы (Darcula, IntelliJ Light, High Contrast),
анализ ошибок «на лету», автодополнение, подсказки параметров в коде, quick fixes и рефакторинги (Alt+Enter),
отладчик, покрытие кода, Git с разрешением конфликтов, тесты, запуск/сборка, встроенный терминал, Claude Code и OpenCode.
Интерфейс на русском или английском. Python 3 без сторонних библиотек, собственный слой вывода (без curses).

## macOS

Готовая сборка — `TerminalIDEA-macos-arm64.zip` (Apple silicon) или `TerminalIDEA-macos-x64.zip` (Intel) на странице релизов: распакуйте и запустите
`xattr -dr com.apple.quarantine tidea && ./tidea/tidea` (приложение не подписано Apple). Нужен JDK 17+ (`brew install openjdk`).
Либо через Homebrew:

```sh
brew tap booperflow/terminal-idea https://github.com/BooperFlow/terminal-idea
brew install terminal-idea
tidea
```

Формула ставит `python@3.13` и `openjdk`; компиляторы и инструменты (clang, rustc, go, node, kotlinc, git) берутся
из системы. Отладка C/C++/Rust на macOS требует gdb (lldb пока не поддерживается).

## Windows через Scoop или winget

```powershell
scoop bucket add terminal-idea https://github.com/BooperFlow/terminal-idea
scoop install terminal-idea
```

Манифесты winget лежат в `packaging/winget/<версия>/`: `winget install --manifest packaging\winget\<версия>`
(нужно включить `winget settings --enable LocalManifestFiles`).

## Windows

Скачайте `TerminalIDEA-Setup-x64.exe` со страницы
[Releases](https://github.com/BooperFlow/terminal-idea/releases/latest) (установка для текущего пользователя,
без прав администратора) или переносную `TerminalIDEA-windows-x64.zip`. Запускайте в **Windows Terminal**
(`tidea` в PowerShell, или ярлык в меню «Пуск»). Нужен JDK 17+ (`winget install EclipseAdoptium.Temurin.25.JDK`);
для C/C++ — `winget install BrechtSanders.WinLibs.POSIX.UCRT` (gcc, g++, gdb), для Rust — `winget install Rustlang.Rustup`.
Обычно ставить их вручную не нужно: **установщик спрашивает, какие языки вы хотите использовать, и сам их скачивает**
(добавить позже — запустить установку ещё раз или `tidea --install-languages python,go`).
Обновления IDE скачиваются из релизов и ставятся сами (настройка в File → Settings).

## Установка (Debian / Ubuntu) — рекомендуется

```sh
wget https://github.com/BooperFlow/terminal-idea/releases/latest/download/terminal-idea_all.deb
sudo apt install ./terminal-idea_all.deb
tidea                       # или «Terminal IDEA» в меню приложений
```

Java, Python, C, C++ и ассемблер работают сразу. Остальные языки: `tidea --install-languages rust,go,javascript,kotlin`.

Пакет весит ~100 КБ: в нём только сама IDE. Всё остальное — системные пакеты, которые обновляет
`sudo apt upgrade`: `python3`, `openjdk-25-jdk-headless` (компилятор и анализ кода),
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
Новый AppImage скачивается рядом с текущим, сверяется с `SHA256SUMS` из релиза и заменяет файл; запускается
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
- Lombok: если его jar есть в classpath, он работает при анализе, сборке и тестах, а автодополнение знает
  сгенерированные методы (`@Data`, `@Getter`, `@Builder`, `@Slf4j`…); другие обработчики аннотаций IDE не запускает;
- сборка: `out/production/<имя>` (как в IntelliJ), ресурсы из `src/main/resources`;
- настройки: `.tidea/project.json` (конфигурации запуска), `.tidea/workspace.json` (открытые вкладки).

## Karel (Stanford)

**Run → Run Karel in IDE (Ctrl+Alt+K)** запускает программу без окна и записывает каждую команду: в окне
**Karel** видно поле с роботом и бипперами, ←/→ — шаги, Space — проигрывание, +/- — скорость, g — целевой мир.
Точки останова при этом работают.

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

Java, C, C++, Python, Rust: подсветка, отступы и комментарии по правилам языка, ошибки на лету (javac; gcc/g++;
Python — синтаксис и pyflakes), подсказки (Java — по типам; Python — jedi; C/C++ — по словам, ключевым словам и
стандартной библиотеке), переход к объявлению, шаблоны (`main`, `fori`, `cout`, `pf`, `ifm`…), запуск по F5.
C/C++: файл с `main()` собирается вместе с остальными `.c/.cpp` из той же папки (`-g -O0 -Wall -Wextra`,
стандарт и флаги — в настройках), бинарник в `out/build/`. Python запускается системным `python3`
(или выбранным интерпретатором) из папки скрипта.

**Rust**: внутри пакета с `Cargo.toml` — `cargo build/run/test` (ошибки на лету через `cargo check` по
несохранённому тексту), одиночный файл — `rustc -g`. Отладка через gdb (rust-gdb, если есть), форматирование —
rustfmt (Ctrl+Alt+L), тесты `#[test]` — значок ▶ в гуттере. Установка: `sudo apt install rustc cargo` или rustup.

**Языковые серверы (LSP)**: если установлены clangd (C/C++), pylsp или pyright (Python), rust-analyzer (Rust)
или jdtls (Java), IDE использует их для дополнения, перехода к объявлению, поиска использований, переименования
по всему проекту, документации (Ctrl+Q), подсказки параметров (Ctrl+P) и ошибок. Без них работают встроенные
средства. Установить сервер для языка открытого файла: **Code → Install Language Server…**
Для C/C++, Rust, Go, JavaScript, TypeScript и Kotlin сервер даёт и структуру файла (Ctrl+F12), и символы в «Искать везде».

**Сборка и тесты**: Maven, Gradle, CMake и Makefile определяются сами (Ctrl+F9 собирает ими, classpath Maven/Gradle
подхватывается). **Ctrl+Alt+R** запускает тесты — JUnit 5 (console launcher в `lib/` или через Maven/Gradle),
pytest, CTest, `cargo test`; результаты — в окне **Tests** (Alt+8) зелёным/красным деревом, Enter — к тесту.

Язык проекта IDE определяет сама по файлам; если в папке несколько языков — спрашивает при открытии.
В окне **Open Project** язык можно выбрать заранее, а сменить — в **File → Settings… (Ctrl+Alt+S)**: там же
стандарты C/C++, флаги компилятора, интерпретатор Python, Java SDK, preview-возможности и режим обновлений.

## Go, JavaScript, TypeScript, Kotlin

* **Go** — `go build` (с отладочной информацией), запуск, отладка через gdb, `go test` с деревом результатов,
  `gofmt`, проверка синтаксиса на лету; gopls, если установлен (`sudo apt install golang-go gopls`).
* **JavaScript** — запуск в Node.js, проверка синтаксиса (`node --check`), тесты `node --test`.
* **TypeScript** — Node.js 22.6+ запускает `.ts` напрямую, иначе компиляция через `tsc`;
  typescript-language-server, если установлен.
* **Kotlin** — `kotlinc` → jar и запуск на Java; kotlin-language-server, если установлен.
* Шаблоны новых проектов, подсветка, структура файла, переход к объявлению, автодополнение.

## Ассемблер

* **NASM** (`.asm`, `.nasm`) и **GNU as** (`.s`, `.S`): подсветка, ошибки на лету, автодополнение инструкций и регистров, метки в структуре файла.
* **F5** собирает и запускает программу с меткой `main` или `_start`, вместе с другими файлами папки; `bits 32` — 32-битная.
* **Shift+F9** — отладка по строкам: в окне **Debug** видны регистры, F2 меняет значение, в выражениях можно писать `rax + 1`.
* **Ctrl+Alt+L** выравнивает код по столбцам (машинный код не меняется), **Ctrl+Alt+M** выносит выделенные строки в процедуру.
* Установка: в Debian и Ubuntu всё ставится вместе с IDE, в Windows — галочка в установщике или `tidea --install-languages asm`.

## Рефакторинги и подсказки

* **Alt+Enter** — исправления IDE и языкового сервера (clangd, rust-analyzer, jdtls, pyright, gopls…), включая
  их рефакторинги. **Ctrl+Alt+Shift+T** — меню «Рефакторинг».
* **Ctrl+Alt+V** выделить переменную, **Ctrl+Alt+M** выделить метод (параметры и результат определяются сами),
  **Ctrl+Alt+N** встроить переменную, **Ctrl+F6** изменить сигнатуру (вызовы во всём проекте), **Shift+F6** переименовать.
* Серые подсказки имён параметров у литералов (`add(left: 3, right: 4)`) и типов от языкового сервера.
* **Alt+Shift+N** — поиск везде (классы, файлы, символы, действия; Tab переключает), **Ctrl+Shift+A** — действия,
  **Alt+Shift+E** — недавние места, **F11 / Ctrl+F11 / Shift+F11** — закладки.
* **Alt+Shift+F / Alt+Shift+R** — найти / заменить в файлах (регулярные выражения, предпросмотр, «заменить всё»).
* Направляющие отступов, цветные скобки, закреплённые заголовки блоков, перенос строк (**Alt+Shift+W**),
  выделение столбцом (**Alt+перетаскивание**), просмотр Markdown (**Alt+Shift+M**), меню по правому клику,
  документация при наведении мыши.
* Автосохранение (через 15 с бездействия и при потере фокуса терминалом) и восстановление несохранённого после сбоя.
* Подсветка JSON, YAML, TOML, INI, CSS/SCSS, HTML и XML.

## Буфер обмена по SSH

Если IDE запущена на сервере, копирование попадает в буфер обмена вашего компьютера, когда терминал поддерживает OSC 52 (kitty, WezTerm,
Windows Terminal, iTerm2 — с разрешением в настройках). Внутри tmux нужна версия 3.2 или новее. Вставка — сочетанием самого терминала (Ctrl+Shift+V).

## Сохранение файлов

* Кодировка (UTF-8, windows-1251…), BOM и переводы строк сохраняются такими, какими были; сменить — **File → File Encoding…**
* Если файл с вашими правками изменила другая программа, автосохранение его не трогает, а **Ctrl+S** спрашивает: показать
  разницу, оставить свои правки или взять версию с диска. Обе версии остаются в локальной истории.

## Режим Vim

**View → Vim Mode**. Движения, операторы `d c y > < = gu gU gc` с текстовыми объектами (`ciw`, `di(`, `dap`, `cit`), счётчики, `v V Ctrl+V`,
регистры, метки, макросы `q @`, повтор `.`, поиск `/ ? * n`, команды `:w :q :wq :e :s :%s :noh` и другие — список по **:help**.
Буквы работают и в русской раскладке; меню, F-клавиши и сочетания с Alt и Ctrl остаются от IDE.

## Покрытие и тесты

* **Run → Run with Coverage**: Java (через JDI, без агентов), Python (свой трассировщик), C/C++ (`gcc --coverage` + gcov),
  Rust (`-C instrument-coverage` + llvm-cov: `rustup component add llvm-tools`). Зелёные и красные полосы
  у номеров строк и окно **Coverage** с процентами по файлам. pytest — с покрытием (C в окне Tests).
* В окне **Tests**: **F** перезапускает только упавшие, **H** — история запусков, **c** — спросить Claude, почему тест упал.

## Отладчик

Java, Kotlin, Python, C/C++/Rust (gdb, или lldb-dap где gdb нет), Go (Delve, если установлен `dlv`, иначе gdb),
JavaScript и TypeScript (инспектор Node.js).

**Shift+F9** — отладка текущего файла, а если курсор внутри теста — этого теста (в окне Tests — клавиша **D**) (Java — JDI, C/C++/Rust — gdb, Python — встроенный отладчик на bdb).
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
- После ответа, в котором Claude менял файлы, IDE предлагает **Review**: дифф каждого файла, Keep / Revert
  (или Revert All). Прежние версии остаются в локальной истории. Окно чата прокручивается колесом мыши и PgUp/PgDn.

### OpenCode

**File → Settings → AI assistant** (последний пункт): Claude Code, OpenCode или оба сразу. OpenCode умеет в IDE всё то же самое
и использует модель, подключённую в нём самом. Нужна версия 2.3 или новее:
`curl -fsSL https://opencode.ai/install | bash`, затем один раз `opencode`, чтобы подключить модель.

Если выбраны оба, у каждого своё окно, а Alt+A, Alt+I, сообщения коммитов и «Спросить…» обращаются к тому, которым вы пользовались последним.
В режимах Ask и Code внешние инструменты (MCP), субагенты и файлы вне проекта для OpenCode закрыты.

## Инструменты

* **Ctrl+K** — окно коммита: файлы с флажками, изменения выбранного файла, сообщение; Alt+P — коммит и push,
  Ctrl+G — сообщение от Claude, Alt+R — Claude проверяет изменения перед коммитом.
* **Run → Input/Output Tests** (Ctrl+Alt+F10) — проверка программы на примерах: вход `NN.in`, ожидаемый ответ `NN.out`,
  ✓/✗ и сравнение вывода.
* **Run → Profile** — профилировщик (Python, Java, C/C++/Rust через perf). **Run → Exception Breakpoints / Field Watchpoints**,
  F2 в окне Debug меняет значение переменной.
* Иерархии: **Ctrl+H** (или Alt+Shift+T) — классы, **Ctrl+Alt+H** (или Alt+Shift+C) — кто вызывает; **Ctrl+Alt+B** — реализации,
  **Ctrl+U** — метод родителя; ↑/↓ у переопределённых методов.
* **Edit → Compare with File / Clipboard**, **Edit → Macros** (Alt+Shift+O запись, Alt+Shift+I воспроизведение),
  **File → Live Templates** (свои шаблоны), **File → Import Theme** (IntelliJ .icls, VS Code .json), **File → Recent Changes**.

* **HTTP-клиент**: файлы `.http` — `GET https://…`, заголовки, тело; ▶ у строки запроса или F5, ответ в окне HTTP,
  переменные `{{host}}` из `http-client.env.json`.
* **Дерево проекта** показывает цвета Git и следует за редактором; Ctrl+C, Ctrl+X, Ctrl+V копируют и перемещают файлы, пакеты и импорты исправляются сами.
* **Клонирование** репозитория: C на стартовом экране или Файл → Клонировать репозиторий…
* **`.editorconfig`** поддерживается; без него отступ такой же, как в остальном файле.
* **Доверие**: чужой проект со сборщиком сначала открывается только для просмотра, IDE спросит, доверяете ли вы ему.
* **Базы данных**: SQLite, PostgreSQL (через `psql`), MySQL и MariaDB (через `mysql`), окно Database со списком таблиц; в `.sql` F5 выполняет запрос под курсором.
* **Build → Maven / Gradle Tasks** и **Add Library from Maven Central** (в pom.xml, build.gradle или проверенный jar в lib/).
* **File → Open Remote Project (SSH)**: папка монтируется через sshfs; сборка, тесты, запуск и терминал и отладчик — на сервере (нужен вход без пароля).
* **File → Run in Container…** — сборка, запуск, отладка, тесты и терминал в контейнере Docker или Podman (Linux, macOS): dev-контейнер
  (`devcontainer.json`: image, Dockerfile, переменные, порты, `postCreateCommand`, Docker Compose; без features), `Dockerfile` проекта
  или любой образ. Для отладки C, C++, Rust, Go и ассемблера в контейнере нужен gdb: IDE предложит его установить. Java компилирует сама IDE: версия в Project SDK не должна
  быть новее, чем в контейнере.
* **Git → Pull Requests**: список, описание и комментарии, изменения с комментариями к строкам, checkout, approve (нужен `gh`).
* **Git → Log of All Branches**: граф коммитов; cherry-pick, revert, checkout, новая ветка.
* **Alt+7** — окно структуры файла; **Alt+Shift+X** — без отвлечений; **Alt+Shift+P** — презентация.
* Картинки (png, jpg, gif, svg) открываются прямо в терминалах kitty, Ghostty, WezTerm и iTerm2.
* **File → Export / Import Settings**, **Settings Repository** — синхронизация настроек через git.
* **Плагины** на Python в `~/.config/terminal-idea/plugins/*.py`: функция `register(ide)` добавляет команды
  (`ide.add_action`), обработчики событий (`ide.on('save', …)`) и окна (`ide.add_tool_window`); пример — File → Plugins….

## Git и локальная история

* Подсказки Claude при наборе (серый текст, Tab принимает) — выключены по умолчанию, включаются в настройках.
* Code → **Fix All Problems with Claude**, **Generate Tests with Claude**.
* Конфликты слияния: окно в три колонки (ваша версия / результат / их версия), ←/→ выбирают сторону, b — обе.
* Коммит отдельных изменений файла (**h** в окне Git или «Select changes» в диалоге коммита).
* **Git → Interactive Rebase…**: порядок коммитов, новое сообщение, слияние (squash/fixup), удаление; при конфликте — продолжить,
  пропустить или прервать.
* Stash / unstash, действия с ветками: checkout, сравнение с текущей, merge, rebase, удаление.
* **Ctrl+G** в диалоге коммита — Claude пишет сообщение коммита по изменениям.
* **Alt+I** — Claude переписывает выделенный код по описанию, изменения показываются для проверки.


Изменённые строки отмечены в гуттере (зелёным — новые, синим — изменённые, ▔ — удалённые). Окно **Git** (Alt+9):
список изменений, Space — отметить, Enter — дифф, **Ctrl+K** — коммит (или «Commit and Push», «Amend»),
**Alt+Shift+K** — push, **Ctrl+T** — pull, ветки, история файла и проекта, **Git → Annotate** (blame),
откат файла. **File → Local History** (Alt+Shift+H): снимки при каждом сохранении, перед откатом и правками
Claude, с диффом и возвратом к любой версии.

## Редактор

Несколько кареток (**Alt+J** — следующее вхождение, **Alt+Shift+клик** — ещё каретка), сворачивание блоков
(**Alt+-/Alt+=**, все — с Shift, или ▾/▸ в гуттере), разделение редактора (**Ctrl+Alt+\\**, переключение **Alt+\\**),
перестановка вкладок (перетаскивание мышью или Alt+Shift+←/→), документация **Ctrl+Q** и параметры **Ctrl+P**.
Темы и раскладка клавиш — в **File → Settings… / File → Keymap…** (`keymap.json` в папке настроек).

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
| Окна: Project (или « в заголовке, » вверху слева), Run, Problems, Terminal | Alt+1, Alt+4, Alt+6, Alt+F12 или Alt+T |
| Claude: чат / полноэкранный Claude Code | Alt+A / Alt+Shift+A |
| Меню | F10 или Alt+F/E/V/N/C/B/U/H |
| Вернуться в редактор / скрыть окно | Esc / Shift+Esc |
| Сохранить всё / выход | Ctrl+S / Ctrl+Q |

Полный список — **Help → Keymap Reference** (F1).

Подсказки по терминалу: если эмулятор перехватывает F10/Shift+F10/F1 (GNOME Terminal), используйте
F5/Alt+F или отключите эти сочетания в его настройках. Выделять текст мышью для системного буфера
можно с зажатым Shift.

## Как это устроено

- `tidea/app.py` — окно, отрисовка и клавиши; действия разделены по темам: `actions.py` (проекты, файлы, меню), `editing.py`, `fixes.py`,
  `running.py`, `panels.py`, `vcs.py`, `assistant.py`;
- `tidea/textfile.py` — чтение и запись файлов (кодировки, переводы строк); `tidea/overlays.py` — фоновая работа, чтобы набор не тормозил;
- `tidea/java/IdeaHelper.java` — фоновый Java-процесс: компиляция и диагностика через `javax.tools`,
  reflection для автодополнения по JDK и jar-библиотекам (компилируется сам в `~/.cache/terminal-idea`);
- `tidea/codeinsight.py` — разрешение типов, автодополнение, переход к объявлению;
- `tidea/codegen.py` — шаблоны, Generate, импорты, форматирование;
- `tidea/terminal.py` — встроенный терминал (pty); `tidea/lsp.py`, `servers.py` — языковые серверы; `containers.py` — контейнеры.

Тесты — `python3 tests/run_tests.py`, картинки для README — `python3 packaging/screenshots.py`.

Ошибки самой IDE пишутся в `~/.cache/terminal-idea/error.log`.

Ограничения: без языкового сервера Rename для полей и методов работает в пределах файла, для классов — по всему проекту.
