"""Exercise deployment and rollback with a fake Docker CLI; production is untouched."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from cli_fixtures import shell_path, cli_environment, write_fake_cli

FAKE_DOCKER = '''#!/usr/bin/python3
import json,os,pathlib,sys
p=pathlib.Path(os.environ['VALIDATION_DIR']); args=sys.argv[1:]
with (p/'calls.jsonl').open('a') as f: f.write(json.dumps(args)+'\\n')
mode=os.environ['VALIDATION_MODE']
if mode=='pg_bad_dump' and 'pg_restore' in args: sys.exit(1)
if args[0]=='inspect':
 if args[1]!='formulaonebot-worker-1' or mode!='first_worker_failure': print('sha256:old')
elif args[:2]==['image','inspect']:
 print('sha256:retired' if args[2]=='formulaonebot-rollback:previous' else ('sha256:old' if mode=='unchanged' else 'sha256:new'))
elif args[0]=='compose':
 if 'run' in args:
  if '-' in args:
   with (p/'calls.jsonl').open('a') as f: f.write(json.dumps(['preflight-config',sys.stdin.read()])+'\\n')
  if mode=='preflight_failure' and 'web' in args: sys.exit(1)
  if mode=='migration_failure' and 'migrate' in args: sys.exit(1)
  sys.exit(0)
 if 'up' not in args: sys.exit(0)
 n=int((p/'count').read_text())+1 if (p/'count').exists() else 1
 (p/'count').write_text(str(n))
 if mode in {'rollout_failure','first_worker_failure'} and n==1: sys.exit(1)
 if mode=='rollback_failure': sys.exit(1)
elif args[:3]==['exec','formulaonebot-web-1','python']:
 if mode=='incompatible_schema' and 'check_rollback_schema' in args[-1]: sys.exit(1)
 if mode=='backup_failure' and 'src.backup' in args[-1]: sys.exit(1)
 if mode=='public_failure' and 'https://' in args[-1]: sys.exit(1)
'''


class DeploymentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shell = shell_path('sh')

    def scenario(self, mode, network_override=False, vps_overlay=False):
        with tempfile.TemporaryDirectory(prefix='f1hub-ci-validation-') as tmp:
            root = Path(tmp)
            (root / 'reports').mkdir()
            if mode.startswith('pg_'):
                (root / 'postgres').mkdir()
                (root / 'postgres' / 'active').touch()
                (root / 'secrets').mkdir()
                (root / 'secrets' / 'pg-dsn').write_text('test-only')
                if mode != 'pg_no_selector':
                    (root / '.env').write_text('TT_DATABASE=postgres')
            if network_override:
                (root / 'docker-compose.network.yml').write_text('services: {}\n')
            write_fake_cli(root / 'docker', FAKE_DOCKER)
            script = Path(__file__).with_name('deploy-verified.sh').read_text()
            script = script.replace('/reports/deployment.json', '"$VALIDATION_DIR/reports/deployment.json"')
            env = cli_environment(root, VALIDATION_DIR=str(root), VALIDATION_MODE=mode,
                                  APP_IMAGE='ci:test', BUILD_NUMBER='test', F1HUB_APP_DIR=str(root),
                                  F1HUB_COMPOSE_OVERLAY='deploy/vps/compose.yml' if vps_overlay else '')
            process = subprocess.run([self.shell], input=script, text=True, capture_output=True, env=env, timeout=30)
            self.assertTrue((root / 'calls.jsonl').exists(), process.stderr)
            status_path = root / 'reports/deployment.json'
            status = json.loads(status_path.read_text())['status'] if status_path.exists() else None
            calls = [json.loads(line) for line in (root / 'calls.jsonl').read_text().splitlines()]
            return process.returncode, status, calls

    def test_postgres_checks_restore_before_changing_tags(self):
        code, status, calls = self.scenario('pg_success', vps_overlay=True)
        self.assertEqual((code, status), (0, 'deployed'))
        first_tag = next(i for i, c in enumerate(calls) if c[0] == 'tag')
        checks = calls[:first_tag]
        self.assertFalse(any('src.backup' in c[-1] for c in checks))
        self.assertTrue(any('pg_dump' in c and 'tt_main' in c for c in checks))
        restore = next(c for c in checks if 'pg_restore' in c)
        self.assertTrue(restore[-1].startswith('ci_restore_'))
        self.assertTrue(any('dropdb' in c and c[-1] == restore[-1] for c in checks))
        self.assertTrue(any(c[-2:] == [restore[-1], 'upgrade'] for c in checks))
        self.assertTrue(any(c[-2:] == [restore[-1], 'check'] for c in checks))

    def test_postgres_bad_backup_or_missing_selector_stops_before_promotion(self):
        for mode in ('pg_bad_dump', 'pg_no_selector'):
            code, status, calls = self.scenario(mode, vps_overlay=True)
            self.assertNotEqual(code, 0)
            self.assertIsNone(status)
            self.assertFalse(any(c[0] == 'tag' or 'stop' in c for c in calls))
            if mode == 'pg_bad_dump':
                self.assertTrue(any('dropdb' in c for c in calls))

    def test_success_promotes_the_tested_image(self):
        code, status, calls = self.scenario('success')
        self.assertEqual((code, status), (0, 'deployed'))
        self.assertIn(['tag', 'sha256:new', 'formulaonebot-app:latest'], calls)
        self.assertIn(['tag', 'sha256:old', 'formulaonebot-rollback:previous'], calls)
        self.assertIn(['image', 'rm', 'sha256:retired'], calls)
        preflight = next(call for call in calls if call[0] == 'compose' and 'run' in call)
        self.assertIn('--no-deps', preflight)
        self.assertIn('--pull', preflight)
        self.assertEqual(preflight[-4:-1], ['python', 'web', '-c'])
        self.assertIn('validate_production_security()', preflight[-1])
        self.assertIn(['preflight-config', 'services:\n  web:\n    image: sha256:new\n'], calls)
        self.assertLess(calls.index(preflight), next(index for index, call in enumerate(calls) if call[0] == 'tag'))

    def test_vps_overlay_is_preserved_during_deploy_and_rollback(self):
        code, status, calls = self.scenario('rollout_failure', vps_overlay=True)
        self.assertNotEqual(code, 0)
        self.assertEqual(status, 'rolled_back')
        for call in calls:
            if call[0] == 'compose':
                self.assertEqual(call[:5], ['compose', '-f', 'docker-compose-build.yml',
                                           '-f', 'deploy/vps/compose.yml'])

    def test_proxy_refreshes_after_web_readiness_before_bot_startup(self):
        code,status,calls=self.scenario('success')
        self.assertEqual((code,status),(0,'deployed'))
        web_ready=next(i for i,c in enumerate(calls) if c[0]=='compose' and 'up' in c and c[-2:]==['web','web-new'])
        proxy_reload=calls.index(['exec','formulaonebot-nginx-1','nginx','-s','reload'])
        bot_ready=next(i for i,c in enumerate(calls) if c[0]=='compose' and 'up' in c and c[-2:]==['bot','worker'])
        self.assertLess(web_ready,proxy_reload)
        self.assertLess(proxy_reload,bot_ready)

    def test_invalid_production_config_stops_before_backup_tags_or_restart(self):
        code, status, calls = self.scenario('preflight_failure')
        self.assertNotEqual(code, 0)
        self.assertIsNone(status)
        self.assertFalse(any(call[0] in {'tag', 'exec'} for call in calls))
        self.assertFalse(any(call[0] == 'compose' and 'up' in call for call in calls))

    def test_network_override_is_used_for_rollout_and_rollback(self):
        code, status, calls = self.scenario('rollout_failure', network_override=True)
        self.assertNotEqual(code, 0)
        self.assertEqual(status, 'rolled_back')
        compose_calls = [call for call in calls if call[0] == 'compose']
        self.assertEqual(len(compose_calls), 7)
        for call in compose_calls:
            self.assertEqual(call[:5], ['compose', '-f', 'docker-compose-build.yml', '-f', 'docker-compose.network.yml'])

    def test_failed_rollout_restores_previous_image(self):
        code, status, calls = self.scenario('rollout_failure')
        self.assertNotEqual(code, 0)
        self.assertEqual(status, 'rolled_back')
        self.assertIn(['tag', 'sha256:old', 'formulaonebot-app:latest'], calls)
        self.assertNotIn(['image', 'rm', 'sha256:retired'], calls)

    def test_first_worker_rollback_restores_only_the_legacy_bot_and_web(self):
        code, status, calls = self.scenario('first_worker_failure')
        self.assertNotEqual(code, 0)
        self.assertEqual(status, 'rolled_back')
        rollouts = [call for call in calls if call[0] == 'compose' and 'up' in call]
        self.assertEqual(rollouts[0][-2:], ['web', 'web-new'])
        self.assertEqual(rollouts[1][-3:], ['bot', 'web', 'web-new'])
        stops = [call for call in calls if call[0] == 'compose' and 'stop' in call]
        self.assertEqual(stops[-1][-1], 'worker')

    def test_migration_failure_restores_previous_runtime(self):
        code, status, calls = self.scenario('migration_failure')
        self.assertNotEqual(code, 0)
        self.assertEqual(status, 'rolled_back')
        migrate = next(call for call in calls if call[0] == 'compose' and 'migrate' in call)
        stop = next(call for call in calls if call[0] == 'compose' and 'stop' in call)
        self.assertLess(calls.index(stop), calls.index(migrate))

    def test_failed_public_health_check_also_rolls_back(self):
        code, status, calls = self.scenario('public_failure')
        self.assertNotEqual(code, 0)
        self.assertEqual(status, 'rolled_back')
        self.assertIn(['tag', 'sha256:old', 'formulaonebot-app:latest'], calls)

    def test_old_runtime_must_accept_migrated_copy_before_live_changes(self):
        code, status, calls = self.scenario('incompatible_schema')
        self.assertNotEqual(code, 0)
        self.assertIsNone(status)
        self.assertTrue(any("shutil.copyfile" in call[-1] for call in calls))
        self.assertFalse(any(call[0] == "tag" or "stop" in call for call in calls))

    def test_backup_failure_never_changes_production_tag(self):
        code, status, calls = self.scenario('backup_failure')
        self.assertNotEqual(code, 0)
        self.assertIsNone(status)
        self.assertFalse(any(call[0] == 'tag' for call in calls))

    def test_rollback_failure_is_explicit(self):
        code, status, _ = self.scenario('rollback_failure')
        self.assertNotEqual(code, 0)
        self.assertEqual(status, 'rollback_failed')

    def test_unchanged_image_does_not_restart_application(self):
        code, status, calls = self.scenario('unchanged')
        self.assertEqual((code, status), (0, 'unchanged'))
        self.assertFalse(any(call[0] == 'compose' for call in calls))


if __name__ == '__main__':
    unittest.main(verbosity=2)
