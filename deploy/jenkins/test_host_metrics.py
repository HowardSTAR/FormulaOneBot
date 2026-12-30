import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('metrics', Path(__file__).parents[1] / 'vps' / 'host_metrics.py')
metrics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(metrics)


class HostMetrics(unittest.TestCase):
    def test_client_abort_separate_and_no_urls(self):
        data = metrics.http_sample('\n'.join(
            f'"GET /secret HTTP/1.1" {status} 0 rt={rt} uht=0.010 urt=0.020'
            for status, rt in [(200, .12), (502, .2), (499, 10)]))
        self.assertEqual((data['requests'], data['cancelled'], data['server_errors']), (3, 1, 1))
        self.assertEqual(data['p95_ms'], 200)
        self.assertNotIn('secret', str(data))

    def test_redis_first_observation_and_restart(self):
        info = 'run_id:A\ntotal_error_replies:542\ncmdstat_get:calls=1,failed_calls=1,rejected_calls=0'
        first = metrics.redis_sample(info, {})
        self.assertIsNone(first['redis_errors'])
        update = metrics.redis_sample(info.replace('542', '544').replace('failed_calls=1', 'failed_calls=3'), first)
        self.assertEqual(update['redis_errors'], 2)
        self.assertEqual(update['redis_increase'], {'get': 2})
        self.assertIsNone(metrics.redis_sample(info.replace('run_id:A', 'run_id:B'), update)['redis_errors'])
