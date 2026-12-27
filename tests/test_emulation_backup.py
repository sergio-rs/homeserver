import copy
import runpy
import unittest
from pathlib import Path

update = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/backrest-emulation.py'))['update']


class EmulationBackupTests(unittest.TestCase):
    def test_preserves_existing_plans_and_adds_only_separate_disk_targets(self):
        existing = {'id': 'appdata', 'repo': 'local-nvme', 'hooks': [{'preserve': True}]}
        config = {'repos': [{'id': 'media-drive'}], 'plans': [copy.deepcopy(existing)]}
        update(config)
        self.assertEqual(config['plans'][0], existing)
        self.assertEqual(len(config['plans']), 3)
        for plan in config['plans'][1:]:
            self.assertEqual(plan['repo'], 'media-drive')
            self.assertTrue(plan['schedule']['disabled'])
            self.assertNotIn('/sources/emulation/incoming', plan['paths'])
        after = copy.deepcopy(config)
        update(config)
        self.assertEqual(config, after)

    def test_missing_backup_disk_does_not_mutate_config(self):
        config = {'repos': [{'id': 'local-nvme'}], 'plans': []}
        before = copy.deepcopy(config)
        with self.assertRaises(ValueError):
            update(config)
        self.assertEqual(config, before)
