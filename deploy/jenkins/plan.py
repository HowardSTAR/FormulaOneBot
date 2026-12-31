"""Plan the VPS job from the last verified main revision, outside the checkout."""
import os
from pathlib import Path
import re
import subprocess
import sys


def classify(paths):
    areas = set()
    for path in paths:
        if path in {'README.md', 'LOCAL_WEB_GUIDE.md', 'LEGAL_COMPLIANCE.md',
                    'deploy/vps/README.md', 'deploy/jenkins/README.md'} or (
                path.startswith('docs/') and path.endswith('.md')):
            continue
        if path in {'Jenkinsfile', 'deploy/vps/jenkins/Jenkinsfile', 'deploy/vps/host_metrics.py'} or path.startswith('deploy/jenkins/'):
            areas.add('ci')
        elif path in {'front/playwright.config.mjs', 'scripts/qa_web.py'} or path.startswith('front/e2e/'):
            areas.add('e2e')
        elif path == 'tests/navigation.test.mjs' or path.startswith(('front/tests/', 'race-game/tests/')):
            areas.add('web-tests')
        elif path.startswith(('front/src/', 'front/public/', 'race-game/src/')) or path in {'front/index.html', 'race-game/index.html'}:
            areas.add('web')
        elif path.startswith('tests/') and path.endswith('.py'):
            areas.add('python-tests')
        elif path.startswith('app/') and path.endswith('.py'):
            areas.add('backend')
        else:
            # Includes shared assets, dependency manifests, runtime configuration
            # and any new path whose consumers we have not classified.
            return 'full'
    if not areas:
        return 'docs'
    if areas == {'ci'}:
        return 'ci'
    if areas == {'e2e'}:
        return 'e2e'
    if areas & {'web', 'backend'}:
        areas.discard('e2e')  # Both application scopes already run the browser suite.
    if areas <= {'web', 'web-tests'}:
        return 'web' if 'web' in areas else 'web-tests'
    if areas <= {'backend', 'python-tests'}:
        return 'backend' if 'backend' in areas else 'python-tests'
    return 'full'


def git(*args):
    return subprocess.check_output(['git', *args], stderr=subprocess.DEVNULL)


def plan(base, head):
    if not re.fullmatch('[0-9a-f]{40}', base) or base == head:
        return 'full'
    try:
        git('merge-base', '--is-ancestor', base, head)
        diff = git('diff', '--name-only', '--no-renames', '-z', base, head, '--')
    except subprocess.CalledProcessError:
        return 'full'
    if not diff or not diff.endswith(b'\0'):
        return 'full'
    # Deletions and both sides of a rename count, even across components.
    return classify(os.fsdecode(path) for path in diff[:-1].split(b'\0'))


def main():
    state = Path.home() / '.local/state/f1hub-ci/main'
    head = git('rev-parse', 'HEAD').decode().strip()
    if not re.fullmatch('[0-9a-f]{40}', head):
        raise SystemExit('Invalid checkout revision')
    mode, = sys.argv[1:]
    if mode == 'record':
        if head != os.environ['CI_HEAD']:
            raise SystemExit('Checkout changed after planning')
        state.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = state.with_suffix('.tmp')
        temporary.write_text(head + '\n')
        temporary.replace(state)
        return
    try:
        base = state.read_text().strip()
    except (OSError, UnicodeError):
        base = ''
    scope = plan(base, head) if mode == 'auto' else 'full'
    if scope in {'docs', 'ci'}:
        subprocess.run(['git', 'diff', '--check', base, head, '--'], stdout=sys.stderr, check=True)
    print(f'Verification: {scope}, baseline {base[:12] or "none"}, main {head[:12]}', file=sys.stderr)
    Path('reports/scope.txt').write_text(scope + '\n')
    print(scope)


if __name__ == '__main__':
    main()
