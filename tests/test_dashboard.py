"""Behavior checks for dashboard data and controlled process launching."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from dashboard.services import results, runtime


class DashboardResultsTests(unittest.TestCase):
    def test_snapshot_distinguishes_failed_expected_attack_and_hides_initial_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "federated_smoke_sample"
            (path / "server").mkdir(parents=True)
            (path / "run.json").write_text('{}', encoding='utf-8')
            (path / "acceptance.json").write_text(json.dumps({"status": "expected_rejection"}), encoding='utf-8')
            (path / "server" / "FAILED.json").write_text('{"error":"expected"}', encoding='utf-8')
            (path / "server" / "history.json").write_text('[{"round":0,"validation":{"accuracy":0.1}}]', encoding='utf-8')
            (path / "server" / "update_guard_round_001.json").write_text('{"status":"rejected","clients":[]}', encoding='utf-8')
            data = results.snapshot(path)
            self.assertEqual(results.result_label(data)[1], "warning")
            self.assertEqual(data['guard']['status'], 'rejected')
            self.assertEqual(data['history'][0]['round'], 0)

    def test_run_path_rejects_traversal(self):
        self.assertIsNone(results.run_path('../secret'))
        self.assertIsNone(results.run_path('federated_../../secret'))


class DashboardRuntimeTests(unittest.TestCase):
    def test_only_supported_modes_and_thresholds_can_launch(self):
        manager = runtime.RunManager()
        with patch('dashboard.services.runtime.subprocess.Popen') as popen:
            for mode, ratio in [('arbitrary', 10), ('honest', float('nan')), ('honest', 1), ('honest', 1001)]:
                with self.subTest(mode=mode, ratio=ratio), self.assertRaises(ValueError):
                    manager.start(mode, ratio, 'smoke', 'experiments/baseline_full_test')
            popen.assert_not_called()

    def test_detects_run_from_launcher_instead_of_guessing_latest(self):
        manager = runtime.RunManager()
        class Proc:
            def poll(self): return None
        manager.process = Proc()
        manager.output_path = Path('unused')
        with patch('dashboard.services.runtime.tail', return_value='Prepared: C:/work/experiments/federated_smoke_123Z\n'), \
             patch('dashboard.services.runtime.run_path', return_value=Path('federated_smoke_123Z')) as resolve:
            info = manager.info()
        resolve.assert_called_once_with('federated_smoke_123Z')
        self.assertEqual(info['run'], 'federated_smoke_123Z')
        self.assertEqual(info['state'], 'running')

    def test_docker_unavailable_is_not_reported_as_stopped(self):
        with patch('dashboard.services.runtime.subprocess.run', side_effect=OSError('unavailable')):
            status = runtime.docker_services('sgod-test')
        self.assertFalse(status['available'])
        self.assertEqual(status['services'], {})

    def test_refuses_to_start_second_session(self):
        manager = runtime.RunManager()
        class Proc:
            def poll(self): return None
        manager.process = Proc()
        with patch('dashboard.services.runtime.subprocess.Popen') as popen:
            with self.assertRaises(RuntimeError):
                manager.start('honest', 10, 'smoke', 'experiments/baseline_full_test')
            popen.assert_not_called()

    def test_docker_engine_failure_does_not_start_session(self):
        from types import SimpleNamespace
        manager = runtime.RunManager()
        with patch('pathlib.Path.is_file', return_value=True), \
             patch('dashboard.services.runtime.list_compatible_baselines',
                   return_value=['experiments/baseline_full_test']), \
             patch('dashboard.services.runtime.subprocess.run', return_value=SimpleNamespace(returncode=1)), \
             patch('dashboard.services.runtime.subprocess.Popen') as popen:
            with self.assertRaisesRegex(RuntimeError, 'Docker'):
                manager.start('honest', 10, 'smoke', 'experiments/baseline_full_test')
            popen.assert_not_called()

    def test_selected_mode_and_baseline_are_passed_to_launcher(self):
        from types import SimpleNamespace
        import tempfile
        manager = runtime.RunManager()
        baseline = 'experiments/baseline_full_selected'
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(runtime, 'EXPERIMENTS', Path(temporary)), \
             patch('pathlib.Path.is_file', return_value=True), \
             patch('dashboard.services.runtime.list_compatible_baselines', return_value=[baseline]), \
             patch('dashboard.services.runtime.subprocess.run', return_value=SimpleNamespace(returncode=0)), \
             patch('dashboard.services.runtime.subprocess.Popen') as popen:
            manager.start('honest', 10, 'full', baseline)
        args = popen.call_args.args[0]
        self.assertIn('--mode', args)
        self.assertEqual(args[args.index('--mode') + 1], 'full')
        self.assertIn('--baseline-run', args)
        self.assertEqual(args[args.index('--baseline-run') + 1], baseline)

    def test_unavailable_baseline_is_rejected_before_launch(self):
        manager = runtime.RunManager()
        with patch('pathlib.Path.is_file', return_value=True), \
             patch('dashboard.services.runtime.list_compatible_baselines',
                   return_value=['experiments/baseline_full_valid']), \
             patch('dashboard.services.runtime.subprocess.Popen') as popen:
            with self.assertRaisesRegex(ValueError, 'Baseline'):
                manager.start('honest', 10, 'smoke', 'experiments/baseline_full_unknown')
            popen.assert_not_called()

    def test_poisoning_stays_one_round_even_if_full_is_requested(self):
        from types import SimpleNamespace
        import tempfile
        manager = runtime.RunManager()
        baseline = 'experiments/baseline_full_selected'
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(runtime, 'EXPERIMENTS', Path(temporary)), \
             patch('pathlib.Path.is_file', return_value=True), \
             patch('dashboard.services.runtime.list_compatible_baselines', return_value=[baseline]), \
             patch('dashboard.services.runtime.subprocess.run', return_value=SimpleNamespace(returncode=0)), \
             patch('dashboard.services.runtime.subprocess.Popen') as popen:
            manager.start('poison_before_commit', 10, 'full', baseline)
        args = popen.call_args.args[0]
        self.assertEqual(args[args.index('--mode') + 1], 'smoke')
        self.assertIn('--attack', args)
        self.assertEqual(manager.run_mode, 'smoke')


if __name__ == '__main__':
    unittest.main()
