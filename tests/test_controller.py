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
Background calculation and caching
"""

import time
from types import SimpleNamespace

import pytest
from anki.collection import Collection

from review_heatmap import controller as controller_module
from review_heatmap.controller import HeatmapController
from review_heatmap.renderer import HeatmapView


class FakeConfig(dict):
    def load(self):
        pass


class FakeWeb:
    def __init__(self):
        self.updates = []

    def eval(self, js):
        self.updates.append(js)


class Harness:
    """Controller whose timers and background tasks are run on demand"""

    def __init__(self, col, synced_config, monkeypatch):
        self.col = col
        self.timers = []
        self.tasks = []
        self.web = FakeWeb()
        self.mw = SimpleNamespace(col=col, state="deckBrowser")
        self.config = FakeConfig(
            synced=synced_config,
            profile={
                "display": {"deckbrowser": True, "overview": True, "stats": True},
                "statsvis": True,
            },
        )
        monkeypatch.setattr(
            controller_module,
            "QTimer",
            SimpleNamespace(singleShot=lambda _, callback: self.timers.append(callback)),
        )
        self.controller = HeatmapController(self.mw, self.config)
        self.controller._run_in_background = lambda *args: self.tasks.append(args)

    def draw(self, deck_name=None):
        if deck_name:
            self.mw.state = "overview"
            self.col.decks.select(self.col.decks.id(deck_name))
            view = HeatmapView.overview
        else:
            self.mw.state = "deckBrowser"
            view = HeatmapView.deckbrowser
        return self.controller.render_slot_for_view(
            view, self.web, current_deck_only=bool(deck_name)
        )

    def run_timers(self):
        timers, self.timers = self.timers, []
        for timer in timers:
            timer()

    def finish_task(self):
        op, on_success, on_failure = self.tasks.pop(0)
        try:
            result = op(self.mw.col)
        except Exception as e:
            on_failure(e)
        else:
            on_success(result)

    def draw_and_finish(self, deck_name=None):
        html = self.draw(deck_name)
        self.run_timers()
        self.finish_task()
        assert not self.tasks
        return html

    def review(self, deck_name, count):
        """Set the number of reviews in deck, all of them on the same day"""
        card_id = self.col.find_cards(f"deck:{deck_name}")[0]
        start = (int(time.time()) // 86400 - 5) * 86400_000 + 43200_000
        self.col.db.executemany(
            "INSERT OR REPLACE INTO revlog VALUES (?, ?, 0, 3, 1, 1, 2500, 1000, 1)",
            [(start + card_id % 1000 * 1000 + i, card_id) for i in range(count)],
        )
        time.sleep(0.002)  # col.mod is in ms
        self.col.set_config("test", count)


@pytest.fixture
def harness(tmp_path, synced_config, monkeypatch):
    col = Collection(str(tmp_path / "collection.anki2"))
    for deck_name in ("A", "B"):
        note = col.new_note(col.models.by_name("Basic"))
        note["Front"] = deck_name
        col.add_note(note, col.decks.id(deck_name))
    harness = Harness(col, synced_config, monkeypatch)
    harness.review("A", 111)
    harness.review("B", 222)
    yield harness
    if col.db:
        col.close()


def test_drawing_does_not_calculate(harness, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("calculated on main thread")

    monkeypatch.setattr(controller_module, "_calculate", fail)
    for deck_name in (None, "A"):
        assert "ReviewHeatmap(" not in harness.draw(deck_name)
        harness.run_timers()


def test_home_screen_does_not_access_collection(harness):
    harness.mw.col = None
    harness.draw()


def test_updates_page_and_mw_attributes(harness):
    harness.draw_and_finish()
    (update,) = harness.web.updates
    assert "rh-slot-1" in update and "333 cards" in update
    assert harness.mw._hmActivityDailyAvg == 333


def test_shows_last_known_heatmap_and_skips_needless_updates(harness):
    harness.draw_and_finish()
    assert "333 cards" in harness.draw_and_finish()
    assert len(harness.web.updates) == 1

    harness.review("A", 121)
    assert "333 cards" in harness.draw_and_finish()
    assert len(harness.web.updates) == 2
    assert "343 cards" in harness.web.updates[-1]


def test_views_and_decks_do_not_evict_each_other(harness):
    for deck_name in (None, "A", "B"):
        harness.draw_and_finish(deck_name)
    assert "333 cards" in harness.draw_and_finish()
    assert "111 cards" in harness.draw_and_finish("A")
    assert "222 cards" in harness.draw_and_finish("B")
    assert len(harness.web.updates) == 3


def test_deck_is_fixed_when_drawing(harness):
    harness.draw("A")
    harness.run_timers()
    harness.col.decks.select(harness.col.decks.id("B"))
    harness.finish_task()
    assert "111 cards" in harness.web.updates[-1]


def test_only_latest_of_several_redraws_is_calculated(harness):
    harness.draw("A")
    harness.run_timers()
    for deck_name in ("A", None, "B"):
        harness.draw(deck_name)
        harness.run_timers()
    assert len(harness.tasks) == 1
    harness.finish_task()
    assert len(harness.tasks) == 1
    harness.finish_task()
    assert not harness.tasks
    assert "rh-slot-4" in harness.web.updates[-1]
    assert "222 cards" in harness.web.updates[-1]


def test_nothing_is_inserted_after_leaving_page(harness):
    harness.draw()
    harness.run_timers()
    harness.mw.state = "review"
    harness.finish_task()
    assert not harness.web.updates


def test_settings_change(harness, synced_config):
    harness.draw_and_finish()
    synced_config["limdecks"] = [harness.col.decks.id("B")]
    harness.draw_and_finish()
    assert "111 cards" in harness.web.updates[-1]


def test_new_day(harness):
    harness.draw_and_finish()
    # moves the current day without affecting col.mod
    mod = harness.col.mod
    harness.col.set_config("rollover", (time.localtime().tm_hour + 1) % 24)
    harness.col.db.execute("UPDATE col SET mod = ?", mod)
    harness.draw_and_finish()
    assert len(harness.web.updates) == 2


def test_results_of_previous_profile_are_discarded(harness, tmp_path):
    harness.draw_and_finish()
    harness.draw()
    harness.run_timers()

    harness.controller._on_collection_closing()
    other_col = Collection(str(tmp_path / "other.anki2"))
    harness.mw.col = other_col
    harness.controller._on_collection_opened(other_col)

    harness.finish_task()
    assert len(harness.web.updates) == 1
    assert not harness.controller._reports
    assert "333 cards" not in harness.draw_and_finish()
    assert "No activity data" in harness.web.updates[-1]
    other_col.close()


def test_errors(harness):
    harness.draw()
    harness.run_timers()
    harness.tasks[0] = (lambda col: 1 / 0, *harness.tasks[0][1:])
    with pytest.raises(ZeroDivisionError):
        harness.finish_task()
    harness.draw_and_finish()  # still works

    # not worth reporting if Anki is closing
    harness.draw()
    harness.run_timers()
    harness.mw.col = None
    harness.finish_task()
