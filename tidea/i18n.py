"""User interface language: English or Russian (Settings > Interface language; 'auto' follows the system locale)."""
import os
import re
from functools import lru_cache

_lang = None

RU = {
    # menu bar
    'File': 'Файл', 'Edit': 'Правка', 'View': 'Вид', 'Navigate': 'Переход', 'Code': 'Код', 'Build': 'Сборка',
    'Run': 'Запуск', 'Git': 'Git', 'Help': 'Справка',
    # File
    'New Project…': 'Новый проект…', 'New Java Class…': 'Новый класс Java…', 'New File…': 'Новый файл…',
    'New Package / Directory…': 'Новый пакет / папка…', 'Open Project…': 'Открыть проект…', 'Recent Projects…': 'Недавние проекты…',
    'Settings…': 'Настройки…', 'Local History…': 'Локальная история…', 'Autosave: on': 'Автосохранение: вкл',
    'Autosave: off': 'Автосохранение: выкл', 'Keymap…': 'Сочетания клавиш…', 'Project SDK (Java version)…': 'SDK проекта (версия Java)…',
    'Save All': 'Сохранить всё', 'Reload from Disk': 'Перечитать с диска', 'Move Tab Left': 'Вкладку влево',
    'Move Tab Right': 'Вкладку вправо', 'Close Tab': 'Закрыть вкладку', 'Exit': 'Выход',
    'Run in Container…': 'Запуск в контейнере…', 'Install Language Server…': 'Установить языковой сервер…',
    'This computer': 'Этот компьютер', 'Dev container': 'Dev-контейнер', 'Image': 'Образ', 'Another image…': 'Другой образ…',
    'Recent Changes…': 'Недавние изменения…', 'Live Templates…': 'Шаблоны кода…', 'Import Theme…': 'Импорт темы…', 'Pin Tab': 'Закрепить вкладку',
    'Compare with File…': 'Сравнить с файлом…', 'Compare with Clipboard': 'Сравнить с буфером обмена', 'Macros…': 'Макросы…',
    'Implementation(s)': 'Реализации', 'Super Method': 'Метод родителя', 'Type Hierarchy': 'Иерархия типов', 'Call Hierarchy': 'Иерархия вызовов',
    '✦ Attach Selection to Claude Chat': '✦ Добавить выделенное в чат Claude', 'Input/Output Tests…': 'Тесты ввода и вывода…', 'Profile': 'Профилировать', 'Profile a Running Program…': 'Профилировать работающую программу…',
    'Exception Breakpoints…': 'Остановка на исключениях…', 'Field Watchpoints (Java)…': 'Наблюдение за полями (Java)…', 'Set Value…': 'Изменить значение…',
    'Remotes…': 'Удалённые репозитории…', 'Name and E-mail for Commits…': 'Имя и почта для коммитов…', 'Tips…': 'Советы…',
    'Interactive Tour': 'Интерактивный тур', 'Terminal Check': 'Проверка терминала', 'Debug Test at Caret': 'Отладить тест под курсором',
    # Edit
    'Undo': 'Отменить', 'Redo': 'Повторить', 'Cut': 'Вырезать', 'Copy': 'Копировать', 'Paste': 'Вставить',
    'Select All': 'Выделить всё', 'Find…': 'Найти…', 'Replace…': 'Заменить…', 'Find Next': 'Найти далее',
    'Find Previous': 'Найти предыдущее', 'Find in Files…': 'Найти в файлах…', 'Replace in Path…': 'Заменить в файлах…',
    'Duplicate Line': 'Дублировать строку', 'Delete Line': 'Удалить строку', 'Move Line Up': 'Строку вверх',
    'Move Line Down': 'Строку вниз', 'Extend Selection': 'Расширить выделение',
    # View
    'Split Editor Right': 'Разделить редактор', 'Unsplit Editor': 'Убрать разделение', 'Switch Editor Pane': 'Другая половина редактора',
    'Soft-Wrap Lines': 'Перенос длинных строк', 'Inlay Hints': 'Подсказки в коде', 'Indent Guides': 'Направляющие отступов',
    'Rainbow Brackets': 'Цветные скобки', 'Sticky Lines': 'Закреплённые заголовки', 'Markdown Preview': 'Просмотр Markdown',
    'Project': 'Проект', 'Problems': 'Проблемы', 'Find': 'Поиск', 'TODO': 'TODO', 'Terminal': 'Терминал', 'Debug': 'Отладка',
    'Claude': 'Claude', 'Tests': 'Тесты', 'Coverage': 'Покрытие', 'Karel': 'Karel',
    'Hide Active Tool Window': 'Скрыть панель', 'Wider Project View': 'Шире дерево проекта',
    'Narrower Project View': 'Уже дерево проекта', 'Taller Tool Window': 'Выше нижнюю панель', 'Shorter Tool Window': 'Ниже нижнюю панель',
    # Navigate
    'Class / File…': 'Класс / файл…', 'Search Everywhere…': 'Искать везде…', 'Find Action…': 'Найти действие…',
    'File…': 'Файл…', 'Symbol…': 'Символ…', 'Recent Locations…': 'Недавние места…', 'Recent Files…': 'Недавние файлы…',
    'File Structure…': 'Структура файла…', 'Line:Column…': 'Строка:столбец…', 'Declaration': 'Объявление',
    'Back': 'Назад', 'Forward': 'Вперёд', 'Next Error': 'Следующая ошибка', 'Previous Error': 'Предыдущая ошибка',
    'Next Tab': 'Следующая вкладка', 'Previous Tab': 'Предыдущая вкладка', 'Select in Project View': 'Показать в дереве проекта',
    'Toggle Bookmark': 'Закладка', 'Bookmark with Mnemonic…': 'Закладка с меткой…', 'Show Bookmarks…': 'Все закладки…',
    # Code
    'Completion': 'Автодополнение', 'Show Intention Actions': 'Показать исправления', 'Generate…': 'Сгенерировать…',
    'Surround With…': 'Обернуть в…', 'Insert Live Template…': 'Вставить шаблон…', 'Reformat Code': 'Форматировать код',
    'Optimize Imports': 'Оптимизировать импорты', 'Comment with Line Comment': 'Закомментировать строку', 'Rename…': 'Переименовать…',
    'Find Usages': 'Найти использования', 'Quick Documentation': 'Быстрая документация', 'Parameter Info': 'Параметры функции',
    'Refactor This…': 'Рефакторинг…', 'Extract Variable…': 'Выделить переменную…', 'Extract Method…': 'Выделить метод…',
    'Inline Variable': 'Встроить переменную', 'Change Signature…': 'Изменить сигнатуру…', 'Collapse Block': 'Свернуть блок',
    'Expand Block': 'Развернуть блок', 'Collapse All': 'Свернуть всё', 'Expand All': 'Развернуть всё',
    'Add Caret at Next Occurrence': 'Курсор на следующее вхождение', 'Unselect Occurrence': 'Снять последнее вхождение',
    'Select All Occurrences': 'Выделить все вхождения', 'Ask Claude…': 'Спросить Claude…', '✦ Edit with Claude…': '✦ Изменить с Claude…',
    'Explain Code with Claude': 'Объяснить код (Claude)', 'Find Bugs with Claude': 'Найти ошибки (Claude)',
    'Continue a Claude Code Conversation…': 'Продолжить разговор Claude Code…', "Review Claude's Changes…": 'Проверить правки Claude…',
    'Claude Code (full screen)': 'Claude Code (весь экран)',
    # Build / Run
    'Build Project': 'Собрать проект', 'Rebuild Project': 'Пересобрать проект', 'Clean (delete out/)': 'Очистить (удалить out/)',
    'Run…': 'Запустить…', 'Run with Coverage': 'Запуск с покрытием', 'Run Karel in IDE': 'Запустить Karel в IDE',
    'Run Tests': 'Запустить тесты', 'Rerun Failed Tests': 'Перезапустить упавшие тесты', 'Attach to Process…': 'Подключиться к процессу…',
    'Replace Code While Debugging': 'Заменить код во время отладки', 'Add Folder to the Window…': 'Добавить папку в окно…', 'Make It the Main Folder': 'Сделать основной',
    'Remove from the Window': 'Убрать из окна', 'Run Cell': 'Запустить ячейку', 'Run Cell and Go On': 'Запустить ячейку и перейти дальше',
    'Run All Cells': 'Запустить все ячейки', 'New Cell': 'Новая ячейка', 'Show Result': 'Показать результат', 'Clear Results': 'Очистить результаты',
    'Follow the End of File (tail -f)': 'Показывать конец файла (tail -f)', 'Stop Following the End of File': 'Не показывать конец файла',
    'Restart Frame': 'Начать функцию заново', 'Smart Step Into': 'Умный шаг с заходом', 'Next Debugged Program': 'Следующая отлаживаемая программа', 'Watch Memory…': 'Наблюдение за памятью…', 'Step Back': 'Шаг назад', 'Step Back Into': 'Шаг назад с заходом',
    'Step Back Out': 'Назад к вызову', 'Continue Backwards': 'Продолжить назад', 'Record from Here': 'Записывать отсюда',
    'Debug with Recording (rr)': 'Отладка с записью (rr)',
    'Filter Lines…': 'Фильтр строк…', 'Show a JSON Log as a Table': 'Показать лог JSON таблицей', 'Show the Log as Text': 'Показать лог текстом', 'Errors over Time…': 'Ошибки по времени…', 'Show All Lines': 'Показать все строки', 'Containers': 'Контейнеры', 'Notebook Variables': 'Переменные блокнота', 'Clear AI Review Marks': 'Убрать пометки ИИ-проверки', 'AI Assistants…': 'ИИ-помощники…', 'AI Effort…': 'Усилия ИИ…', 'Spelling: On': 'Орфография: вкл.', 'Spelling: Off': 'Орфография: выкл.', 'Detach (Keep Running)': 'Отключиться (IDE продолжит работу)', 'Share Session…': 'Открыть сессию другому…', 'Guests May Type': 'Гости могут печатать', 'Guests Only Watch': 'Гости только смотрят', 'Java Threads and Memory…': 'Потоки и память Java…', 'Next Terminal Tab': 'Следующий терминал',
    'Restart Python': 'Перезапустить Python', 'Export to HTML': 'Сохранить как HTML', 'Notebook Kernel…': 'Ядро блокнота…', 'Restart Kernel': 'Перезапустить ядро', 'Run Tests on Save': 'Запускать тесты при сохранении',
    'Stop Running Tests on Save': 'Не запускать тесты при сохранении', 'Run Tests with Coverage': 'Тесты с покрытием',
    'Test History…': 'История тестов…', 'Debug…': 'Отладить…', 'Rerun': 'Перезапустить', 'Stop': 'Остановить',
    'Resume Program': 'Продолжить', 'Pause Program': 'Приостановить', 'Step Over': 'Шаг с обходом', 'Step Into': 'Шаг с заходом',
    'Step Out': 'Шаг с выходом', 'Run to Cursor': 'До курсора', 'Evaluate Expression…': 'Вычислить выражение…',
    'Toggle Breakpoint': 'Точка остановки', 'Breakpoint Condition…': 'Свойства точки остановки…', 'View Breakpoints…': 'Все точки остановки…',
    'Breakpoint Properties…': 'Свойства точки остановки…', 'Mute Breakpoints': 'Отключить все точки остановки',
    'Edit Configurations…': 'Конфигурации запуска…',
    # Git
    'Commit…': 'Коммит…', 'Push': 'Отправить (push)', 'Update Project (Pull)': 'Обновить проект (pull)', 'Branches…': 'Ветки…',
    'Stash Changes…': 'Спрятать изменения (stash)…', 'Unstash Changes…': 'Вернуть спрятанное…', 'Resolve Conflicts…': 'Разрешить конфликты…',
    'Select Changes to Commit…': 'Выбрать изменения для коммита…', 'Show Diff of Current File': 'Изменения текущего файла',
    'Rollback Current File…': 'Откатить текущий файл…', 'Show History of Current File': 'История текущего файла',
    'Show Project History': 'История проекта', 'Annotate with Git Blame': 'Авторы строк (blame)', 'Git Window': 'Окно Git',
    'Init Repository': 'Создать репозиторий', 'Interactive Rebase…': 'Интерактивный rebase…', 'Worktrees…': 'Рабочие папки веток (worktree)…',
    'Find the Commit with the Mistake (Bisect)…': 'Найти коммит с ошибкой (bisect)…',
    'File Encoding…': 'Кодировка файла…', 'Vim Mode': 'Режим Vim',
    'Show Difference': 'Показать разницу', 'Keep My Edits': 'Оставить мои правки', 'Load from Disk': 'Взять с диска',
    'Skip Commit': 'Пропустить коммит', '⚠ changed on disk': '⚠ изменён на диске', 'Rewrite': 'Переписать', 'Continue': 'Продолжить', 'Abort': 'Прервать', 'Resolve Conflicts': 'Разрешить конфликты',
    'File changed on disk': 'Файл изменён на диске', 'Rebase in progress': 'Rebase не завершён',
    # Help
    'Keymap Reference': 'Справочник клавиш', 'Live Templates': 'Шаблоны кода', 'Check for Updates…': 'Проверить обновления…',
    'Updates: ask before installing': 'Обновления: спрашивать', 'Updates: install automatically': 'Обновления: автоматически',
    'Updates: do not check': 'Обновления: не проверять', 'About': 'О программе', 'Interface language…': 'Язык интерфейса…',
    # tool windows, toolbar, status bar
    'Current File': 'Текущий файл', 'Rerun ': 'Перезапуск ', 'Clear': 'Очистить', 'Breakpoints': 'Точки остановки',
    'Mode': 'Режим', 'Sessions': 'Сеансы', 'New': 'Новый', 'Full screen': 'Весь экран', 'Commit': 'Коммит', 'Pull': 'Pull',
    'Frames': 'Кадры', 'Variables': 'Переменные', 'Console': 'Консоль', 'Hide': 'Скрыть',
    'Show Context Actions': 'Показать действия', 'Go to Declaration': 'Перейти к объявлению', 'Refactor…': 'Рефакторинг…',
    'Comment Line': 'Закомментировать', 'Toggle Bookmark ': 'Закладка', '✦ Ask Claude': '✦ Спросить Claude',
    'Git: Annotate (Blame)': 'Git: авторы строк', 'Git: Show Diff': 'Git: изменения', 'Open': 'Открыть', 'Delete…': 'Удалить…',
    'Copy Path': 'Копировать путь', 'Copy Relative Path': 'Копировать относительный путь', 'Find in Path…': 'Найти в файлах…',
    'Open in Terminal': 'Открыть в терминале', 'Git: Show History': 'Git: история', 'New Directory…': 'Новая папка…',
    'Close': 'Закрыть', 'Close Others': 'Закрыть другие', 'Close All': 'Закрыть все', 'Split Right': 'Разделить вправо',
    'Toggle Soft Wrap': 'Перенос строк', 'Toggle Inlay Hints': 'Подсказки в коде', 'Toggle Indent Guides': 'Направляющие отступов',
    'Toggle Rainbow Brackets': 'Цветные скобки', 'Toggle Sticky Lines': 'Закреплённые заголовки', 'Toggle Autosave': 'Автосохранение',
    'All': 'Всё', 'Classes': 'Классы', 'Files': 'Файлы', 'Symbols': 'Символы', 'Actions': 'Действия',
    'Language server': 'Языковой сервер', 'Refactor': 'Рефакторинг',
    'Structure': 'Структура', 'HTTP': 'HTTP', 'Database': 'База данных', 'HTTP Client': 'HTTP-клиент',
    'Open Remote Project (SSH)…': 'Открыть удалённый проект (SSH)…', 'Export Settings…': 'Экспорт настроек…',
    'Import Settings…': 'Импорт настроек…', 'Settings Repository…': 'Репозиторий настроек…', 'Sync Settings Now': 'Синхронизировать настройки',
    'Plugins…': 'Плагины…', 'Distraction-Free Mode': 'Режим без отвлечений', 'Presentation Mode': 'Режим презентации',
    'Semantic Highlighting': 'Смысловая подсветка', 'Maven / Gradle Tasks…': 'Задачи Maven / Gradle…',
    'Add Library from Maven Central…': 'Добавить библиотеку из Maven Central…', '✦ Fix All Problems with Claude': '✦ Исправить все ошибки (Claude)',
    '✦ Generate Tests with Claude': '✦ Написать тесты (Claude)', 'Pull Requests (GitHub)…': 'Pull request\'ы (GitHub)…',
    'Log of All Branches…': 'Лог всех веток…', 'Run SQL Statement at Caret': 'Выполнить SQL под курсором',
    'Send HTTP Request at Caret': 'Отправить HTTP-запрос под курсором', 'Pull Requests': 'Pull request\'ы',
    'Claude completions while typing (gray text, Tab accepts; uses your Claude plan):': 'Подсказки Claude при наборе (серый текст, Tab принимает; расходует тариф Claude):',
    # welcome
    'New Project': 'Новый проект', 'Create a new Java project': 'Создать новый проект', 'Open a folder as a project': 'Открыть папку как проект',
    'Recent projects': 'Недавние проекты', 'Java IDE for the terminal': 'IDE для терминала',
    '↑↓ select · Enter open · N new project · O open folder · C clone · Ctrl+Q quit': '↑↓ выбор · Enter открыть · N новый проект · O открыть папку · C клонировать · Ctrl+Q выход',
    'Clone': 'Клонировать', 'Get a project from a Git repository': 'Получить проект из репозитория Git', 'Trust This Project…': 'Доверять проекту…', 'Clone Repository…': 'Клонировать репозиторий…',
    'Not cloned. Press Enter to return.': 'Не клонировано. Enter — вернуться.',
    # empty editor hints
    'Search Everywhere / Go to Class': 'Поиск / переход к классу', 'Recent Files': 'Недавние файлы', 'Project View': 'Дерево проекта',
    'New Java Class': 'Новый класс Java', 'Main Menu': 'Главное меню',
    # dialogs and popups
    'Settings': 'Настройки', 'Search Everywhere': 'Искать везде', 'Intention actions': 'Действия', 'Refactor This': 'Рефакторинг',
    'Recent Locations': 'Недавние места', 'Parameter info': 'Параметры', 'Branches': 'Ветки', 'Bookmarks (F11 toggle · Ctrl+F11 mnemonic)': 'Закладки (F11 — поставить, Ctrl+F11 — с меткой)',
    'Run/Debug Configurations': 'Конфигурации запуска', 'Test History': 'История тестов', 'Find in Path': 'Найти в файлах',
    'Replace in Path': 'Заменить в файлах', 'Extract Method': 'Выделить метод', 'Stash Changes': 'Спрятать изменения',
    'Unstash Changes': 'Вернуть спрятанное', 'New Branch': 'Новая ветка', 'Files with conflicts': 'Файлы с конфликтами',
    'Project SDK': 'SDK проекта', 'Open Project': 'Открыть проект', 'Recent Projects': 'Недавние проекты',
    'Enter: OK  Esc: Cancel': 'Enter: OK  Esc: отмена', 'Nothing found': 'Ничего не найдено',
    'Space: toggle  Ctrl+A: all  Enter: OK  Esc: cancel': 'Пробел: отметить  Ctrl+A: все  Enter: OK  Esc: отмена',
    'Text to find:': 'Что искать:', 'Replace with:': 'Заменить на:', 'Options:': 'Параметры:',
    'File mask (e.g. *.java, *.py; empty = all files):': 'Маска файлов (например *.java, *.py; пусто — все):',
    'plain text': 'обычный текст', 'match case': 'с учётом регистра', 'whole words': 'целые слова', 'regular expression': 'регулярное выражение',
    'Variable name:': 'Имя переменной:', 'Method name:': 'Имя метода:', 'Name:': 'Имя:', 'Commit message:': 'Сообщение коммита:',
    'Action:': 'Действие:', 'Commit and Push': 'Коммит и push', 'Amend last commit': 'Исправить последний коммит',
    'Message:': 'Сообщение:', 'Include new (untracked) files:': 'Включить новые файлы:', 'yes': 'да', 'no': 'нет',
    'Branch name:': 'Имя ветки:', 'Checkout': 'Переключиться', 'Delete': 'Удалить', 'Cancel': 'Отмена', 'Keep editing': 'Продолжить',
    'Pop': 'Вернуть и удалить', 'Apply': 'Применить', 'Show': 'Показать', 'Drop': 'Удалить', 'Recover': 'Восстановить',
    'Discard': 'Отбросить', 'Later': 'Позже', 'Review': 'Проверить', 'Keep All': 'Оставить всё', 'Revert All': 'Откатить всё',
    'Keep': 'Оставить', 'Revert': 'Откатить', 'Accept': 'Принять', 'Reject': 'Отклонить', 'Rollback': 'Откатить', 'Save': 'Сохранить',
    'Close ': 'Закрыть', 'Main class:': 'Главный класс:', 'File (relative to the project):': 'Файл (относительно проекта):',
    'Program arguments:': 'Аргументы программы:', 'VM options:': 'Параметры JVM:', 'Interpreter / runtime options:': 'Параметры интерпретатора:',
    'Environment variables (NAME=value; …):': 'Переменные окружения (ИМЯ=значение; …):',
    'Working directory (empty = default):': 'Рабочая папка (пусто — по умолчанию):', 'Before launch:': 'Перед запуском:',
    'Nothing': 'Ничего', 'Project language:': 'Язык проекта:', 'C standard:': 'Стандарт C:', 'C++ standard:': 'Стандарт C++:',
    'Python interpreter (empty = system python3):': 'Интерпретатор Python (пусто — системный python3):',
    'Extra C/C++ compiler flags:': 'Дополнительные флаги C/C++:', 'Java preview features (--enable-preview):': 'Preview-возможности Java:',
    'Updates:': 'Обновления:', 'Theme:': 'Тема:', 'Interface language:': 'Язык интерфейса:', 'on': 'вкл', 'off': 'выкл',
    'ask before installing': 'спрашивать перед установкой', 'install automatically': 'устанавливать автоматически',
    'do not check': 'не проверять', 'Condition (suspend only when true; empty = always):': 'Условие (останавливаться, только если истинно):',
    'Pass count (suspend on the N-th hit; empty = every hit):': 'Пропуски (остановиться на N-м срабатывании):',
    'Log expression (evaluated and printed on every hit):': 'Выражение для лога (печатается при каждом срабатывании):',
    'Suspend the program:': 'Останавливать программу:', 'yes (only log)': 'да', 'no (only log)': 'нет (только лог)', 'Enabled:': 'Включена:',
    'What should change?': 'Что изменить?', 'Parameters (reorder, add, remove):': 'Параметры (порядок, добавить, удалить):',
    'Values for new parameters at call sites (name=value, …):': 'Значения новых параметров в вызовах (имя=значение, …):',
    'Occurrences:': 'Вхождения:', 'Replace this occurrence only': 'Только это вхождение',
    # status messages (exact)
    'No intentions available here': 'Здесь нет доступных действий', 'Nothing is running': 'Ничего не запущено',
    'Nothing to commit': 'Нечего коммитить', 'No bookmarks: F11 toggles one, Ctrl+F11 sets one with a mnemonic':
        'Закладок нет: F11 ставит закладку, Ctrl+F11 — с меткой', 'Bookmark removed': 'Закладка удалена',
    'No failed tests to rerun': 'Нет упавших тестов', 'No merge conflicts': 'Конфликтов нет', 'No stashes': 'Спрятанных изменений нет',
    'Code is already formatted': 'Код уже отформатирован', 'Code reformatted': 'Код отформатирован', 'Rejected': 'Отклонено',
    'Coverage marks hidden': 'Отметки покрытия скрыты', 'Stopping…': 'Остановка…', 'Folded': 'Свёрнуто',
    'Nothing to fold here': 'Здесь нечего сворачивать', 'Nothing folded here': 'Здесь ничего не свёрнуто',
    'F10 menu · Ctrl+N go to class · Ctrl+Space complete · Alt+Enter fix · Shift+F10/F5 run':
        'F10 меню · Ctrl+N класс · Ctrl+Space дополнение · Alt+Enter исправить · Shift+F10/F5 запуск',
    'Nothing is running. Press Shift+F10 / F5 to run the current file.': 'Ничего не запущено. Shift+F10 / F5 запускает текущий файл.',
    'No problems found': 'Проблем не найдено', 'Build output will appear here (Ctrl+F9 to build).': 'Здесь появится вывод сборки (Ctrl+F9).',
    'Use Alt+F7 (Find Usages) or Alt+Shift+F (Find in Files).': 'Alt+F7 — использования, Alt+Shift+F — поиск в файлах.',
    'No TODO items found.': 'TODO не найдено.',
}

RU.update([(k.replace('Claude Code', 'OpenCode').replace('Claude', 'OpenCode'), v.replace('Claude Code', 'OpenCode').replace('Claude', 'OpenCode'))
           for k, v in RU.items() if 'Claude' in k])      # the same texts for the other assistant (assistant.ai_text)

PATTERNS = [
    (r'^Opened project (.+)$', 'Открыт проект {0}'),
    (r'^Running (.+) with coverage$', 'Запуск {0} с покрытием'),
    (r'^Running (.+)$', 'Запуск {0}'),
    (r'^Process finished with exit code (-?\d+)(.*)$', 'Процесс завершился с кодом {0}{1}'),
    (r'^Compiling (.+)…$', 'Компиляция {0}…'),
    (r'^Compiled in ([\d.]+) s$', 'Скомпилировано за {0} с'),
    (r'^Compilation failed: (\d+) error\(s\)$', 'Ошибки компиляции: {0}'),
    (r'^Saved (.+)$', 'Сохранено: {0}'),
    (r'^Tests: (\d+) passed, (\d+) failed(.*)$', 'Тесты: прошло {0}, упало {1}{2}'),
    (r'^Running tests \((.+)\)…$', 'Запуск тестов ({0})…'),
    (r'^Coverage of (.+): (\d+)% \((\d+) of (\d+) lines\)$', 'Покрытие {0}: {1}% ({2} из {3} строк)'),
    (r'^Committed (\d+) files?(.*)$', 'Закоммичено файлов: {0}{1}'),
    (r'^Bookmark (.*)at line (\d+)$', 'Закладка {0}на строке {1}'),
    (r'^Extracted variable (\w+) \((\d+) occurrences? replaced\)$', 'Выделена переменная {0} (заменено вхождений: {1})'),
    (r'^Extracted method (\w+)\(\)$', 'Выделен метод {0}()'),
    (r'^Inlined (\d+) usages?$', 'Встроено использований: {0}'),
    (r'^Checked out (.+)$', 'Переключено на {0}'),
    (r'^Reformatted with (.+)$', 'Отформатировано: {0}'),
    (r'^(\d+) carets$', 'Курсоров: {0}'),
    (r'^Soft wrap (on|off) for (.+)$', 'Перенос строк: {0} для {1}'),
    (r'^(.+) — (\d+) in this file(.*) · Alt\+F7 lists all usages$', '{0} — {1} в этом файле{2} · Alt+F7 все использования'),
    (r'^(.+) — not used anywhere else$', '{0} — больше нигде не используется'),
    (r'^Debugging (.+) — F8 step over, F7 step into, F9 resume, Ctrl\+F2 stop$', 'Отладка {0} — F8 шаг, F7 внутрь, F9 продолжить, Ctrl+F2 стоп'),
    (r'^⏸ Breakpoint hit at (.+)$', '⏸ Точка остановки: {0}'),
    (r'^Settings saved: (.+)$', 'Настройки сохранены: {0}'),
    (r'^Replace in Path$', 'Заменить в файлах'),
    (r'^(.+) was changed by another program while it has unsaved edits here\.$', '{0} изменён другой программой, а здесь есть несохранённые правки.'),
    (r'^(.+) was changed on disk and is not saved: choose which version to keep$', '{0} изменён на диске и не сохранён: выберите версию'),
    (r'^(.+) changed on disk; your unsaved edits are kept and not autosaved \(Ctrl\+S to choose\)$',
     '{0} изменён на диске; ваши правки целы, автосохранение для него выключено (Ctrl+S — выбрать версию)'),
    (r'^Saved (.+); the version from disk is in Local History$', '{0} сохранён; версия с диска — в локальной истории'),
    (r'^Loaded (.+) from disk \(Ctrl\+Z brings your edits back\)$', '{0} загружен с диска (Ctrl+Z вернёт ваши правки)'),
    (r'^(.+) is (\S+) and stays so when saved \(File > File Encoding… converts it\)$', '{0}: кодировка {1}, при сохранении не меняется (Файл > Кодировка файла…)'),
    (r'^(.+) has characters that (\S+) cannot store: saved as UTF-8$', 'В {0} есть символы, которых нет в {1}: сохранён в UTF-8'),
    (r'^File Encoding — (.+)$', 'Кодировка файла — {0}'),
    (r'^Vim mode: on.*$', 'Режим Vim включён — :help покажет команды'),
    (r'^Vim mode: off$', 'Режим Vim выключен'),
    (r'^Interactive Rebase — (.+) \(newest first\)$', 'Интерактивный rebase — {0} (сверху новые)'),
    (r'^Rebased (\d+) commits?; the old state is (\w+)$', 'Rebase готов, коммитов: {0}; прежнее состояние — {1}'),
    (r'^Rebase finished$', 'Rebase завершён'),
    (r'^Rebase aborted; nothing changed$', 'Rebase прерван, ничего не изменилось'),
    (r'^p pick · r reword · s squash.*$', 'p оставить · r сообщение · s слить с более старым · f то же без сообщения · d удалить'),
    (r'^Alt\+↑/↓ move · Enter start · Esc cancel$', 'Alt+↑/↓ переместить · Enter начать · Esc отмена'),
    (r'^The rebase is stopped\. All conflicts are resolved: continue\?$', 'Rebase остановлен. Все конфликты разрешены: продолжить?'),
    (r'^Conflicts in:$', 'Конфликты:'),
    (r'^Resolve them, then open Git > Interactive Rebase… again and continue\.$',
     'Разрешите их, затем снова откройте Git > Интерактивный rebase… и продолжите.'),
]
# (number of fixed characters, pattern, translation)
_PATTERNS = [(len(re.sub(r'\((?!\?).*?\)|[\^$\\]', '', p)), re.compile(p), t) for p, t in PATTERNS]


def system_is_russian():
    for v in ('LC_ALL', 'LC_MESSAGES', 'LANG', 'LANGUAGE'):
        val = os.environ.get(v, '')
        if val:
            return val.lower().startswith(('ru', 'uk', 'be'))
    if os.name == 'nt':
        try:
            import ctypes
            return (ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF) in (0x19, 0x22, 0x23)
        except Exception:  # noqa: BLE001
            return False
    return False


def lang():
    global _lang
    if _lang is None:
        try:
            from .updater import settings
            pref = settings().get('ui_lang', 'auto')
        except Exception:  # noqa: BLE001
            pref = 'auto'
        _lang = pref if pref in ('en', 'ru') else ('ru' if system_is_russian() else 'en')
    return _lang


def set_lang(value):
    global _lang
    _lang = None
    from .updater import settings, save_settings
    st = settings()
    st['ui_lang'] = value
    save_settings(st)
    lang()


def tr(s):
    """Translate a UI string (exact match, ignoring surrounding spaces)."""
    if not s or lang() != 'ru':
        return s
    t = RU.get(s)
    if t is not None:
        return t
    core = s.strip()
    t = RU.get(core)
    if t is not None and core:
        return s.replace(core, t, 1)
    return s


_VALUE = re.compile(r'(?P<plural>(?<=[a-z])(?<!%[sdf])%s)|%[-\d.]*[sdf]')


def load_messages(text):
    """Lines "English => Russian" -> ({exact text: translation}, [(number of fixed characters, pattern, template)])."""
    exact, patterns = {}, []
    for line in text.strip().split('\n'):
        en, ru = line.split(' => ', 1)
        if '%' not in en:
            exact[en] = ru.replace('{{', '{').replace('}}', '}')
            continue
        rx, pos = '', 0
        for m in _VALUE.finditer(en):
            rx += re.escape(en[pos:m.start()])
            rx += '(?:s|es)?' if m.group('plural') else r'(-?\d+)' if m.group().endswith('d') else r'([\d.]+)' if m.group().endswith('f') else '(.*?)'
            pos = m.end()
        patterns.append((len(_VALUE.sub('', en)), re.compile(rx + re.escape(en[pos:]) + r'\Z', re.S), ru))
    return exact, patterns


@lru_cache(maxsize=2000)
def _russian(s):
    global _messages
    if _messages is None:
        from .ru import MESSAGES
        from .assistant import ai_text
        exact, patterns = load_messages(MESSAGES + '\n'.join(ai_text(x, 'OpenCode') for x in MESSAGES.split('\n') if 'Claude' in x))
        _messages = exact, [x[1:] for x in sorted(patterns + _PATTERNS, key=lambda x: -x[0])]
    if s in _messages[0]:
        return _messages[0][s]
    for rx, tmpl in _messages[1]:
        m = rx.match(s)
        if m:
            return tmpl.format(*m.groups())
    return s


_messages = None


def trm(s):
    """Translate a message: exact strings, then known patterns."""
    if not s or lang() != 'ru':
        return s
    t = tr(s)
    return t if t != s else _russian(s)
