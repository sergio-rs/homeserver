"""What scripts/feeder-watch.py tells the phone about a pet feeder, against a fake Home Assistant."""
import copy
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
script = runpy.run_path(str(ROOT / "scripts/feeder-watch.py"))
ENV = {"PET_FEEDER_HA_URL": "http://ha.test:8123", "PET_FEEDER_HA_TOKEN": "tok-123",
       "PET_FEEDER_DISPENSED": "sensor.feeder_dispensed_today", "PET_FEEDER_FOOD": "binary_sensor.feeder_food_low",
       "PET_FEEDER_ERROR": "sensor.feeder_error", "PET_FEEDER_DESICCANT": "sensor.feeder_desiccant_days",
       "PET_FEEDER_MEALS": "08:00=20,14:00=20,20:00=20"}
ZONE = timezone(timedelta(hours=1))
GUARD = """
import os, runpy, socket, subprocess, sys
def refuse(*args, **kwargs):
    open(os.environ["GUARD_MARK"], "a").close()
    raise OSError("this test allows no network and no programs")
socket.socket.connect = socket.create_connection = socket.getaddrinfo = subprocess.Popen.__init__ = refuse
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def at(clock, day=15):
    hour, minute = map(int, clock.split(":"))
    return datetime(2026, 11, day, hour, minute, tzinfo=ZONE)


class FakeHomeAssistant:
    """GET /api/states/<entity> as Home Assistant answers it: a feeder that gave the 8 am meal."""

    def __init__(self):
        self.states = {"sensor.feeder_dispensed_today": "0", "binary_sensor.feeder_food_low": "off",
                       "sensor.feeder_error": "none", "sensor.feeder_desiccant_days": "30"}
        self.token, self.down, self.asked = "tok-123", False, []

    def __call__(self, url, headers):
        self.asked.append(url)
        if self.down:
            raise urllib.error.URLError("timed out")
        entity = url.removeprefix("http://ha.test:8123/api/states/")
        if headers != {"Authorization": f"Bearer {self.token}"}:
            raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, None)
        if entity not in self.states:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return {"entity_id": entity, "state": self.states[entity], "attributes": {"unit_of_measurement": "g"}}


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.ha, self.state, self.env = FakeHomeAssistant(), {}, dict(ENV)
        self.run_at(at("07:00"))  # the watch was running before the day's first meal
        self.gave(20)

    def gave(self, total):
        self.ha.states["sensor.feeder_dispensed_today"] = str(total)

    def run_at(self, now):
        """What a run sent, without the quiet line per given meal, which goes to self.meal_lines."""
        source = {**script["HOME_ASSISTANT"],
                  "read": lambda env, state, now: script["home_assistant"](env, state, now, http=self.ha)}
        sent = []
        script["watch"](source, self.env, self.state, now, emit=sent.append)
        self.meal_lines = [m for m in sent if m["tags"] == ["bowl_with_spoon"]]
        return [m for m in sent if m["tags"] != ["bowl_with_spoon"]]

    def titles(self, sent):
        return [m["title"] for m in sent]

    def test_a_healthy_day_is_a_line_per_meal_and_one_total(self):
        lines, others = [], []
        for clock, total in (("08:05", 20), ("14:05", 40), ("20:05", 60), ("20:25", 60), ("23:55", 60)):
            self.gave(total)
            others += self.run_at(at(clock))
            lines += self.meal_lines
        self.assertEqual(self.titles(lines), ["The pet's 8 am meal: 20 g", "The pet's 2 pm meal: 20 g",
                                              "The pet's 8 pm meal: 20 g"])
        self.assertEqual((lines[0]["message"], lines[0]["group"], lines[0]["priority"]),
                         ("The feeder gave 20 g of the 20 g planned.", "pet", 2))
        summary, = others
        self.assertEqual((summary["title"], summary["message"], summary["priority"], summary["tags"]),
                         ("The feeder gave 60 g today", "60 g of the 60 g planned.", 2, ["paw_prints"]))
        self.assertEqual(script["ntfy"]["payload"](summary, {})["topic"], "homeserver-pet")
        self.assertEqual(script["ntfy"]["payload"](summary, {"NTFY_PET_TOPIC": "bowl"})["topic"], "bowl")

    def test_a_meal_past_its_time_is_one_problem_and_running_again_sends_nothing(self):
        self.run_at(at("08:05"))
        self.assertEqual(self.run_at(at("14:10")), [])  # within the grace period
        sent = self.run_at(at("14:25"))
        self.assertEqual(self.titles(sent), ["The pet's 2 pm meal didn't come out"])
        self.assertEqual((sent[0]["priority"], sent[0]["group"]), (4, "pet"))
        self.assertTrue(sent[0]["message"].startswith("The feeder hasn't given the 20 g planned."))
        self.assertIn("feed the pet by hand", sent[0]["message"])
        self.assertEqual(self.run_at(at("14:30")), [])

    def test_a_missed_meal_that_comes_out_later_is_replaced_once(self):
        self.run_at(at("08:05"))
        problem, = self.run_at(at("14:25"))
        self.gave(40)
        back, = self.run_at(at("14:30"))
        self.assertEqual((back["title"], back["priority"]), ("The pet's 2 pm meal came out after all", 2))
        self.assertEqual(back["sequence_id"], problem["sequence_id"])
        self.assertEqual(self.run_at(at("14:35")) + self.run_at(at("19:45")), [])
        self.gave(60)  # the late meal isn't taken for the next one too
        self.run_at(at("20:05"))
        self.assertEqual(self.titles(self.meal_lines), ["The pet's 8 pm meal: 20 g"])

    def test_one_missed_meal_is_one_problem_and_the_later_meals_are_their_own(self):
        self.gave(0)  # the 8 am meal never comes out
        self.assertEqual(self.titles(self.run_at(at("08:25"))), ["The pet's 8 am meal didn't come out"])
        lines = []
        for clock, total in (("14:05", 20), ("14:25", 20), ("20:05", 40)):
            self.gave(total)
            self.assertEqual(self.run_at(at(clock)), [])  # no "came out after all", no second missed meal
            lines += self.meal_lines
        self.assertEqual(self.titles(lines), ["The pet's 2 pm meal: 20 g", "The pet's 8 pm meal: 20 g"])
        self.assertEqual(self.titles(self.run_at(at("20:25"))), ["The feeder gave 40 g today"])
        self.gave(60)  # a feed by hand once every later meal is out is the missed meal, late
        self.assertEqual(self.titles(self.run_at(at("21:00"))), ["The pet's 8 am meal came out after all"])

    def test_a_meal_missed_with_the_hopper_empty_says_so(self):
        self.gave(0)
        self.ha.states["binary_sensor.feeder_food_low"] = "on"
        sent = self.run_at(at("08:25"))
        self.assertEqual(self.titles(sent), ["The feeder is almost out of food",
                                             "The pet's 8 am meal didn't come out: no food left"])
        self.assertEqual(sent[1]["message"], "The feeder is empty, so it couldn't give the 20 g planned. Fill it up, "
                                             "and feed the pet by hand.")

    def test_the_pets_name_the_grace_and_the_emoji_are_settings(self):
        self.env.update(PET_FEEDER_PET="Milo", PET_FEEDER_GRACE="5", PET_FEEDER_EMOJI="cat")
        self.run_at(at("08:05"))
        self.assertEqual(self.titles(self.meal_lines), ["Milo's 8 am meal: 20 g"])
        self.assertEqual(self.titles(self.run_at(at("14:05"))), ["Milo's 2 pm meal didn't come out"])
        self.gave(60)
        self.assertEqual(self.run_at(at("20:06"))[-1]["tags"], ["cat"])

    def test_a_feeder_whose_clock_runs_ahead_and_a_hand_feed_between_meals(self):
        self.run_at(at("08:05"))
        self.run_at(at("11:55"))
        self.gave(25)  # 5 g by hand at noon is nobody's meal
        sent = self.run_at(at("12:00"))
        self.assertEqual([(m["title"], m["message"], m["priority"]) for m in sent],
                         [("The pet got 5 g by hand", "The feeder gave it by 12 pm, besides the planned meals.", 2)])
        self.assertEqual(self.meal_lines, [])
        self.assertEqual(self.run_at(at("12:05")), [])
        self.run_at(at("13:45"))
        self.gave(45)  # the feeder gives the 2 pm meal at 1:56 pm by the server's clock
        self.run_at(at("13:57"))
        self.assertEqual(self.titles(self.meal_lines), ["The pet's 2 pm meal: 20 g"])
        self.assertEqual(self.run_at(at("14:25")), [])

    def test_each_feed_by_hand_is_told_once_and_counts_in_the_total(self):
        self.env["PET_FEEDER_PET"] = "the cat"
        told = []
        for clock, total in (("08:05", 20), ("10:00", 20), ("10:05", 30), ("10:10", 30), ("10:15", 40),
                             ("13:45", 40), ("14:05", 60), ("16:00", 60), ("16:05", 70), ("20:05", 90), ("20:25", 90)):
            self.gave(total)
            told += [(clock, m["title"]) for m in self.run_at(at(clock))]
        self.assertEqual(told, [("10:05", "The cat got 10 g by hand"), ("10:15", "The cat got 10 g by hand"),
                                ("16:05", "The cat got 10 g by hand"), ("20:25", "The feeder gave 90 g today")])

    def test_food_given_while_the_watch_did_not_run_is_only_in_the_total(self):
        self.run_at(at("08:05"))
        self.gave(30)
        self.assertEqual(self.run_at(at("11:00")), [])
        self.gave(40)
        self.assertEqual(self.titles(self.run_at(at("11:05"))), ["The pet got 10 g by hand"])

    def test_a_restart_does_not_tell_a_feed_by_hand_again(self):
        self.run_at(at("08:05"))
        self.gave(30)
        self.run_at(at("10:00"))
        self.state = json.loads(json.dumps(self.state))  # as main() saves it and reads it back
        self.assertEqual(self.run_at(at("10:05")), [])

    def test_the_sensor_still_showing_yesterday_after_midnight_is_no_feed_by_hand(self):
        for clock, total in (("08:05", 20), ("14:05", 40), ("20:05", 60), ("23:55", 60)):
            self.gave(total)
            self.run_at(at(clock))
        self.assertEqual(self.run_at(at("00:00", day=16)), [])
        self.gave(0)
        self.assertEqual(self.run_at(at("00:05", day=16)), [])

    def test_a_sensor_that_reads_no_number_for_a_while_does_not_tell_a_feed_by_hand_again(self):
        self.run_at(at("09:55"))
        self.gave(30)
        self.assertEqual(self.titles(self.run_at(at("10:00"))), ["The pet got 10 g by hand"])
        self.ha.states["sensor.feeder_dispensed_today"] = "unknown"  # Home Assistant restarting
        self.assertEqual(self.run_at(at("10:05")), [])
        self.gave(30)
        self.assertEqual(self.run_at(at("10:10")), [])

    def test_food_around_a_meals_time_is_never_told_as_by_hand(self):
        self.run_at(at("13:45"))
        self.gave(30)  # "Feed now" at 1:52 pm counts as the 2 pm meal
        self.assertEqual(self.run_at(at("13:55")), [])
        self.gave(50)  # and the meal itself comes out at 2 pm
        self.assertEqual(self.run_at(at("14:00")), [])
        self.assertEqual(self.run_at(at("14:25")), [])

    def test_a_feed_by_hand_the_day_after_one_is_told_again(self):
        self.run_at(at("08:05"))
        self.gave(30)
        self.run_at(at("12:00"))
        for now in (at("23:55"), at("00:00", day=16), at("00:05", day=16)):  # yesterday's 30 for a few minutes, then 0
            self.assertNotIn("raised_hand", [tag for m in self.run_at(now) for tag in m["tags"]])
            self.gave(0)
        self.gave(10)
        self.assertEqual(self.titles(self.run_at(at("00:10", day=16))), ["The pet got 10 g by hand"])

    def test_the_first_run_ever_leaves_the_meals_before_it_alone(self):
        self.state.clear()
        self.gave(0)  # and the 8 am meal never came out
        self.assertEqual(self.run_at(at("13:00")), [])
        self.assertEqual(self.meal_lines, [])
        self.gave(20)
        self.assertEqual(self.run_at(at("14:25")), [])
        self.assertEqual(self.titles(self.meal_lines), ["The pet's 2 pm meal: 20 g"])

    def test_a_first_run_just_before_a_meal_does_not_take_the_days_earlier_food_for_it(self):
        self.state.clear()
        self.assertEqual(self.run_at(at("13:55")), [])  # 20 g so far, all of it the 8 am meal
        self.assertEqual(self.meal_lines, [])
        self.gave(40)
        self.run_at(at("14:00"))
        self.assertEqual(self.titles(self.meal_lines), ["The pet's 2 pm meal: 20 g"])

    def test_after_hours_without_a_run_the_meals_that_came_due_meanwhile_are_left_alone(self):
        """The server was off while two meals or more came due: the sensor's rise is nobody's meal, and no
        meal is reported as not given. With the plan 08:00=20,13:00=10,18:00=20,22:30=10 and ENV's."""
        own = ("08:00=20,13:00=10,18:00=20,22:30=10", "15:00", 30,
               (("18:05", 50), ("22:35", 60), ("22:50", 60)), ["6 pm meal: 20 g", "10:30 pm meal: 10 g"])
        ours = (ENV["PET_FEEDER_MEALS"], "14:30", 40, (("20:05", 60), ("20:25", 60)), ["8 pm meal: 20 g"])
        for plan, back, so_far, rest, lines in (own, ours):
            for last_run in (at("23:55", 14), at("07:00")):  # off since the day before, or since before breakfast
                with self.subTest(plan=plan, last_run=str(last_run)):
                    self.ha, self.state, self.env = FakeHomeAssistant(), {}, {**ENV, "PET_FEEDER_MEALS": plan}
                    self.run_at(at("12:00", 14))
                    self.run_at(last_run)
                    told, sent = [], []
                    for clock, total in ((back, so_far), *rest):
                        self.gave(total)
                        sent += self.run_at(at(clock))
                        told += self.titles(self.meal_lines)
                        if clock == back:
                            self.assertEqual((sent, told), ([], []))
                    self.assertEqual(told, [f"The pet's {line}" for line in lines])
                    self.assertEqual(self.titles(sent), ["The feeder gave 60 g today"])
                    self.assertEqual(sent[0]["message"].split(".")[0], "60 g of the 60 g planned")

    def test_one_meal_that_came_due_while_the_watch_did_not_run_is_still_told(self):
        for last_run in (at("23:55", 14), at("07:00")):
            for total, said in ((20, "The pet's 8 am meal: 20 g"), (0, "The pet's 8 am meal didn't come out")):
                with self.subTest(last_run=str(last_run), total=total):
                    self.ha, self.state = FakeHomeAssistant(), {}
                    self.run_at(at("12:00", 14))
                    self.run_at(last_run)
                    self.gave(total)
                    sent = self.run_at(at("09:30"))
                    self.assertEqual(self.titles(sent + self.meal_lines), [said])

    def test_a_meal_already_reported_before_the_gap_stays_as_it_was(self):
        self.gave(0)
        missed, = self.run_at(at("08:25"))
        self.gave(20)
        self.assertEqual(self.run_at(at("15:00")), [])  # the 2 pm meal came out while the server was off
        self.assertEqual(self.titles(self.meal_lines), ["The pet's 2 pm meal: 20 g"])

    def test_the_sensor_starting_again_at_midnight_is_a_new_day(self):
        self.gave(60)
        self.run_at(at("23:55"))
        self.assertEqual(self.run_at(at("00:05", day=16)), [])  # still yesterday's 60 for a few minutes
        self.gave(0)
        self.run_at(at("00:10", day=16))
        self.gave(20)
        self.run_at(at("08:05", day=16))
        self.assertEqual(self.titles(self.meal_lines), ["The pet's 8 am meal: 20 g"])

    def test_empty_hopper_and_its_back_message(self):
        self.ha.states["binary_sensor.feeder_food_low"] = "on"
        problem, = self.run_at(at("09:00"))
        self.assertEqual((problem["title"], problem["priority"]), ("The feeder is almost out of food", 4))
        self.assertEqual(self.run_at(at("09:05")), [])
        self.ha.states["binary_sensor.feeder_food_low"] = "off"
        self.assertEqual(self.run_at(at("10:00")), [])  # it has to stay filled a while
        back, = self.run_at(at("10:10"))
        self.assertEqual((back["title"], back["priority"], back["message"]),
                         ("The feeder has food again", 2, "It was low for 1 h."))
        self.assertEqual(back["sequence_id"], problem["sequence_id"])

    def test_a_food_level_is_low_under_its_minimum(self):
        self.env.update(PET_FEEDER_FOOD="sensor.feeder_food_level", PET_FEEDER_FOOD_MIN="15")
        self.ha.states["sensor.feeder_food_level"] = "40"
        self.assertEqual(self.run_at(at("09:00")), [])
        self.ha.states["sensor.feeder_food_level"] = "12"
        self.assertEqual(self.titles(self.run_at(at("09:05"))), ["The feeder is almost out of food"])

    def test_the_feeders_error_is_a_problem_in_its_words(self):
        self.ha.states["sensor.feeder_error"] = "Food outlet blocked"
        problem, = self.run_at(at("09:00"))
        self.assertEqual((problem["title"], problem["priority"]), ("The feeder reports a problem", 4))
        self.assertEqual(problem["message"], "The pet's next meal may not come out: check it, and feed the pet by "
                                             "hand if needed. The feeder says: Food outlet blocked.")
        self.ha.states["sensor.feeder_error"] = "none"
        self.run_at(at("09:30"))
        self.assertEqual(self.titles(self.run_at(at("09:40"))), ["The feeder works again"])

    def test_an_error_that_is_a_binary_sensor_has_no_words(self):
        self.env["PET_FEEDER_ERROR"] = "binary_sensor.feeder_problem"
        self.ha.states["binary_sensor.feeder_problem"] = "on"
        problem, = self.run_at(at("09:00"))
        self.assertTrue(problem["message"].endswith("by hand if needed."))

    def test_a_desiccant_bag_running_out(self):
        self.ha.states["sensor.feeder_desiccant_days"] = "4"
        self.assertEqual(self.run_at(at("09:00")), [])
        self.ha.states["sensor.feeder_desiccant_days"] = "3"
        problem, = self.run_at(at("09:05"))
        self.assertEqual((problem["title"], problem["priority"]), ("The feeder needs a new desiccant bag", 3))

    def test_offline_for_half_an_hour_and_back_and_its_meals_wait(self):
        self.run_at(at("08:05"))
        self.ha.states = {entity: "unavailable" for entity in self.ha.states}
        for clock in ("13:55", "14:00", "14:20"):
            self.assertEqual(self.run_at(at(clock)), [])
        problem, = self.run_at(at("14:25"))
        self.assertEqual((problem["title"], problem["priority"]), ("The feeder is offline", 4))
        self.ha.states = FakeHomeAssistant().states
        self.gave(20)
        self.assertEqual(self.titles(self.run_at(at("15:00"))), ["The pet's 2 pm meal didn't come out"])
        back, = self.run_at(at("15:10"))
        self.assertEqual((back["title"], back["message"]), ("The feeder is online again", "After 1 h 5 min offline."))

    def test_an_offline_blip_is_not_worth_a_message(self):
        good = dict(self.ha.states)
        self.ha.states = {entity: "unavailable" for entity in good}
        for clock in ("09:00", "09:05", "09:20"):
            self.assertEqual(self.run_at(at(clock)), [])
        self.ha.states = good
        for clock in ("09:25", "09:40", "09:45"):
            self.assertEqual(self.run_at(at(clock)), [])
        self.assertNotIn("feeder-offline", self.state["conditions"])

    def test_home_assistant_unreachable_is_told_only_after_a_while(self):
        self.ha.down = True
        for clock in ("09:05", "09:20"):
            self.assertEqual(self.run_at(at(clock)), [])
        problem, = self.run_at(at("09:35"))
        self.assertEqual((problem["title"], problem["priority"]), ("Can't reach Home Assistant", 3))
        self.ha.down = False
        self.run_at(at("10:00"))
        self.assertEqual(self.titles(self.run_at(at("10:10"))), ["Home Assistant answers again"])

    def test_a_token_home_assistant_turns_down_is_one_message(self):
        self.ha.token = "another"
        problem, = self.run_at(at("09:00"))
        self.assertEqual((problem["title"], problem["priority"]),
                         ("The pet feeder alerts can't sign in to Home Assistant", 4))
        self.assertNotIn("tok-123", str(problem))
        self.assertEqual(self.run_at(at("09:05")), [])

    def test_an_entity_home_assistant_does_not_have_is_named(self):
        self.env["PET_FEEDER_FOOD"] = "binary_sensor.typo"
        self.assertEqual(self.run_at(at("09:00")), [])
        self.assertEqual(self.run_at(at("09:05")), [])
        problem, = self.run_at(at("09:10"))
        self.assertEqual(problem["title"], "The pet feeder alerts can't find the feeder")
        self.assertIn("no entity binary_sensor.typo,", problem["message"])

    def test_home_assistant_starting_without_the_feeder_yet_is_not_worth_a_message(self):
        good = dict(self.ha.states)
        self.ha.states = {}
        self.assertEqual(self.run_at(at("09:00")), [])
        self.ha.states = good
        for clock in ("09:05", "09:10", "09:20"):
            self.assertEqual(self.run_at(at(clock)), [])
        self.assertNotIn("account-missing", self.state["conditions"])

    def test_only_the_entities_that_are_set_are_asked_for(self):
        self.env = {k: v for k, v in ENV.items() if k not in ("PET_FEEDER_DISPENSED", "PET_FEEDER_DESICCANT")}
        self.ha.asked.clear()
        self.assertEqual(self.run_at(at("21:00")), [])  # no sensor for the meals: no missed meals, no total
        self.assertEqual(self.ha.asked, ["http://ha.test:8123/api/states/binary_sensor.feeder_food_low",
                                         "http://ha.test:8123/api/states/sensor.feeder_error"])

    def test_daily_total_once_after_the_last_meal_with_the_average(self):
        self.gave(50)
        self.state["totals"] = {"feeder": {"20261113": 60, "20261114": 50}}
        self.state["meals"] = {"feeder": {"20261115": {k: {"outcome": "given"} for k in ("0800", "1400", "2000")}}}
        self.assertEqual(self.run_at(at("20:15")), [])
        summary, = self.run_at(at("20:25"))
        self.assertEqual(summary["title"], "The feeder gave 50 g today")
        self.assertEqual(summary["message"], "50 g of the 60 g planned. On average 55 g a day over the 2 days before.")
        self.assertEqual(self.run_at(at("23:55")), [])

    def low_days(self, totals, today):
        """What the run after today's last meal sends besides the total, with totals for the days before."""
        self.gave(today)
        self.state["totals"] = {"feeder": totals}
        self.state["meals"] = {"feeder": {"20261115": {k: {"outcome": "given"} for k in ("0800", "1400", "2000")}}}
        return [m for m in self.run_at(at("20:25")) if m["tags"] != ["paw_prints"]]

    def test_two_days_running_with_less_food_is_one_message(self):
        problem, = self.low_days({"20261113": 60, "20261114": 40}, 40)
        self.assertEqual((problem["title"], problem["group"], problem["priority"]),
                         ("The pet got less food 2 days running", "pet", 3))
        self.assertTrue(problem["message"].startswith("The feeder gave 40 g today, of the 60 g planned."))
        self.assertEqual(self.run_at(at("23:55")), [])

    def test_one_day_with_less_food_is_not_a_streak_and_a_full_day_ends_one(self):
        self.assertEqual(self.low_days({"20261114": 60}, 40), [])
        self.setUp()
        back, = self.low_days({"20261113": 30, "20261114": 40}, 60)
        self.assertEqual((back["title"], back["priority"]), ("The pet got a full day's food again", 2))
        self.assertEqual(back["message"], "The feeder gave 60 g today, after 2 days with less.")

    def test_a_sensor_that_starts_again_after_the_first_meal_is_not_a_day_with_less_food(self):
        self.state["totals"] = {"feeder": {"20261114": 60, "20261115": 40}}
        lines, others = [], []
        for clock, total in (("00:05", 60), ("08:05", 80), ("08:35", 0), ("14:05", 20), ("20:05", 40), ("20:25", 40)):
            self.gave(total)  # yesterday's 60 until 8:35 am, and every meal comes out
            others += self.run_at(at(clock, day=16))
            lines += self.meal_lines
        self.assertEqual(self.titles(lines), ["The pet's 8 am meal: 20 g", "The pet's 2 pm meal: 20 g",
                                              "The pet's 8 pm meal: 20 g"])
        summary, = others  # and no "got less food 2 days running"
        self.assertEqual((summary["title"], summary["message"]),
                         ("The feeder gave 60 g today", "60 g of the 60 g planned. On average 50 g a day over the 2 days before."))

    def test_a_crash_between_two_messages_neither_loses_nor_repeats_one(self):
        self.gave(0)
        self.ha.states["binary_sensor.feeder_food_low"] = "on"
        saved = []

        def send_one_then_crash(m):  # main() saves the state after each message it sends
            if saved:
                raise OSError("ntfy is down")
            saved.append(copy.deepcopy(self.state))

        source = {**script["HOME_ASSISTANT"],
                  "read": lambda env, state, now: script["home_assistant"](env, state, now, http=self.ha)}
        with self.assertRaises(OSError):
            script["watch"](source, self.env, self.state, at("08:25"), emit=send_one_then_crash)
        self.state = saved[0]
        self.assertEqual(self.titles(self.run_at(at("08:30"))), ["The pet's 8 am meal didn't come out: no food left"])

    def test_a_plan_that_cannot_be_read_stops_the_run_with_its_reason(self):
        self.env["PET_FEEDER_MEALS"] = "8am=20"
        with self.assertRaises(SystemExit) as stopped:
            self.run_at(at("09:00"))
        self.assertIn("'8am=20' isn't a meal", str(stopped.exception))


class LateMealTests(unittest.TestCase):
    """A meal whose grace period ends after the day's last run can't be told as missed: doctor says so."""

    def problems(self, **env):
        return script["problems"](env)

    def test_a_meal_the_days_last_run_can_still_judge_is_no_problem(self):
        self.assertEqual(self.problems(), [])
        self.assertEqual(self.problems(PET_FEEDER_MEALS="08:00=20,23:35=10"), [])
        self.assertEqual(self.problems(PET_FEEDER_MEALS="08:00=20,23:45=10", PET_FEEDER_GRACE="10"), [])

    def test_a_later_one_is_named_with_the_latest_time_that_is_watched(self):
        (level, message, fix), = self.problems(PET_FEEDER_MEALS="08:00=20,23:40=10")
        self.assertEqual(level, "warn")
        self.assertIn("the 11:40 pm meal is too close to midnight to be watched", message)
        self.assertIn("move it to 11:35 pm or earlier", fix)

    def test_the_limit_follows_the_grace_period(self):
        (_, message, fix), = self.problems(PET_FEEDER_MEALS="23:10=10,23:15=10,23:30=10", PET_FEEDER_GRACE="45")
        self.assertIn("the 11:15 pm and 11:30 pm meals are too close", message)
        self.assertIn("move it to 11:10 pm or earlier", fix)

    def test_what_doctor_calls_missed_is_what_the_watch_never_tells(self):
        """The same plan run for real: the 23:35 meal's miss is told by the day's last run, the 23:40 one's never."""
        for plan, told in (("23:35=10", ["The pet's 11:35 pm meal didn't come out"]), ("23:40=10", [])):
            with self.subTest(plan=plan):
                ha, state, env, sent = FakeHomeAssistant(), {}, {**ENV, "PET_FEEDER_MEALS": plan}, []
                source = {**script["HOME_ASSISTANT"], "read": lambda e, s, n: script["home_assistant"](e, s, n, http=ha)}
                for now in (at("23:00"), at("23:55"), at("00:00", 16), at("00:05", 16), at("00:25", 16)):
                    script["watch"](source, env, state, now, emit=sent.append)
                self.assertEqual([m["title"] for m in sent if m["priority"] > 2], told)
                self.assertEqual(bool(script["problems"](env)), not told)

    def test_a_plan_that_cannot_be_read_is_a_problem_not_a_crash(self):
        (level, message, _), = self.problems(PET_FEEDER_MEALS="8am=20")
        self.assertIn("'8am=20' isn't a meal", message)


MEALS = ((28800, 20), (50400, 20), (72000, 20))  # ENV's plan, as seconds after midnight


def left_by_another_source(minute, day="20261115", tried=None):
    """The state file a local/feeder.py left, whose last run was at this minute of the day: its
    session, the feeder under its own id with its own meal ids, each given meal told, and the total
    once the day's last meal was 20 minutes old. tried: also what a first try of the Home Assistant
    source at that minute of the same day left beside it."""
    seconds = minute * 60
    told = [(when, amount) for when, amount in MEALS if when <= seconds]
    state = {"session": {"id": "s1", "base": "https://cloud.example/latest/", "expires": 1795331100.0},
             "conditions": {},
             "meals": {"100": {day: {f"s{when}": {"outcome": "given", "item": {
                 "id": f"s{when}", "time": when, "amount": amount, "given": amount, "skipped": False, "empty": False,
                 "raw": {"id": f"s{when}", "time": when, "amount": amount, "src": 1, "state": {"result": 0}}}}
                 for when, amount in told}}},
             "totals": {"100": {"20261113": 60, "20261114": 60}}, "low_days": {"100": "20261114"}}
    if seconds >= MEALS[-1][0] + 20 * 60:
        state["totals"]["100"][day] = 60
        state["low_days"]["100"] = day
    if tried is not None:
        key = lambda when: f"{when // 3600:02d}{when % 3600 // 60:02d}"
        before = sum(amount for when, amount in MEALS if when <= tried * 60)
        state["readings"] = {"day": day, "base": {key(when): before for when, _ in MEALS},
                             "skipped": [key(when) for when, _ in MEALS if when <= tried * 60], "given": {}}
        state["meals"]["feeder"] = {day: {}}
        state["totals"]["feeder"] = {}
    return state


class TakeOverTests(unittest.TestCase):
    """A server whose feeder was read by a local/feeder.py and is read through Home Assistant from
    one run to the next, on the same state file: nothing is told twice and nothing false."""

    def day_after(self, state, first, day=15, dispensed=None):
        """Every message of the runs each five minutes from minute `first` of the day to 23:55, the feeder
        giving each meal at its time."""
        ha, sent = FakeHomeAssistant(), []
        source = {**script["HOME_ASSISTANT"], "read": lambda e, s, n: script["home_assistant"](e, s, n, http=ha)}
        for minute in range(first, 24 * 60, 5):
            given = sum(amount for when, amount in MEALS if when <= minute * 60)
            ha.states["sensor.feeder_dispensed_today"] = str(given if dispensed is None else dispensed(minute, given))
            script["watch"](source, dict(ENV), state, datetime(2026, 11, day, minute // 60, minute % 60, tzinfo=ZONE),
                            emit=sent.append)
        return sent

    def test_whenever_in_the_day_the_switch_falls_no_meal_is_told_twice_and_none_falsely_missed(self):
        """Every five minutes of the day as the moment of the switch, with and without the traces of
        an earlier try of the Home Assistant source that same day."""
        name = lambda when: f"The pet's {script['clock'](when)} meal: 20 g"
        for tried in (None, 0, 9 * 60, 14 * 60 + 5, 21 * 60):
            for first in range(5, 24 * 60, 5):
                if tried is not None and tried > first - 5:
                    continue
                with self.subTest(switch=f"{first // 60:02d}:{first % 60:02d}", tried=tried):
                    state = left_by_another_source(first - 5, tried=tried)
                    told_before = "20261115" in state["totals"]["100"]
                    sent = self.day_after(state, first)
                    lines = [m["title"] for m in sent if m["tags"] == ["bowl_with_spoon"]]
                    # each meal that came out after the switch has its line; one that came out in the five
                    # minutes before it has none from either source, which is the first run leaving it alone
                    self.assertEqual(lines, [name(when) for when, _ in MEALS if when > first * 60])
                    others = [m["title"] for m in sent if m["tags"] != ["bowl_with_spoon"]]
                    self.assertEqual(others, [] if told_before else ["The feeder gave 60 g today"])
                    self.assertEqual(state["totals"], {"feeder": {"20261113": 60, "20261114": 60, "20261115": 60}})
                    self.assertEqual(state["low_days"], {"feeder": "20261115"})
                    self.assertNotIn("session", state)
                    self.assertEqual(state["source"], "home-assistant")

    def test_a_switch_between_two_days_starts_the_new_day_like_any_other(self):
        state = left_by_another_source(23 * 60 + 55, day="20261114", tried=21 * 60)
        state["totals"]["100"] = {"20261113": 60, "20261114": 60}
        sent = self.day_after(state, 0)
        self.assertEqual([m["title"] for m in sent], ["The pet's 8 am meal: 20 g", "The pet's 2 pm meal: 20 g",
                                                      "The pet's 8 pm meal: 20 g", "The feeder gave 60 g today"])
        self.assertEqual(sent[-1]["message"], "60 g of the 60 g planned. On average 60 g a day over the 2 days before.")

    def test_days_with_less_food_before_the_switch_count_with_the_ones_after(self):
        state = left_by_another_source(12 * 60)
        state["totals"]["100"] = {"20261113": 30, "20261114": 30}
        sent = self.day_after(state, 12 * 60 + 5, dispensed=lambda minute, given: 20)  # only the 8 am meal came out
        self.assertIn("The pet got less food 3 days running", [m["title"] for m in sent])
        state = left_by_another_source(12 * 60)
        state["totals"]["100"] = {"20261113": 30, "20261114": 30}
        sent = self.day_after(state, 12 * 60 + 5)
        back, = [m for m in sent if m["tags"] == ["white_check_mark"]]
        self.assertEqual((back["title"], back["message"]), ("The pet got a full day's food again",
                                                            "The feeder gave 60 g today, after 2 days with less."))

    def test_a_problem_open_at_the_switch_is_not_told_again_and_still_gets_its_back_message(self):
        state = left_by_another_source(12 * 60)
        state["conditions"] = {"100-food": {"since": at("09:00").timestamp(), "sent": True},
                               "account-cloud": {"since": at("11:00").timestamp(), "sent": True}}
        ha, sent = FakeHomeAssistant(), []
        ha.states.update({"sensor.feeder_dispensed_today": "20", "binary_sensor.feeder_food_low": "on"})
        source = {**script["HOME_ASSISTANT"], "read": lambda e, s, n: script["home_assistant"](e, s, n, http=ha)}
        script["watch"](source, dict(ENV), state, at("12:05"), emit=sent.append)
        self.assertEqual((sent, sorted(state["conditions"])), ([], ["feeder-food"]))
        ha.states["binary_sensor.feeder_food_low"] = "off"
        script["watch"](source, dict(ENV), state, at("12:10"), emit=sent.append)
        script["watch"](source, dict(ENV), state, at("12:20"), emit=sent.append)
        self.assertEqual([(m["title"], m["message"]) for m in sent],
                         [("The feeder has food again", "It was low for 3 h 10 min.")])

    def test_home_assistant_not_answering_at_the_switch_only_puts_it_off(self):
        state, ha, sent = left_by_another_source(12 * 60), FakeHomeAssistant(), []
        source = {**script["HOME_ASSISTANT"], "read": lambda e, s, n: script["home_assistant"](e, s, n, http=ha)}
        ha.down = True
        script["watch"](source, dict(ENV), state, at("12:05"), emit=sent.append)
        self.assertEqual(sorted(state["totals"]), ["100"])
        ha.down = False
        ha.states["sensor.feeder_dispensed_today"] = "20"
        script["watch"](source, dict(ENV), state, at("12:10"), emit=sent.append)
        self.assertEqual((sent, sorted(state["totals"]), "moved" in state), ([], ["feeder"], False))

    def test_a_state_this_source_wrote_is_left_as_it_is(self):
        state = left_by_another_source(12 * 60, tried=9 * 60)
        self.day_after(state, 12 * 60 + 5)
        again = copy.deepcopy(state)
        script["take_over"].__globals__["take_over"] = None  # a second take-over would fail here
        try:
            self.assertEqual(self.day_after(state, 0, day=16)[-1]["title"], "The feeder gave 60 g today")
        finally:
            script["take_over"].__globals__["take_over"] = script["take_over"]
        self.assertEqual(state["totals"]["feeder"] | {"20261116": 60}, again["totals"]["feeder"] | {"20261116": 60})

    def test_several_feeders_keep_their_own_history(self):
        state = {"source": "home-assistant", "totals": {"feeder": {"20261114": 60}}}
        one = {"offline": False, "food_low": False, "error": None, "desiccant": None, "unit": "g", "meals": [],
               "planned": 0, "given": 0}
        two = {"a": {"label": "Kitchen", **one}, "b": {"label": "Hall", **one}}
        source = {"read": lambda e, s, n: {"failure": None, "feeders": two}, "CONDITIONS": ()}
        script["watch"](source, {}, state, at("12:00"), emit=self.fail)
        self.assertEqual((state["totals"]["feeder"], state["source"]), ({"20261114": 60}, "local/feeder.py"))


class LocalSourceTests(unittest.TestCase):
    """A feeder Home Assistant can't read: a local/feeder.py takes its place because it exists."""

    SOURCE = '''
CONDITIONS = (Condition("cloud", "source", 0, 4, lambda s: s["failure"] == "cloud", ("Can't reach it", "x"), ("Back", "y")),)

def configured(env):
    return bool(env.get("MY_FEEDER"))

def read(env, state, now):
    meal = {"id": "m1", "time": 0, "amount": 15, "given": 15, "skipped": False, "empty": False}
    return {"failure": None, "feeders": {"7": {"label": "The feeder", "offline": False, "food_low": True, "error": None,
                                               "desiccant": None, "unit": "g", "meals": [meal], "planned": 15, "given": 15}}}
'''

    def run_script(self, env_text):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for part in ("scripts", "state", "local"):
                (root / part).mkdir()
            for file in ("ntfy.py", "feeder-watch.py"):
                shutil.copy(ROOT / "scripts" / file, root / "scripts" / file)
            (root / "local/feeder.py").write_text(self.SOURCE)
            (root / ".env").write_text(env_text)
            r = subprocess.run([sys.executable, "-c", GUARD, str(root / "scripts/feeder-watch.py"), "--dry-run"],
                               capture_output=True, text=True,
                               env={"PATH": os.environ["PATH"], "STATE_DIRECTORY": str(root / "state"),
                                    "GUARD_MARK": str(root / "mark")})
            return r.returncode, r.stdout + r.stderr, (root / "mark").exists()

    def test_it_is_the_source_and_home_assistant_is_never_asked(self):
        code, said, tried = self.run_script("MY_FEEDER=yes\nPET_FEEDER_HA_TOKEN=token\nPET_FEEDER_FOOD=binary_sensor.low\n")
        self.assertEqual((code, tried), (0, False), said)
        self.assertIn("The feeder is almost out of food: Fill it up before the next meal.", said)
        self.assertIn("The pet's 12 am meal: 15 g: The feeder gave 15 g of the 15 g planned.", said)

    def test_its_own_configured_decides_whether_anything_runs(self):
        self.assertEqual(self.run_script("PET_FEEDER_HA_TOKEN=token\nPET_FEEDER_FOOD=binary_sensor.low\n"), (0, "", False))


class UnconfiguredTests(unittest.TestCase):
    """Every server gets the timer. Until .env has a token and an entity, a run must reach nothing."""

    def run_script(self, env_text=None):
        """(exit code, what it printed, whether it tried the network or a program, the state folder's files)."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "scripts").mkdir()
            (root / "state").mkdir()
            for file in ("ntfy.py", "feeder-watch.py"):
                shutil.copy(ROOT / "scripts" / file, root / "scripts" / file)
            if env_text is not None:
                (root / ".env").write_text(env_text)
            r = subprocess.run([sys.executable, "-c", GUARD, str(root / "scripts/feeder-watch.py")], capture_output=True,
                               text=True, env={"PATH": os.environ["PATH"], "STATE_DIRECTORY": str(root / "state"),
                                               "GUARD_MARK": str(root / "mark")})
            return r.returncode, r.stdout + r.stderr, (root / "mark").exists(), os.listdir(root / "state")

    def test_no_env_file_or_half_the_settings_reach_nothing_and_exit_0(self):
        for env_text in (None, "", "PET_FEEDER_HA_TOKEN=\nPET_FEEDER_DISPENSED=sensor.dispensed\nPET_FEEDER_MEALS=08:00=20\n",
                         "PET_FEEDER_HA_TOKEN=token\nPET_FEEDER_PET=Milo\nPET_FEEDER_MEALS=08:00=20\n"):
            with self.subTest(env=env_text):
                self.assertEqual(self.run_script(env_text), (0, "", False, []))

    def test_the_same_run_with_a_token_and_an_entity_does_try(self):
        code, _, tried, files = self.run_script("PET_FEEDER_HA_TOKEN=token\nPET_FEEDER_FOOD=binary_sensor.food_low\n")
        self.assertEqual((code, tried, files), (0, True, ["state.json"]))


if __name__ == "__main__":
    unittest.main()
