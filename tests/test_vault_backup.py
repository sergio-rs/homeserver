"""Backrest backs up Vaultwarden's consistent copies, never its live database."""
import copy
import fnmatch
import json
import runpy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
vault = runpy.run_path(str(ROOT / 'scripts/backrest-vault.py'))
LIVE = '/sources/appdata/vaultwarden/data'


def excluded(path, excludes):
    return any(fnmatch.fnmatch(path, pattern) or path.startswith(pattern.rstrip('*') + '/') for pattern in excludes)


class VaultBackupTests(unittest.TestCase):
    def test_both_appdata_plans_skip_the_live_database_and_keep_the_rest(self):
        config = {'plans': [
            {'id': 'appdata', 'excludes': ['/custom'], 'hooks': [{'custom': True}]},
            {'id': 'appdata-drive'},
            {'id': 'galego', 'paths': ['/sources/galego']}]}
        galego = copy.deepcopy(config['plans'][2])
        vault['update'](config)
        for plan in config['plans'][:2]:
            with self.subTest(plan['id']):
                for name in ('db.sqlite3', 'db.sqlite3-wal', 'db.sqlite3-shm', 'icon_cache/x.png'):
                    self.assertTrue(excluded(f'{LIVE}/{name}', plan['excludes']), name)
                for kept in (f'{LIVE}/attachments/a/b', f'{LIVE}/rsa_key.pem',
                             '/sources/appdata/vaultwarden/backups/db_20261114_183042.sqlite3'):
                    self.assertFalse(excluded(kept, plan['excludes']), kept)
        self.assertIn('/custom', config['plans'][0]['excludes'])
        self.assertEqual(config['plans'][0]['hooks'], [{'custom': True}])
        self.assertEqual(config['plans'][2], galego)
        before = copy.deepcopy(config)
        vault['update'](config)
        self.assertEqual(config, before)

    def test_a_new_backrest_config_has_the_same_excludes(self):
        template = json.loads((ROOT / 'config/backrest/config.template.json').read_text())
        appdata = next(plan for plan in template['plans'] if plan['id'] == 'appdata')
        for value in vault['EXCLUDES']:
            self.assertIn(value, appdata['excludes'])


if __name__ == '__main__':
    unittest.main()
