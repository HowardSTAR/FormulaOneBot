"""Verify stage isolation and failure cleanup with the fake Docker CLI."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from cli_fixtures import cli_environment, shell_path, write_fake_cli


class TestPostgresStages(unittest.TestCase):
    def stage(self, stage, fail=''):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_fake_cli(root / 'docker', r"""#!/usr/bin/python3
import json, os, sys
args = sys.argv[1:]
with open('calls', 'a') as log:
    print(json.dumps(args), file=log)
if os.environ['FAIL'] in args:
    sys.exit(9)
""")
            env = cli_environment(root, WORKSPACE=tmp, CI_SCRIPTS=tmp, BUILD_NUMBER='71',
                                  CI_LIVE_TESTS='0', CI_SCOPE='full', APP_IMAGE='test:71', FAIL=fail)
            result = subprocess.run([shell_path(), str(Path(__file__).with_name('run-ci.sh').resolve()), stage],
                                    env=env, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 9 if fail else 0, result.stderr)
            calls = [json.loads(row) for row in (root / 'calls').read_text().splitlines()]
            self.assertEqual(calls[-1], ['rm', '-f', '--volumes', 'f1hub-ci-pg-71'])
            self.assertIn('postgres:17-bookworm', calls[0])
            self.assertEqual(calls[0][calls[0].index('--network')+1], 'none')
            for call in calls:
                self.assertNotIn('-p', call)
                self.assertNotIn('tt_main', ' '.join(call))
                self.assertNotIn('DATABASE_PATH=/app/data/ci.db', call)
                if 'test:71' in call:
                    self.assertIn('container:f1hub-ci-pg-71', call)
            return calls

    def test_pytest_requires_postgres(self):
        tests = next(call for call in self.stage('python') if 'pytest' in call)
        self.assertIn('TT_TEST_URL=postgresql://tt_test@127.0.0.1:5432/tt_test', tests)
        self.assertIn('TT_REQUIRE_POSTGRES=1', tests)

    def test_smoke_checks_prepared_postgres(self):
        seed, app = [call for call in self.stage('smoke') if 'test:71' in call]
        self.assertEqual(seed[-4:], ['python', '-m', 'app.migrate', '--init'])
        self.assertIn('TT_DATABASE=postgres', app)
        self.assertIn('TT_POSTGRES_URL=postgresql://tt_test@127.0.0.1:5432/tt_test', app)

    def test_no_fallback_or_leak_after_failure(self):
        self.assertFalse(any('test:71' in c for c in self.stage('python', 'psql')))
        self.stage('python', 'pytest')
        self.stage('smoke', 'f1hub-ci-schema-71')
