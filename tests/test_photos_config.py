"""Photo setup must preserve existing backup plans, select usable Docker addresses and turn on
Immich's recognition features and hardware video transcoding."""
import copy
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
backup = runpy.run_path(str(ROOT / 'scripts/backrest-photos.py'))
arr = runpy.run_path(str(ROOT / 'scripts/arr-init.py'))
photos = runpy.run_path(str(ROOT / 'scripts/photos-init.py'))


class PhotosConfigTests(unittest.TestCase):
    def test_backup_update_preserves_other_plans_and_existing_custom_settings(self):
        config = {'plans': [
            {'id': 'personal-drive', 'paths': ['/photos'], 'hooks': [{'custom': True}]},
            {'id': 'appdata', 'retention': {'daily': 30}, 'excludes': ['/custom'],
             'hooks': [{'custom': True}]}]}
        personal = copy.deepcopy(config['plans'][0])
        backup['update'](config)
        self.assertEqual(config['plans'][0], personal)
        self.assertEqual(config['plans'][1]['retention'], {'daily': 30})
        self.assertIn('/custom', config['plans'][1]['excludes'])
        self.assertIn({'custom': True}, config['plans'][1]['hooks'])
        self.assertIn('/sources/appdata/immich/postgres', config['plans'][1]['excludes'])
        self.assertEqual(config['plans'][1]['hooks'][-1]['onError'], 'ON_ERROR_FATAL')
        before = copy.deepcopy(config)
        backup['update'](config)
        self.assertEqual(config, before)

    def test_backup_update_covers_the_second_disk_plan_when_it_is_the_only_one(self):
        config = {'plans': [{'id': 'appdata-drive'}, {'id': 'personal-drive-copy'}]}
        backup['update'](config)
        self.assertEqual(config['plans'][0]['hooks'][-1]['actionCommand'], {'command': '/hooks/immich-dump.sh'})
        self.assertEqual(config['plans'][1], {'id': 'personal-drive-copy'})

    def test_multiple_networks_selects_proxy_without_concatenating_addresses(self):
        function = arr['container_ip']
        for networks, expected in [
            ({'database': {'IPAddress': '172.20.0.2'}, 'proxy': {'IPAddress': '172.18.0.2'}}, '172.18.0.2'),
            ({'single': {'IPAddress': '172.20.0.3'}}, '172.20.0.3'),
        ]:
            with patch.object(arr['subprocess'], 'run', return_value=SimpleNamespace(stdout=json.dumps(networks))):
                self.assertEqual(function('service'), expected)
        with patch.object(arr['subprocess'], 'run', return_value=SimpleNamespace(stdout='{}')):
            with self.assertRaises(SystemExit):
                function('stopped')

    def test_a_friends_kavita_and_the_mangas_are_found_on_two_networks(self):
        """Joined together, both addresses are no address: no friend got or lost their books (31 Dec 2026)."""
        both = {'internal': {'IPAddress': '172.20.0.2'}, 'proxy': {'IPAddress': '172.18.0.2'}}
        for script in ('jellyfin-user', 'manga-init'):
            module = runpy.run_path(str(ROOT / f'scripts/{script}.py'))
            for networks, expected in ((both, '172.18.0.2'), ({'own': {'IPAddress': '172.20.0.3'}}, '172.20.0.3'), ({'proxy': {'IPAddress': ''}}, '')):
                with self.subTest(script=script, networks=networks), patch.object(
                        module['subprocess'], 'run', return_value=SimpleNamespace(returncode=0, stdout=json.dumps(networks))):
                    self.assertEqual(module['container_ip']('kavita'), expected)

    def test_setup_turns_on_recognition_and_quick_sync_on_the_intel_node(self):
        def config():
            return {'server': {'externalDomain': '', 'publicUsers': True},
                    'machineLearning': {'clip': {'enabled': True},
                                        'facialRecognition': {'enabled': False, 'minFaces': 3},
                                        'ocr': {'enabled': False, 'modelName': 'PP-OCRv5_mobile'}},
                    'ffmpeg': {'accel': 'disabled', 'preferredHwDevice': 'auto', 'crf': 23}}
        with tempfile.TemporaryDirectory() as folder:
            node = Path(folder).resolve() / 'renderD129'
            node.touch()
            link = node.parent / 'pci-0000:00:02.0-render'
            link.symlink_to(node)
            done = photos['settings'](config(), {'TS_TAILNET': 'example.ts.net', 'QSV_DEVICE': str(link)})
            self.assertEqual(done['server'], {'externalDomain': 'https://photos.example.ts.net', 'publicUsers': True})
            self.assertEqual(done['machineLearning']['facialRecognition'], {'enabled': True, 'minFaces': 3})
            self.assertEqual(done['machineLearning']['ocr'], {'enabled': True, 'modelName': 'PP-OCRv5_mobile'})
            self.assertEqual(done['ffmpeg'], {'accel': 'qsv', 'preferredHwDevice': str(node), 'crf': 23})
            # The same node on an AMD chip: VA-API.
            vendor = Path(folder) / 'drm/renderD129/device/vendor'
            vendor.parent.mkdir(parents=True)
            vendor.write_text('0x1002\n')
            amd = photos['settings'](config(), {'TS_TAILNET': 'example.ts.net', 'QSV_DEVICE': str(link)}, folder + '/drm')
            self.assertEqual(amd['ffmpeg'], {'accel': 'vaapi', 'preferredHwDevice': str(node), 'crf': 23})
            # No graphics chip: the video settings stay as they are.
            for env in ({'TS_TAILNET': 'example.ts.net'},
                        {'TS_TAILNET': 'example.ts.net', 'QSV_DEVICE': folder + '/missing'}):
                self.assertEqual(photos['settings'](config(), env)['ffmpeg'], config()['ffmpeg'])


if __name__ == '__main__':
    unittest.main()
