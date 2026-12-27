"""The phone hears about a backup that failed or fell behind, once, and when it works again."""
import runpy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
watch = runpy.run_path(str(ROOT / 'scripts/backup-watch.py'))
DAY = 86400
NOW = 1_800_000_000


def op(kind, status, ended=None, message=''):
    return {kind: {}, 'status': status, 'displayMessage': message,
            **({'unixTimeEndMs': str(int(ended * 1000))} if ended else {})}


def api(runs, maintenance=()):
    """Backrest with one plan per key of runs, each with those operations, next to a plan whose
    schedule is off and an offsite one, both with only a failed backup."""
    failed = [op('operationBackup', 'STATUS_ERROR', NOW - 60, 'never mind')]

    def call(method, payload, env):
        if method == 'GetConfig':
            return {'repos': [{'id': 'media-drive', 'guid': 'g1'}, {'id': 'offsite', 'guid': 'g2'}],
                    'plans': [{'id': plan, 'repo': 'media-drive', 'schedule': {'maxFrequencyHours': 24}} for plan in runs]
                    + [{'id': 'pictures', 'repo': 'media-drive', 'schedule': {'disabled': True}},
                       {'id': 'appdata-offsite', 'repo': 'offsite', 'schedule': {'cron': '30 2 * * *'}}]}
        plan = payload['selector']['planId']
        if plan == '_system_':
            return {'operations': list(maintenance) if payload['selector']['repoGuid'] == 'g1' else failed}
        return {'operations': runs.get(plan, failed) + [op('operationBackup', 'STATUS_PENDING')]}
    return call


def down(method, payload, env):
    raise OSError('connection refused')


def good(ended):
    return [op('operationBackup', 'STATUS_SUCCESS', ended), op('operationForget', 'STATUS_ERROR', ended + 5)]


class WatchTests(unittest.TestCase):
    def run_watch(self, call, state, now=NOW):
        return watch['watch_plans'](watch['report']({}, call), state, now, 2 * DAY, {'TS_TAILNET': 'example.ts.net'})

    def test_only_scheduled_plans_of_the_repositories_at_home_are_watched(self):
        found = watch['report']({}, api({'appdata': good(NOW - 3600)}))
        self.assertEqual(found, {'plans': {'appdata': NOW - 3600}, 'failed': {}, 'unknown': None})

    def test_a_failed_backup_alerts_at_once_with_its_error_and_is_not_repeated(self):
        runs = {'appdata': good(NOW - DAY) + [op('operationBackup', 'STATUS_ERROR', NOW - 60, 'snapshot start hook: fatal\nmore')],
                'photos': good(NOW - 3600)}
        alerts, state = self.run_watch(api(runs), {})
        self.assertEqual([(a['title'], a['priority'], a['sequence_id'], a['click']) for a in alerts],
                         [('A backup failed', 4, 'backup-watch', 'https://backup.example.ts.net')])
        self.assertIn('- appdata failed: snapshot start hook: fatal\n', alerts[0]['message'])
        self.assertNotIn('photos', alerts[0]['message'])
        self.assertEqual(self.run_watch(api(runs), state, NOW + 3600)[0], [])

    def test_a_backup_after_the_failed_one_ends_the_alert(self):
        runs = {'appdata': [op('operationBackup', 'STATUS_ERROR', NOW - 60, 'boom')]}
        _, state = self.run_watch(api(runs), {})
        runs['appdata'] += [op('operationBackup', 'STATUS_WARNING', NOW, 'a file could not be read')]
        alerts, state = self.run_watch(api(runs), state)
        self.assertEqual([(a['title'], a['priority'], a['sequence_id']) for a in alerts],
                         [('The backups work again', 2, 'backup-watch')])
        self.assertEqual(self.run_watch(api(runs), state)[0], [])

    def test_a_plan_without_a_backup_within_the_limit_is_behind(self):
        runs = {'appdata': good(NOW - 3 * DAY), 'photos': good(NOW - DAY)}
        alerts, state = self.run_watch(api(runs), {})
        self.assertEqual(alerts[0]['title'], 'The backups are behind')
        self.assertIn('- appdata: its last backup finished 3 days ago\n', alerts[0]['message'])
        self.assertNotIn('photos', alerts[0]['message'])
        # A second plan falling behind is said too, in the message that replaces the first.
        alerts, state = self.run_watch(api(runs), state, NOW + 2 * DAY)
        self.assertIn('- photos: its last backup finished 3 days ago\n', alerts[0]['message'])
        self.assertEqual(state['alerted'], ['appdata', 'photos'])

    def test_a_new_plan_has_the_limit_to_make_its_first_backup(self):
        runs = {'appdata': [op('operationBackup', 'STATUS_INPROGRESS')]}
        alerts, state = self.run_watch(api(runs), {})
        self.assertEqual(alerts, [])
        alerts, state = self.run_watch(api(runs), state, NOW + 2 * DAY + 60)
        self.assertIn('- appdata: no backup has finished yet\n', alerts[0]['message'])

    def test_a_failed_check_or_prune_of_a_repository_alerts(self):
        maintenance = [op('operationPrune', 'STATUS_SUCCESS', NOW - 60), op('operationCheck', 'STATUS_SUCCESS', NOW - DAY),
                       op('operationCheck', 'STATUS_ERROR', NOW - 60, 'pack 1a2b: damaged')]
        alerts, _ = self.run_watch(api({'appdata': good(NOW - 3600)}, maintenance), {})
        self.assertEqual(alerts[0]['title'], 'A backup failed')
        self.assertIn('- the check of media-drive failed: pack 1a2b: damaged\n', alerts[0]['message'])

    def test_backrest_not_answering_alerts_only_once_it_lasts_past_the_limit(self):
        _, state = self.run_watch(api({'appdata': good(NOW - 3600)}), {})
        alerts, state = self.run_watch(down, state, NOW + 3600)   # an update restarts it: quiet
        self.assertEqual(alerts, [])
        alerts, state = self.run_watch(down, state, NOW + 3 * DAY)
        self.assertIn("Backrest doesn't answer", alerts[0]['message'])
        self.assertEqual(self.run_watch(down, state, NOW + 4 * DAY)[0], [])
        alerts, state = self.run_watch(api({'appdata': good(NOW + 4 * DAY)}), state, NOW + 4 * DAY + 60)
        self.assertEqual(alerts[0]['title'], 'The backups work again')
        self.assertEqual(state['silent'], None)

    def test_an_alert_stands_while_backrest_restarts(self):
        runs = {'appdata': [op('operationBackup', 'STATUS_ERROR', NOW - 60, 'boom')]}
        _, state = self.run_watch(api(runs), {})
        alerts, state = self.run_watch(down, state, NOW + 60)
        self.assertEqual((alerts, state['alerted']), ([], ['appdata']))
        self.assertEqual(self.run_watch(api(runs), state, NOW + 120)[0], [])

    def test_the_limit_comes_from_the_setting(self):
        self.assertEqual(watch['max_age']({}), 2 * DAY)
        self.assertEqual(watch['max_age']({'BACKUP_MAX_AGE_DAYS': '5'}), 5 * DAY)


if __name__ == '__main__':
    unittest.main()
