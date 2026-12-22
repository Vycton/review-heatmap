# -*- coding: utf-8 -*-

# Review Heatmap Add-on for Anki
#
# Copyright (C) 2016-2022  Aristotelis P. <https//glutanimate.com/>
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version, with the additions
# listed at the end of the accompanied license file.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# NOTE: This program is subject to certain additional terms pursuant to
# Section 7 of the GNU Affero General Public License.  You should have
# received a copy of these additional terms immediately following the
# terms and conditions of the GNU Affero General Public License which
# accompanied this program.
#
# If not, please request a copy through one of the means of contact
# listed here: <https://glutanimate.com/contact/>.
#
# Any modifications to this file must keep this entire header intact.

"""
Compares calculated activity with that of v1.0.1
"""

import datetime
import os
import random
import time

import pytest
from anki.collection import Collection
from legacy_activity import ActivityReporter as LegacyReporter

from review_heatmap.activity import ActivityReporter, ActivitySettings

TIME_ZONES = (
    "UTC",
    "Europe/Amsterdam",
    "America/New_York",
    "America/St_Johns",  # changed clocks at 00:01 until 2011
    "Asia/Kathmandu",  # +05:45
    "Australia/Lord_Howe",  # 30 minute DST shift
    "Pacific/Kiritimati",  # +14:00
    "Pacific/Pago_Pago",  # -11:00
)

# clock changes in the zones above
CLOCK_CHANGES = (
    datetime.datetime(2010, 11, 7, 2, 31),  # St. John's
    datetime.datetime(2011, 3, 13, 3, 31),
    datetime.datetime(2024, 3, 31, 1, 0),  # Amsterdam
    datetime.datetime(2024, 10, 27, 1, 0),
    datetime.datetime(2024, 3, 10, 7, 0),  # New York
    datetime.datetime(2024, 11, 3, 6, 0),
    datetime.datetime(2024, 4, 6, 15, 0),  # Lord Howe
    datetime.datetime(2024, 10, 5, 15, 30),
)


@pytest.fixture(scope="module")
def col(tmp_path_factory):
    col = Collection(str(tmp_path_factory.mktemp("col") / "collection.anki2"))
    rng = random.Random(1)
    card_ids = []

    for deck_name in ("A", "A::Child", "B", "B::Child", "C"):
        deck_id = col.decks.id(deck_name)
        for i in range(12):
            note = col.new_note(col.models.by_name("Basic"))
            note["Front"] = f"{deck_name} {i}"
            col.add_note(note, deck_id)
            card_ids.extend(note.card_ids())

    for card_id in card_ids:
        col.db.execute(
            "UPDATE cards SET queue = ?, type = 2, due = ? WHERE id = ?",
            rng.choice((-1, 2, 2, 2, 3)),
            col.sched.today + rng.randrange(-5, 60),
            card_id,
        )

    now = int(time.time())
    seconds = {now - i for i in range(0, 3 * 86400, 577)}  # around today's rollover
    seconds.update(now - rng.randrange(400 * 86400) for _ in range(3000))
    for clock_change in CLOCK_CHANGES:
        change = int(clock_change.replace(tzinfo=datetime.timezone.utc).timestamp())
        seconds.update(range(change - 30 * 3600, change + 30 * 3600, 97))
        seconds.update(range(change - 120, change + 120, 7))
        # same, but with regard to days that start at 4 AM
        shifted = change + 4 * 3600
        seconds.update(range(shifted - 1200, shifted + 1200, 7))

    deleted_card_ids = (1, 2, 3)
    col.db.executemany(
        "INSERT INTO revlog VALUES (?, ?, 0, ?, 1, 1, 2500, 1000, 1)",
        [
            (
                second * 1000 + rng.randrange(1000),
                rng.choice(card_ids + list(deleted_card_ids)),
                rng.choice((0, 1, 2, 3, 3, 4)),  # 0: manually rescheduled
            )
            for second in seconds
        ],
    )
    yield col
    col.close()


@pytest.fixture
def time_zone(request, monkeypatch):
    monkeypatch.setenv("TZ", request.param)
    time.tzset()
    yield request.param
    monkeypatch.undo()
    time.tzset()


def assert_equal_reports(col, synced_config, deck_name=None, **limits):
    if deck_name:
        col.decks.select(col.decks.id(deck_name))
        deck_id = col.decks.get_current_id()
    else:
        deck_id = None

    legacy = LegacyReporter(col, {"synced": synced_config})  # type: ignore[arg-type]
    current = ActivityReporter(
        col, ActivitySettings.from_config(synced_config), deck_id=deck_id
    )
    expected = legacy.get_report(current_deck_only=bool(deck_name), **limits)
    actual = current.get_report(**limits)

    assert expected is not None and len(expected.activity) > 1
    # compare as plain tuples, as report types are defined separately
    assert actual is not None
    assert list(actual.activity.items()) == list(expected.activity.items())
    assert tuple(actual)[1:5] == tuple(expected)[1:5]
    assert [s.value for s in actual.stats] == [s.value for s in expected.stats]
    return actual


ROLLOVERS = (0, 4, 23, "current hour", "next hour")


@pytest.mark.skipif(os.name == "nt", reason="can not change time zone on Windows")
@pytest.mark.parametrize("rollover", ROLLOVERS)
@pytest.mark.parametrize("time_zone", TIME_ZONES, indirect=True)
def test_time_zones_and_rollover(col, synced_config, time_zone, rollover):
    hour = time.localtime().tm_hour
    rollover = {"current hour": hour, "next hour": (hour + 1) % 24}.get(
        rollover, rollover
    )
    col.set_config("rollover", rollover)

    report = assert_equal_reports(col, synced_config)

    today = datetime.datetime.now() - datetime.timedelta(hours=rollover)
    assert report.today / 1000 == datetime.datetime(
        today.year, today.month, today.day, tzinfo=datetime.timezone.utc
    ).timestamp()

    for days in (1, 2, 30, 365):
        assert_equal_reports(col, synced_config, limhist=days, limfcst=days)

    # history limits that fall on and next to clock changes
    for clock_change in CLOCK_CHANGES:
        timestamp = int(clock_change.replace(tzinfo=datetime.timezone.utc).timestamp())
        for limdate in (timestamp - 86400, timestamp, timestamp + 86400):
            assert_equal_reports(col, {**synced_config, "limdate": limdate})


@pytest.mark.parametrize("deck_name", (None, "A", "A::Child", "C"))
@pytest.mark.parametrize("excluded", ((), ("B",), ("A::Child", "C")))
@pytest.mark.parametrize("limcdel", (False, True))
@pytest.mark.parametrize("limresched", (False, True))
@pytest.mark.parametrize("limhist, limfcst", ((0, 0), (30, 10)))
def test_settings(
    col, synced_config, deck_name, excluded, limcdel, limresched, limhist, limfcst
):
    synced_config.update(
        limdecks=[col.decks.id(name) for name in excluded],
        limcdel=limcdel,
        limresched=limresched,
        limhist=limhist,
        limfcst=limfcst,
    )
    assert_equal_reports(col, synced_config, deck_name=deck_name)


def test_settings_have_an_effect(col, synced_config):
    def count(**changes):
        settings = ActivitySettings.from_config({**synced_config, **changes})
        return sum(n for _, n in ActivityReporter(col, settings)._cards_done())

    total = count(limresched=False)
    assert count(limresched=True) < total
    assert count(limresched=False, limcdel=True) < total
    assert count(limresched=False, limdecks=[col.decks.id("B")]) < total


def test_no_history(tmp_path, synced_config):
    col = Collection(str(tmp_path / "collection.anki2"))
    settings = ActivitySettings.from_config(synced_config)
    assert ActivityReporter(col, settings).get_report() is None
    col.close()
