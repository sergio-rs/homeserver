"""The media-drive repository must be added without disturbing existing repos and plans."""
import copy
import runpy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
drive = runpy.run_path(str(ROOT / 'scripts/backrest-drive.py'))
MOUNTS = ['/config', '/sources/galego', '/sources/reading/books', '/sources/reading/nonfiction',
          '/sources/manga/manga']


class BackupDriveTests(unittest.TestCase):
    def test_adds_repo_and_plans_once_and_preserves_existing(self):
        config = {'repos': [{'id': 'local-nvme', 'uri': '/repos/local-nvme', 'guid': 'abc',
                             'password': 'secret', 'autoUnlock': True}],
                  'plans': [{'id': 'personal-drive', 'repo': 'local-nvme', 'paths': ['/sources/drive']},
                            {'id': 'appdata', 'repo': 'local-nvme', 'paths': ['/sources/appdata'],
                             'excludes': ['/custom'], 'hooks': [{'custom': True}]}]}
        original = copy.deepcopy(config)
        drive['update'](config, MOUNTS)
        self.assertEqual(config['repos'][0], original['repos'][0])
        self.assertEqual(config['plans'][:2], original['plans'])
        repo = config['repos'][1]
        self.assertEqual((repo['id'], repo['uri'], repo['password']),
                         ('media-drive', '/repos-drive/media-drive', 'secret'))
        self.assertNotIn('guid', repo)
        copied = next(plan for plan in config['plans'] if plan['id'] == 'appdata-drive')
        self.assertEqual(copied, {**original['plans'][1], 'id': 'appdata-drive', 'repo': 'media-drive'})
        personal = next(plan for plan in config['plans'] if plan['id'] == 'personal-drive-copy')
        self.assertEqual(personal, {**original['plans'][0], 'id': 'personal-drive-copy', 'repo': 'media-drive'})
        pictures = next(plan for plan in config['plans'] if plan['id'] == 'pictures')
        self.assertEqual((pictures['repo'], pictures['paths']), ('media-drive', ['/sources/pictures']))
        galego = next(plan for plan in config['plans'] if plan['id'] == 'galego')
        self.assertEqual((galego['repo'], galego['paths'], galego['retention']),
                         ('media-drive', ['/sources/galego'], {'policyKeepAll': True}))
        self.assertIn('*.part', galego['iexcludes'])
        reading = next(plan for plan in config['plans'] if plan['id'] == 'reading')
        self.assertEqual((reading['repo'], reading['paths'], reading['schedule'], reading['excludes']),
                         ('media-drive', ['/sources/reading'], drive['SCHEDULE'], []))
        manga = next(plan for plan in config['plans'] if plan['id'] == 'manga')
        self.assertEqual((manga['repo'], manga['paths']), ('media-drive', ['/sources/manga']))
        # Off until the disk has room, and no monthly snapshots holding replaced volumes.
        self.assertTrue(manga['schedule']['disabled'])
        self.assertEqual(manga['retention'], {'policyTimeBucketed': {'daily': 7, 'weekly': 4}})
        before = copy.deepcopy(config)
        drive['update'](config, MOUNTS)
        self.assertEqual(config, before)


    def test_no_plan_for_a_folder_that_is_not_mounted(self):
        config = {'repos': [{'id': 'local-nvme', 'uri': '/repos/local-nvme', 'password': 's'}],
                  'plans': [{'id': 'appdata', 'repo': 'local-nvme', 'paths': ['/sources/appdata']}]}
        drive['update'](config, ['/config', '/sources/appdata', '/sources/galego-old'])
        self.assertEqual([plan['id'] for plan in config['plans']], ['appdata', 'appdata-drive', 'pictures'])

    def test_books_alone_make_the_reading_plan(self):
        config = {'repos': [{'id': 'local-nvme', 'uri': '/repos/local-nvme', 'password': 's'}],
                  'plans': [{'id': 'appdata', 'repo': 'local-nvme', 'paths': ['/sources/appdata']}]}
        drive['update'](config, ['/sources/reading/books'])
        self.assertEqual(config['plans'][-1]['paths'], ['/sources/reading'])

    def test_own_folders_join_the_reading_plan_when_mounted(self):
        config = {'repos': [{'id': 'local-nvme', 'uri': '/repos/local-nvme', 'password': 's'}],
                  'plans': [{'id': 'appdata', 'repo': 'local-nvme', 'paths': ['/sources/appdata']}]}
        own = {'reading': {'paths': ['/sources/notes', '/sources/unmounted'], 'excludes': ['/sources/notes/cache']}}
        drive['update'](config, ['/sources/reading/books', '/sources/notes/2026'], own)
        reading = config['plans'][-1]
        self.assertEqual((reading['id'], reading['paths'], reading['excludes']),
                         ('reading', ['/sources/reading', '/sources/notes'], ['/sources/notes/cache']))


if __name__ == '__main__':
    unittest.main()
