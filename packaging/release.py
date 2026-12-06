#!/usr/bin/env python3
"""Make a release the safe way: the tag comes only after CI has passed on main for the very commit it names.

    python3 packaging/release.py 2.17.0            bump, push main, wait for CI, then tag (CI then publishes the release)
    python3 packaging/release.py 2.17.0 --dry-run  only check and show what would be done

The first section of CHANGELOG.md ("## Unreleased" or "## <version>") becomes "## <version>"; tidea/__init__.py gets the
version. Needs git and gh (logged in). A failed CI stops before the tag: fix it, push, and run this again.
"""
import json
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW = 'release.yml'


def run(*cmd, capture=True, check=True):
    r = subprocess.run(list(cmd), cwd=ROOT, capture_output=capture, text=True)
    if check and r.returncode:
        sys.exit('%s failed:\n%s' % (' '.join(cmd), (r.stderr or r.stdout or '').strip()))
    return (r.stdout or '').strip()


def bump(version):
    """[(path, new text)] of the files that name the version."""
    init = os.path.join(ROOT, 'tidea', '__init__.py')
    with open(init, encoding='utf-8') as f:
        text = f.read()
    new_init = re.sub(r"__version__ = '[^']*'", "__version__ = '%s'" % version, text)
    log = os.path.join(ROOT, 'CHANGELOG.md')
    with open(log, encoding='utf-8') as f:
        text = f.read()
    m = re.search(r'^## (.+)$', text, re.M)
    if not m or m.group(1).strip() not in ('Unreleased', version):
        sys.exit('CHANGELOG.md: the first section must be "## Unreleased" or "## %s", not "## %s"' % (version, m.group(1) if m else '?'))
    new_log = text[:m.start()] + '## ' + version + text[m.end():]
    if not re.search(r'^## %s\n- ' % re.escape(version), new_log, re.M):
        sys.exit('CHANGELOG.md: the section of %s says nothing' % version)
    return [(init, new_init), (log, new_log)]


def wait_for_ci(sha):
    """The CI run of the push of this commit to main, waited for. -> its conclusion."""
    run_id = None
    for _ in range(60):                                  # the run appears some seconds after the push
        found = json.loads(run('gh', 'run', 'list', '--workflow', WORKFLOW, '--branch', 'main', '--event', 'push', '--limit', '20',
                               '--json', 'databaseId,headSha'))
        run_id = next((r['databaseId'] for r in found if r['headSha'] == sha), None)
        if run_id:
            break
        time.sleep(5)
    if not run_id:
        sys.exit('no CI run for %s on main' % sha[:8])
    print('Waiting for CI run %s (about 15 minutes)…' % run_id, flush=True)
    info = {}
    for _ in range(180):                                 # asked again and again: one failed request of GitHub is no result
        r = subprocess.run(['gh', 'run', 'view', str(run_id), '--json', 'status,conclusion,jobs'], cwd=ROOT, capture_output=True, text=True)
        try:
            info = json.loads(r.stdout) if r.returncode == 0 else {}
        except ValueError:
            info = {}
        if info.get('status') == 'completed':
            break
        time.sleep(30)
    else:
        sys.exit('CI run %s did not end within 90 minutes' % run_id)
    for job in info['jobs']:
        if job['conclusion'] not in ('success', 'skipped'):
            print('  %s: %s' % (job['name'], job['conclusion']))
    return info['conclusion']


def main(argv):
    if not argv or not re.fullmatch(r'\d+\.\d+\.\d+', argv[0]):
        sys.exit(__doc__)
    version, dry = argv[0], '--dry-run' in argv
    tag = 'v' + version
    if run('git', 'rev-parse', '--abbrev-ref', 'HEAD') != 'main':
        sys.exit('release from main')
    if run('git', 'status', '--porcelain'):
        sys.exit('commit or stash the changes first')
    run('git', 'fetch', '-q', 'origin', 'main', '--tags')
    if run('git', 'rev-parse', 'HEAD') != run('git', 'rev-parse', 'origin/main'):
        sys.exit('main is not the same as origin/main: pull or push first')
    if run('git', 'tag', '--list', tag):
        sys.exit('%s exists already' % tag)
    changes = bump(version)
    lint = subprocess.run([sys.executable, os.path.join(ROOT, 'tests', 'lint.py')], cwd=ROOT)
    if lint.returncode:
        sys.exit('fix what tests/lint.py found first')
    if dry:
        print('Would write %s, commit "%s", push main, wait for CI and then push the tag %s.' % (
            ', '.join(os.path.relpath(p, ROOT) for p, _ in changes), version, tag))
        return 0
    changed = False
    for path, text in changes:
        with open(path, encoding='utf-8') as f:
            changed = changed or f.read() != text
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
    if changed:                                 # not when it is run again for the same version after a fix
        run('git', 'commit', '-q', '-am', version)
        run('git', 'push', '-q', 'origin', 'main')
    sha = run('git', 'rev-parse', 'HEAD')
    result = wait_for_ci(sha)
    if result != 'success':
        sys.exit('CI on main: %s. No tag was made; fix it, push, and run this again.' % result)
    run('git', 'tag', tag)
    run('git', 'push', '-q', 'origin', tag)
    print('Tagged %s: CI builds and publishes the release now.' % tag)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
