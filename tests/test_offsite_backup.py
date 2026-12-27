"""The offsite repository: Backrest's config for a repository that only takes additions, and what
doctor and the phone say about the age of its newest copy."""
import copy
import runpy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
config = runpy.run_path(str(ROOT / 'scripts/backrest-offsite.py'))
offsite = runpy.run_path(str(ROOT / 'scripts/offsite-backup.py'))
URL = 'rest:http://backup.example.ts.net:8000/homeserver/'
DAY = 86400
NOW = 1_800_000_000


def backrest_config():
    return {'repos': [{'id': 'local-nvme', 'uri': '/repos/local-nvme', 'guid': 'abc', 'password': 'secret',
                       'prunePolicy': {'schedule': {'maxFrequencyDays': 7}}}],
            'plans': [{'id': 'appdata', 'repo': 'local-nvme', 'paths': ['/sources/appdata'], 'excludes': ['/custom'],
                       'schedule': {'maxFrequencyHours': 24}, 'retention': {'policyTimeBucketed': {'daily': 7}},
                       'hooks': [{'custom': True}]},
                      {'id': 'galego', 'repo': 'media-drive', 'paths': ['/sources/galego']}]}


class ConfigTests(unittest.TestCase):
    def test_adds_the_repository_and_its_plans_once_and_leaves_the_rest(self):
        made = backrest_config()
        original = copy.deepcopy(made)
        config['update'](made, URL, 'homeserver', 'p1')
        self.assertEqual(made['repos'][0], original['repos'][0])
        self.assertEqual(made['plans'][:2], original['plans'])
        repo = made['repos'][1]
        self.assertEqual((repo['id'], repo['uri'], repo['password']), ('offsite', URL, 'secret'))
        self.assertEqual(repo['env'], ['RESTIC_REST_PASSWORD=p1', 'RESTIC_REST_USERNAME=homeserver'])
        self.assertNotIn('guid', repo)
        # Only the plans that exist here, out of the default three; another repository's stay out.
        self.assertEqual([plan['id'] for plan in made['plans']], ['appdata', 'galego', 'appdata-offsite'])
        plan = made['plans'][2]
        self.assertEqual((plan['repo'], plan['paths'], plan['excludes'], plan['hooks']),
                         ('offsite', ['/sources/appdata'], ['/custom'], [{'custom': True}]))
        before = copy.deepcopy(made)
        config['update'](made, URL, 'homeserver', 'p1')
        self.assertEqual(made, before)

    def test_nothing_in_it_deletes_from_a_repository_that_refuses_deletes(self):
        made = backrest_config()
        config['update'](made, URL, 'homeserver', 'p1')
        self.assertEqual(made['repos'][1]['prunePolicy'], {'schedule': {'disabled': True}})
        self.assertEqual(made['plans'][2]['retention'], {'policyKeepAll': True})
        self.assertTrue(made['repos'][1]['checkPolicy']['structureOnly'])

    def test_a_new_password_or_address_replaces_the_old_one(self):
        made = backrest_config()
        config['update'](made, URL, 'homeserver', 'p1')
        made['repos'][1]['env'].append('RCLONE_X=kept')
        config['update'](made, URL.replace('8000', '8443'), 'homeserver', 'p2')
        self.assertEqual(made['repos'][1]['uri'], URL.replace('8000', '8443'))
        self.assertEqual(made['repos'][1]['env'], ['RCLONE_X=kept', 'RESTIC_REST_PASSWORD=p2', 'RESTIC_REST_USERNAME=homeserver'])
        self.assertEqual(len(made['repos']), 2)

    def test_a_server_without_the_first_repository_uses_the_password_of_the_one_it_has(self):
        made = {'repos': [{'id': 'media-drive', 'uri': '/repos-drive/media-drive', 'password': 'secret'}],
                'plans': [{'id': 'appdata-drive', 'repo': 'media-drive', 'paths': ['/sources/appdata']}]}
        config['update'](made, URL, 'homeserver', 'p1', 'appdata-drive')
        self.assertEqual(made['repos'][1]['password'], 'secret')
        self.assertEqual(made['plans'][1]['id'], 'appdata-drive-offsite')

    def test_the_plans_setting_picks_which_are_copied(self):
        made = backrest_config()
        config['update'](made, URL, 'homeserver', 'p1', 'galego, missing')
        self.assertEqual([plan['id'] for plan in made['plans'] if plan['repo'] == 'offsite'], ['galego-offsite'])

    def test_a_login_in_the_address_or_a_missing_one_is_refused(self):
        for url, user, password in (('rest:http://u:p@host:8000/u/', 'u', 'p'), ('/srv/somewhere', 'u', 'p'),
                                    (URL, '', 'p'), (URL, 'u', '')):
            with self.subTest(url=url, user=user), self.assertRaises(SystemExit):
                config['update'](backrest_config(), url, user, password)


class RemoteTests(unittest.TestCase):
    """make backup-remote: the second disk's repository, at an address on another machine."""
    def made(self):
        return {'repos': [{'id': 'media-drive', 'uri': '/repos-drive/media-drive', 'guid': 'abc', 'password': 'secret',
                           'autoInitialize': True, 'prunePolicy': {'schedule': {'maxFrequencyDays': 7}}, 'checkPolicy': {'x': 1}},
                          {'id': 'offsite', 'uri': URL}],
                'plans': [{'id': 'appdata-drive', 'repo': 'media-drive', 'retention': {'policyTimeBucketed': {'daily': 7}}},
                          {'id': 'other', 'repo': 'offsite', 'retention': {'policyTimeBucketed': {'daily': 7}}}]}

    def test_it_is_the_same_repository_and_nothing_deletes_from_it(self):
        made, before = self.made(), self.made()
        config['remote'](made, URL, 'homeserver', 'p1')
        repo = made['repos'][0]
        self.assertEqual((repo['uri'], repo['guid'], repo['password'], repo['checkPolicy']), (URL, 'abc', 'secret', {'x': 1}))
        self.assertEqual(repo['env'], ['RESTIC_REST_PASSWORD=p1', 'RESTIC_REST_USERNAME=homeserver'])
        self.assertFalse(repo['autoInitialize'])
        self.assertEqual(repo['prunePolicy'], {'schedule': {'disabled': True}})
        self.assertEqual(made['plans'][0]['retention'], {'policyKeepAll': True})
        self.assertEqual((made['repos'][1], made['plans'][1]), (before['repos'][1], before['plans'][1]))
        again = copy.deepcopy(made)
        config['remote'](again, URL, 'homeserver', 'p1')
        self.assertEqual(again, made)

    def test_a_plan_added_later_keeps_everything_too(self):
        drive = runpy.run_path(str(ROOT / 'scripts/backrest-drive.py'))
        made = self.made()
        made['plans'].append({'id': 'appdata', 'repo': 'offsite', 'paths': ['/sources/appdata']})
        config['remote'](made, URL, 'homeserver', 'p1')
        drive['update'](made, ['/sources/manga'])
        self.assertEqual({plan['id']: plan['retention'] for plan in made['plans'] if plan['repo'] == 'media-drive'},
                         {name: {'policyKeepAll': True} for name in ('appdata-drive', 'pictures', 'manga')})

    def test_the_emulation_plans_added_later_too(self):
        emulation = runpy.run_path(str(ROOT / 'scripts/backrest-emulation.py'))
        here, there = self.made(), self.made()
        config['remote'](there, URL, 'homeserver', 'p1')
        for made, retention in ((here, {'policyTimeBucketed': {'daily': 7, 'weekly': 4, 'monthly': 6}}), (there, {'policyKeepAll': True})):
            emulation['update'](made)
            self.assertEqual([plan['retention'] for plan in made['plans'] if plan['id'].startswith('emulation-')], [retention] * 2)

    def test_it_wants_the_repository_and_a_login(self):
        with self.assertRaises(SystemExit):
            config['remote']({'repos': [], 'plans': []}, URL, 'u', 'p')
        with self.assertRaises(SystemExit) as stopped:
            config['remote'](self.made(), URL, 'u', '')
        self.assertIn('BACKUP_REMOTE_PASSWORD', str(stopped.exception))


def api(ended, plans=('appdata-offsite', 'personal-drive-offsite')):
    """Backrest with these plans, each with one finished backup at ended[plan] (None: only a failed one)."""
    def call(method, payload, env):
        if method == 'GetConfig':
            return {'plans': [{'id': plan, 'repo': 'offsite'} for plan in plans] + [{'id': 'appdata', 'repo': 'local-nvme'}]}
        at = ended.get(payload['selector']['planId'])
        return {'operations': [
            {'operationBackup': {}, 'status': 'STATUS_ERROR', 'unixTimeEndMs': str((NOW - 60) * 1000)},
            {'operationRunHook': {}, 'status': 'STATUS_SUCCESS', 'unixTimeEndMs': str(NOW * 1000)},
            {'operationBackup': {}, 'status': 'STATUS_PENDING'},
            *([{'operationBackup': {}, 'status': 'STATUS_SUCCESS', 'unixTimeEndMs': str(int(at * 1000))}] if at else [])]}
    return call


def down(method, payload, env):
    raise OSError('connection refused')


ENV = {'OFFSITE_REPO_URL': URL, 'OFFSITE_REPO_USER': 'homeserver', 'OFFSITE_REPO_PASSWORD': 'p'}


class AgeTests(unittest.TestCase):
    def test_the_plan_furthest_behind_decides_the_age(self):
        found = offsite['report'](ENV, NOW, api({'appdata-offsite': NOW - 3600, 'personal-drive-offsite': NOW - 2 * DAY}))
        self.assertEqual((found['age'], found['stale']), (2 * DAY, False))
        found = offsite['report'](ENV, NOW, api({'appdata-offsite': NOW - 3600, 'personal-drive-offsite': NOW - 4 * DAY}))
        self.assertEqual((found['age'], found['stale']), (4 * DAY, True))

    def test_the_limit_comes_from_the_setting(self):
        ended = {'appdata-offsite': NOW - 4 * DAY, 'personal-drive-offsite': NOW - 4 * DAY}
        self.assertFalse(offsite['report']({**ENV, 'OFFSITE_MAX_AGE_DAYS': '7'}, NOW, api(ended))['stale'])

    def test_a_failed_or_pending_backup_is_no_copy(self):
        found = offsite['report'](ENV, NOW, api({'appdata-offsite': NOW - 3600}))
        self.assertEqual((found['plans']['personal-drive-offsite'], found['age'], found['stale']), (None, None, True))

    def test_doctor_says_nothing_until_an_address_is_set(self):
        self.assertEqual(offsite['problems']({}, NOW, down), [])
        self.assertEqual(offsite['problems']({'OFFSITE_REPO_USER': 'homeserver'}, NOW, down), [])

    def test_doctor_reports_the_age_and_warns_past_the_limit(self):
        level, message, _ = offsite['problems'](ENV, NOW, api({'appdata-offsite': NOW - 7 * 3600, 'personal-drive-offsite': NOW - 3600}))[0]
        self.assertEqual((level, message), ('info', 'Offsite copy: the last one finished 7 h ago'))
        level, message, _ = offsite['problems'](ENV, NOW, api({'appdata-offsite': NOW - 5 * DAY, 'personal-drive-offsite': NOW}))[0]
        self.assertEqual((level, message), ('warn', 'Offsite copy: the last one finished 5 days ago (the limit is 3 days)'))

    def test_doctor_names_what_is_missing(self):
        level, message, fix = offsite['problems']({'OFFSITE_REPO_URL': URL, 'OFFSITE_REPO_USER': 'homeserver'}, NOW, down)[0]
        self.assertEqual(level, 'warn')
        self.assertIn('OFFSITE_REPO_PASSWORD not set yet', message)
        self.assertIn('./homeserver env set OFFSITE_REPO_PASSWORD -', fix)
        self.assertEqual(offsite['problems'](ENV, NOW, api({}, plans=()))[0][2], 'make backup-offsite')
        self.assertIn('never finished one', offsite['problems'](ENV, NOW, api({'appdata-offsite': NOW}))[0][1])
        self.assertIn("Backrest doesn't answer", offsite['problems'](ENV, NOW, down)[0][1])
        self.assertTrue(all(level != 'error' for level, _, _ in offsite['problems'](ENV, NOW, down)))  # never blocks ./homeserver up


class WatchTests(unittest.TestCase):
    def run_watch(self, ended, state, now=NOW, call=None):
        return offsite['watch_plan'](offsite['report'](ENV, now, call or api(ended)), state, now, 3 * DAY)

    def test_one_alert_when_it_falls_behind_and_one_when_it_is_back(self):
        fresh = {'appdata-offsite': NOW - 3600, 'personal-drive-offsite': NOW - 3600}
        old = {'appdata-offsite': NOW - 4 * DAY, 'personal-drive-offsite': NOW - 3600}
        alerts, state = self.run_watch(fresh, {})
        self.assertEqual(alerts, [])
        alerts, state = self.run_watch(old, state)
        self.assertEqual([(a['title'], a['priority'], a['sequence_id']) for a in alerts],
                         [('The offsite backup is behind', 4, 'offsite-backup')])
        self.assertIn('finished 4 days ago', alerts[0]['message'])
        alerts, state = self.run_watch(old, state)
        self.assertEqual(alerts, [])
        alerts, state = self.run_watch(fresh, state)
        self.assertEqual([(a['title'], a['sequence_id']) for a in alerts], [('The offsite backup works again', 'offsite-backup')])
        self.assertEqual(self.run_watch(fresh, state)[0], [])

    def test_a_new_repository_has_the_limit_to_make_its_first_copy(self):
        alerts, state = self.run_watch({}, {})
        self.assertEqual(alerts, [])
        alerts, state = self.run_watch({}, state, now=NOW + 2 * DAY)
        self.assertEqual(alerts, [])
        alerts, state = self.run_watch({}, state, now=NOW + 4 * DAY)
        self.assertIn('No offsite copy has finished yet', alerts[0]['message'])

    def test_backrest_down_for_days_is_an_alert_too(self):
        alerts, state = self.run_watch({}, {}, call=down)
        self.assertEqual(alerts, [])
        alerts, _ = self.run_watch({}, state, now=NOW + 4 * DAY, call=down)
        self.assertIn("Backrest doesn't answer", alerts[0]['message'])


if __name__ == '__main__':
    unittest.main()
