"""The impact calculation may only skip checks for a known, verified base."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO

import plan


class ImpactTests(unittest.TestCase):
    def test_scopes(self):
        for scope, changes in {
            'docs': ['docs/install.md', 'README.md', 'deploy/vps/README.md'],
            'ci': ['deploy/jenkins/run-ci.sh', 'deploy/vps/jenkins/Jenkinsfile', 'README.md'],
            'backend': ['app/handlers/races.py', 'tests/test_races.py'],
            'web': ['front/src/main.tsx', 'race-game/src/race.ts', 'front/tests/main.test.ts'],
            'web-tests': ['front/tests/main.test.ts', 'tests/navigation.test.mjs'],
            'e2e': ['front/e2e/identity.spec.mjs', 'front/playwright.config.mjs', 'scripts/qa_web.py'],
            'python-tests': ['tests/test_api.py', 'tests/conftest.py'],
            'full': ['front/src/page.tsx', 'app/services/orders.py'],
        }.items():
            with self.subTest(scope=scope):
                self.assertEqual(plan.classify(changes), scope)
        self.assertEqual(plan.classify(['app/db.py', 'front/e2e/identity.spec.mjs']), 'backend')
        self.assertEqual(plan.classify(['front/src/App.tsx', 'front/playwright.config.mjs']), 'web')

    def test_shared_runtime_inputs_and_unknowns_require_every_suite(self):
        for path in ('Dockerfile', 'requirements.txt', 'front/package-lock.json', 'app/race_tracks.json',
                     'deploy/vps/jenkins/broadcast_worker.py', 'scripts/install_prediction_deadline_ui.py',
                     'THIRD_PARTY_NOTICES.md', 'ASSET_LICENSES.md', 'app-assets.zip', 'unmapped.txt'):
            with self.subTest(path=path):
                self.assertEqual(plan.classify(['docs/start.md', path]), 'full')

    def test_invalid_missing_or_identical_revision_cannot_shorten_a_build(self):
        for base in ('', 'HEAD', 'a' * 40, 'b' * 40):
            with self.subTest(base=base):
                self.assertEqual(plan.plan(base, 'a' * 40), 'full')

    def test_previous_unreleased_changes_and_renames_are_included(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                return subprocess.check_output(['git', '-c', 'user.name=CI', '-c', 'user.email=ci@example.test',
                                                *args], cwd=root, stderr=subprocess.DEVNULL).decode().strip()
            def commit():
                git('add', '.')
                git('commit', '-qm', 'change')
                return git('rev-parse', 'HEAD')
            git('init', '-q')
            (root/'app').mkdir()
            (root/'app/main.py').write_text('v1')
            base = commit()
            (root/'app/main.py').write_text('v2')
            backend = commit()
            (root/'README.md').write_text('text')
            docs = commit()
            (root/'app/main.py').rename(root/'LOCAL_WEB_GUIDE.md')
            renamed = commit()
            previous = os.getcwd()
            os.chdir(root)
            try:
                self.assertEqual(plan.plan(base, docs), 'backend')
                self.assertEqual(plan.plan(backend, docs), 'docs')
                self.assertEqual(plan.plan(docs, renamed), 'backend')
                self.assertEqual(plan.plan(renamed, docs), 'full')
            finally:
                os.chdir(previous)

    def test_unavailable_diff_is_a_full_check(self):
        with patch.object(plan, 'git', side_effect=[b'', subprocess.CalledProcessError(1, 'git')]):
            self.assertEqual(plan.plan('b' * 40, 'a' * 40), 'full')

    def test_only_confirmed_checkout_can_advance_baseline(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(plan.Path, 'home', return_value=Path(tmp)):
            marker = Path(tmp)/'.local/state/f1hub-ci/main'
            with patch.object(plan, 'git', return_value=b'a'*40), patch('sys.argv', ['plan.py', 'record']):
                with patch.dict(os.environ, CI_HEAD='b'*40), self.assertRaises(SystemExit):
                    plan.main()
                self.assertFalse(marker.exists())
                with patch.dict(os.environ, CI_HEAD='a'*40):
                    plan.main()
                self.assertEqual(marker.read_text().strip(), 'a'*40)

    def test_manual_run_ignores_shortcuts(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(plan.Path, 'home', return_value=Path(tmp)), \
                patch.object(plan, 'git', return_value=b'a'*40), patch.object(plan, 'plan') as classify, \
                patch('sys.argv', ['plan.py', 'full']), patch.object(plan.Path, 'write_text'), \
                redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()):
            plan.main()
            classify.assert_not_called()
            self.assertEqual(output.getvalue().strip(), 'full')


if __name__ == '__main__':
    unittest.main()
