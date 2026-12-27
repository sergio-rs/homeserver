"""The phone hears about a bank that stopped syncing in Sure, once, and when it syncs again; and
once before a bank's consent ends."""
import json
import os
import runpy
import subprocess
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ['TZ'] = 'Europe/Madrid'
time.tzset()
watch = runpy.run_path(str(ROOT / 'scripts/bank-watch.py'))
DAY = 86400
NOW = int(time.mktime((2027, 3, 5, 16, 0, 0, 0, 0, -1)))
ERROR = 'A communication error occurred with the bank.'


def bank(name, synced=NOW - 3600, expires=NOW + 90 * DAY, error=None, since=NOW - 30 * DAY):
    return {'id': f'id-{name}', 'name': name, 'since': since, 'expires': expires, 'synced': synced, 'error': error}


class WatchTests(unittest.TestCase):
    def run_watch(self, banks, state, now=NOW, limit=DAY):
        return watch['watch_banks'](banks, state, now, limit, 7 * DAY, {'TS_TAILNET': 'example.ts.net'})

    def test_one_failed_sync_is_noise(self):
        banks = [bank('Birch Bank', synced=NOW - 16 * 3600, error=ERROR), bank('Cedar Bank')]
        self.assertEqual(self.run_watch(banks, {}), ([], {'alerted': [], 'warned': {}}))

    def test_two_syncs_a_day_apart_that_finish_minutes_later_are_on_time(self):
        self.assertEqual(self.run_watch([bank('Birch Bank', synced=NOW - DAY - 600)], {})[0], [])

    def test_a_bank_without_a_sync_for_more_than_a_day_alerts_once_and_says_what_to_do(self):
        banks = [bank('Alder Bank', synced=NOW - 10 * DAY, error=ERROR + '\nmore'), bank('Cedar Bank')]
        alerts, state = self.run_watch(banks, {})
        self.assertEqual([(a['title'], a['priority'], a['group'], a['sequence_id'], a['click']) for a in alerts],
                         [('Alder Bank stopped syncing', 4, 'problems', 'bank-watch', 'https://finance.example.ts.net/accounts')])
        self.assertEqual(alerts[0]['message'], f'- Alder Bank: its last sync finished 10 days ago ({ERROR})\n'
                         'Open the accounts page in Sure and press Reconnect on it.')
        self.assertEqual(self.run_watch(banks, state, NOW + 3600)[0], [])

    def test_a_second_bank_is_said_in_the_message_that_replaces_the_first(self):
        banks = [bank('Alder Bank', synced=NOW - 10 * DAY, error=ERROR), bank('Cedar Bank')]
        _, state = self.run_watch(banks, {})
        banks[1] = bank('Cedar Bank', synced=NOW - 2 * DAY, error=ERROR)
        alerts, state = self.run_watch(banks, state)
        self.assertEqual((alerts[0]['title'], alerts[0]['sequence_id']), ('2 banks stopped syncing', 'bank-watch'))
        self.assertIn('- Cedar Bank: its last sync finished 2 days ago', alerts[0]['message'])
        self.assertIn('press Reconnect on each.', alerts[0]['message'])
        self.assertEqual(state['alerted'], ['id-Alder Bank', 'id-Cedar Bank'])

    def test_the_alert_ends_when_every_bank_syncs_again(self):
        _, state = self.run_watch([bank('Alder Bank', synced=NOW - 10 * DAY, error=ERROR)], {})
        alerts, state = self.run_watch([bank('Alder Bank', synced=NOW)], state)
        self.assertEqual([(a['title'], a['message'], a['priority'], a['sequence_id']) for a in alerts],
                         [('The banks sync again', 'Every bank has a sync newer than 24 h.', 2, 'bank-watch')])
        self.assertEqual(self.run_watch([bank('Alder Bank', synced=NOW)], state)[0], [])

    def test_a_new_connection_has_the_limit_to_finish_its_first_sync(self):
        new = [bank('Elm Bank', synced=None, since=NOW - 3600)]
        self.assertEqual(self.run_watch(new, {})[0], [])
        alerts, _ = self.run_watch(new, {}, NOW + 2 * DAY)
        self.assertIn('- Elm Bank: no sync has finished yet\n', alerts[0]['message'])

    def test_a_consent_that_ended_is_the_reason_given(self):
        banks = [bank('Birch Bank', synced=NOW - 3 * DAY, expires=NOW - 2 * DAY, error='Session expired')]
        alerts, state = self.run_watch(banks, {})
        self.assertIn('- Birch Bank: its consent ended on Wednesday 3 March\n', alerts[0]['message'])
        self.assertIn('press Reconnect', alerts[0]['message'])
        self.assertEqual(state['warned'], {})

    def test_banks_that_no_sync_was_tried_for_point_at_the_schedule(self):
        alerts, _ = self.run_watch([bank('Birch Bank', synced=NOW - 2 * DAY), bank('Cedar Bank', synced=NOW - 2 * DAY)], {})
        self.assertIn('`docker logs sure-schedule`', alerts[0]['message'])
        self.assertNotIn('Reconnect', alerts[0]['message'])

    def test_a_consent_about_to_end_is_said_once_with_its_day(self):
        banks = [bank('Alder Bank', expires=NOW + 7 * DAY - 60), bank('Cedar Bank', expires=NOW + 8 * DAY)]
        alerts, state = self.run_watch(banks, {})
        self.assertEqual([(a['title'], a['priority'], a['group'], a.get('sequence_id'), a['click']) for a in alerts],
                         [("Alder Bank's consent ends on Friday 12 March", 3, 'todo', None,
                           'https://finance.example.ts.net/accounts')])
        self.assertIn('- Alder Bank: Sure can read it until Friday 12 March\n', alerts[0]['message'])
        self.assertIn('press Reconnect', alerts[0]['message'])
        self.assertEqual(self.run_watch(banks, state, NOW + 3600)[0], [])
        # The next bank to come within the week gets its own message.
        later = [dict(b, synced=NOW + 2 * DAY) for b in banks]
        alerts, state = self.run_watch(later, state, NOW + 2 * DAY)
        self.assertEqual([a['title'] for a in alerts], ["Cedar Bank's consent ends on Saturday 13 March"])

    def test_several_consents_ending_together_share_one_message(self):
        banks = [bank('Cedar Bank', expires=NOW + 6 * DAY), bank('Birch Bank', expires=NOW + DAY)]
        alerts, _ = self.run_watch(banks, {})
        self.assertEqual(alerts[0]['title'], 'The consent of 2 banks ends soon')
        self.assertLess(alerts[0]['message'].index('Birch Bank'), alerts[0]['message'].index('Cedar Bank'))

    def test_a_renewed_consent_is_warned_about_again_in_its_time(self):
        _, state = self.run_watch([bank('Cedar Bank', expires=NOW + DAY)], {})
        renewed = [bank('Cedar Bank', expires=NOW + 180 * DAY)]
        alerts, state = self.run_watch(renewed, state)
        self.assertEqual((alerts, state['warned']), ([], {}))
        renewed[0]['synced'] = NOW + 175 * DAY
        self.assertEqual([a['group'] for a in self.run_watch(renewed, state, NOW + 175 * DAY)[0]], ['todo'])

    def test_what_was_said_stands_while_the_database_does_not_answer(self):
        state = {'alerted': ['id-Cedar Bank'], 'warned': {'id-Birch Bank': NOW + DAY}}
        self.assertEqual(self.run_watch(None, state), ([], state))

    def test_the_limits_come_from_the_settings(self):
        self.assertEqual(watch['days']({}, 'FINANCE_SYNC_MAX_AGE_DAYS', 1), DAY)
        self.assertEqual(watch['days']({'FINANCE_SYNC_MAX_AGE_DAYS': ''}, 'FINANCE_SYNC_MAX_AGE_DAYS', 1), DAY)
        self.assertEqual(watch['days']({'FINANCE_CONSENT_WARN_DAYS': '14'}, 'FINANCE_CONSENT_WARN_DAYS', 7), 14 * DAY)


class ReadTests(unittest.TestCase):
    def test_the_banks_come_from_one_read_only_query_in_sures_database(self):
        calls = []

        def run(command, **options):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, json.dumps([bank('Cedar Bank')]) + '\n', '')
        self.assertEqual(watch['read'](run), [bank('Cedar Bank')])
        self.assertEqual(calls[0][:3], ['docker', 'exec', 'sure-postgres'])
        self.assertNotRegex(calls[0][-1].lower(), r'\b(insert|update|delete|alter|drop|truncate)\b')

    def test_a_database_that_does_not_answer_is_none(self):
        def stopped(command, **options):
            raise subprocess.CalledProcessError(1, command)

        def absent(command, **options):
            raise FileNotFoundError('docker')
        self.assertIsNone(watch['read'](stopped))
        self.assertIsNone(watch['read'](absent))


if __name__ == '__main__':
    unittest.main()
