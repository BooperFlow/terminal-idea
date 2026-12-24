#!/usr/bin/env python3
"""Editor tests: saving, encodings, conflicts with other programs, undo, carets, recovery — in a real App without a terminal.
The tests are in editor_<group>.py; this runs them.

Run: python3 tests/editor_tests.py                 every test, one after another (tests/run_tests.py runs it too)
     python3 tests/editor_tests.py --jobs 4        the groups at once, each in a process of its own
     python3 tests/editor_tests.py --group ai      one group (editing, running, notebooks, remote, ai, servers, refactor, limits)"""
import os
import shutil
import subprocess
import sys
import time
import traceback

from common import FAILS, HOME, check, show_ignored_errors
import translation_tests
import editor_ai
import editor_editing
import editor_limits
import editor_notebooks
import editor_remote
import editor_running
import editor_refactor
import editor_servers

SUITES = [          # (group, title, test) in the order they always had
    ('editing', 'Files on disk', editor_editing.format_tests),
    ('editing', 'Changes by other programs', editor_editing.conflict_tests),
    ('editing', 'Crash recovery', editor_editing.recovery_tests),
    ('editing', 'Project-wide edits', editor_editing.project_edit_tests),
    ('editing', 'Git and encodings', editor_editing.git_encoding_tests),
    ('editing', 'Undo', editor_editing.undo_tests),
    ('editing', 'JSON, YAML, TOML, CSS, HTML', editor_editing.markup_tests),
    ('editing', 'Vim mode', editor_editing.vim_tests),
    ('editing', 'Interactive rebase', editor_editing.rebase_tests),
    ('editing', 'Speed', editor_editing.speed_tests),
    ('editing', 'Big projects', editor_editing.index_tests),
    ('editing', 'A project of 2000 classes', editor_editing.big_project_tests),
    ('running', 'Program output and terminal', editor_running.output_tests),
    ('editing', 'Settings', editor_editing.settings_tests),
    ('editing', 'Project panel', editor_editing.project_panel_tests),
    ('editing', 'Moving files', editor_editing.move_tests),
    ('editing', 'Indentation and .editorconfig', editor_editing.editorconfig_tests),
    ('editing', 'Cloning', editor_editing.clone_tests),
    ('editing', 'Trusted projects', editor_editing.trust_tests),
    ('editing', 'Links put by a project', editor_editing.planted_links_tests),
    ('editing', 'Build tools of a project that is not trusted', editor_editing.build_tool_trust_tests),
    ('editing', 'Files that come later to a trusted folder', editor_editing.later_trust_tests),
    ('editing', 'Programs in the current folder on Windows', editor_editing.windows_current_folder_tests),
    ('running', 'Tests on save', editor_running.tests_on_save_tests),
    ('running', 'Running programs', editor_running.live_debug_tests),
    ('notebooks', 'SQL', editor_notebooks.sql_tests),
    ('editing', 'Worktrees and bisect', editor_editing.worktree_tests),
    ('notebooks', 'Notebooks', editor_notebooks.notebook_tests),
    ('notebooks', 'Debugging notebooks', editor_notebooks.notebook_debug_tests),
    ('notebooks', 'Kernels of Jupyter', editor_notebooks.jupyter_kernel_tests),
    ('notebooks', 'Kernels that do not answer, at the end', editor_notebooks.kernel_exit_tests),
    ('editing', 'Several folders', editor_editing.folder_tests),
    ('editing', 'Big files and logs', editor_editing.big_file_tests),
    ('editing', 'Logs in JSON', editor_editing.json_log_tests),
    ('remote', 'Containers window', editor_remote.containers_window_tests),
    ('running', 'Restart Frame, watchpoints, recording', editor_running.debugger_more_tests),
    ('running', 'Logpoints and Smart Step Into', editor_running.logpoint_tests),
    ('running', 'Several programs under the debugger', editor_running.multi_debug_tests),
    ('running', 'Profiling a running program', editor_running.live_profile_tests),
    ('notebooks', 'Notebook variables and tables', editor_notebooks.notebook_vars_tests),
    ('ai', 'AI review before a commit', editor_ai.ai_review_tests),
    ('running', 'New code in a Python program', editor_running.python_new_code_tests),
    ('running', 'Java threads and memory', editor_running.java_monitor_tests),
    ('remote', 'Sessions over SSH', editor_remote.session_tests),
    ('remote', 'Marks of the IDE cut by a read', editor_remote.session_mark_tests),
    ('remote', 'Escape codes with huge numbers', editor_remote.terminal_flood_tests),
    ('remote', 'Tool windows in windows of their own', editor_remote.views_tests),
    ('remote', 'Keys, paste and selection in a window of its own', editor_remote.views_input_tests),
    ('remote', 'Drawing fast', editor_remote.drawing_tests),
    ('remote', 'A window of its own without a graphical session', editor_remote.views_fallback_tests),
    ('remote', 'Guests in a session', editor_remote.session_guest_tests),
    ('remote', 'Windows: sessions and spelling', editor_remote.windows_session_tests),
    ('ai', 'A spell checker that ends', editor_ai.spell_helper_crash_tests),
    ('ai', 'Spelling', editor_ai.spelling_tests),
    ('ai', 'More AI assistants', editor_ai.assistant_registry_tests),
    ('editing', 'Parts of the IDE', editor_editing.structure_tests),
    ('running', 'Java only when it is used', editor_running.lazy_java_tests),
    ('running', 'One Java process for everything', editor_running.helper_requests_tests),
    ('running', 'javac flags of a project', editor_running.javac_flags_trust_tests),
    ('running', 'Names with line breaks for gdb', editor_running.gdb_quoting_tests),
    ('editing', 'Settings dialog', editor_editing.settings_dialog_tests),
    ('editing', 'Dialogs with the mouse', editor_editing.dialog_mouse_tests),
    ('ai', 'Texts of other assistants', editor_ai.ai_text_tests),
    ('ai', 'Spelling of commit messages', editor_ai.commit_spelling_tests),
    ('ai', 'AI effort', editor_ai.ai_effort_tests),
    ('ai', 'Assistants in a project that is not trusted', editor_ai.assistant_trust_tests),
    ('ai', 'Reverting an assistant\'s change', editor_ai.assistant_revert_tests),
    ('ai', 'Files Claude Code writes for itself', editor_ai.assistant_own_files_tests),
    ('ai', 'The assistant in full screen', editor_ai.assistant_fullscreen_tests),
    ('editing', 'Mouse hover', editor_editing.hover_tests),
    ('remote', 'Remote projects without sshfs', editor_remote.remote_copy_tests),
    ('remote', 'Saving while a remote copy syncs', editor_remote.sync_race_tests),
    ('notebooks', 'Databases', editor_notebooks.database_tests),
    ('editing', 'Search everywhere', editor_editing.search_tests),
    ('running', 'Assembly', editor_running.assembly_editor_tests),
    ('running', 'Debugger connections', editor_running.connection_tests),
    ('running', 'Compilers', editor_running.toolchain_tests),
    ('ai', 'AI assistants', editor_ai.assistant_tests),
    ('servers', 'Language servers', editor_servers.server_tests),
    ('remote', 'Clipboard and terminal', editor_remote.terminal_tests),
    ('remote', 'Containers', editor_remote.container_tests),
    ('remote', 'Projects on a server', editor_remote.ssh_tests),
    ('remote', 'Docker', editor_remote.real_container_test),
    ('remote', 'Containers window with Docker', editor_remote.real_containers_window_test),
    ('running', 'Debugging one test', editor_running.test_debug_tests),
    ('ai', 'Files before the edits of OpenCode', editor_ai.snapshot_tests),
    ('servers', 'Russian', lambda: translation_tests.run(check)),
    ('servers', 'Signed updates', editor_servers.update_tests),
    ('refactor', 'What refactorings do to a program', editor_refactor.refactor_tests),
    ('refactor', 'Generated code', editor_refactor.codegen_tests),
] + editor_limits.SUITES
GROUPS = list(dict.fromkeys(g for g, _, _ in SUITES))


def run(groups):
    for group, title, fn in SUITES:
        if group not in groups:
            continue
        print(title, flush=True)
        try:
            fn()
        except Exception:               # the other tests still say something
            traceback.print_exc(file=sys.stdout)
            check('%s: no exception' % title, False)
    show_ignored_errors()
    shutil.rmtree(HOME, ignore_errors=True)
    print('\n%s' % ('EDITOR TESTS PASSED' if not FAILS else 'FAILED: %s' % ', '.join(FAILS)))
    return 1 if FAILS else 0


def parallel(jobs):
    """Each group in a process of its own (its own settings folder); the output of a group is shown when it ends."""
    here = os.path.abspath(__file__)
    slow = ['running', 'remote', 'editing']                    # the longest first, so that the last to end is not one of them
    waiting, running, failed = sorted(GROUPS, key=lambda g: slow.index(g) if g in slow else len(slow)), [], []
    while waiting or running:
        while waiting and len(running) < jobs:
            g = waiting.pop(0)
            out = open(os.path.join(HOME, 'group-%s.txt' % g), 'w+b')
            p = subprocess.Popen([sys.executable, '-u', '-X', 'faulthandler', here, '--group', g], stdout=out, stderr=subprocess.STDOUT)
            running.append((g, p, out, time.time()))
        for item in list(running):
            g, p, out, t0 = item
            if p.poll() is None:
                continue
            running.remove(item)
            out.seek(0)
            sys.stdout.write('==== %s (%.0f s)\n' % (g, time.time() - t0))
            sys.stdout.write(out.read().decode('utf-8', 'replace'))
            sys.stdout.flush()
            out.close()
            if p.returncode:
                failed.append(g)
        time.sleep(0.2)
    shutil.rmtree(HOME, ignore_errors=True)
    print('\n%s' % ('EDITOR TESTS PASSED' if not failed else 'FAILED in the groups: %s' % ', '.join(failed)))
    return 1 if failed else 0


def main(argv):
    if '--group' in argv:
        return run([argv[argv.index('--group') + 1]])
    if '--jobs' in argv:
        return parallel(max(1, int(argv[argv.index('--jobs') + 1])))
    return run(GROUPS)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
