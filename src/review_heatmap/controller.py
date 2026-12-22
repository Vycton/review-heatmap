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
Overarching control of heatmap rendering and state
"""

import json
from collections import OrderedDict
from concurrent.futures import Future
from typing import TYPE_CHECKING, Callable, Dict, NamedTuple, Optional

from aqt.main import AnkiQt
from aqt.qt import QTimer

from .activity import (
    ActivityFingerprint,
    ActivityReport,
    ActivityReporter,
    ActivitySettings,
)
from .errors import CollectionError
from .libaddon.debug import logger
from .renderer import HeatmapRenderer, HeatmapView
from .types import DeckId
from .web_bridge import HeatmapBridge
from .web_content import HTML_SCRIPTS, HTML_SLOT, JS_UPDATE_SLOT

if TYPE_CHECKING:
    from anki.collection import Collection
    from aqt.webview import AnkiWebView

    from .libaddon.anki.configmanager import ConfigManager


class _ReportScope(NamedTuple):
    # None: whole collection
    deck_id: Optional[DeckId]
    limhist: Optional[int] = None
    limfcst: Optional[int] = None


class _CachedReport(NamedTuple):
    fingerprint: ActivityFingerprint
    # None: no activity to report on
    report: Optional[ActivityReport]


class _Slot(NamedTuple):
    """Heatmap element on a specific page that is updated in the background"""

    id: str
    web: "AnkiWebView"
    view: HeatmapView
    scope: _ReportScope
    settings: ActivitySettings
    # what the page is currently showing
    container: str


# aqt.main.AnkiQt.state while showing the respective view
_VIEW_STATES: Dict[HeatmapView, str] = {
    HeatmapView.deckbrowser: "deckBrowser",
    HeatmapView.overview: "overview",
}

_MAX_CACHED_REPORTS = 20


def _calculate(
    col: Optional["Collection"],
    settings: ActivitySettings,
    scope: _ReportScope,
    cached: Optional[_CachedReport],
) -> _CachedReport:
    """Return cached if it is still up-to-date, otherwise a new report

    Safe to call from any thread.
    """
    reporter = ActivityReporter(col, settings, deck_id=scope.deck_id)
    # Has to be read ahead of the actual data. If the collection changes while we
    # are busy the report is then going to be seen as outdated next time.
    fingerprint = reporter.get_fingerprint()
    if cached and cached.fingerprint == fingerprint:
        return cached
    return _CachedReport(
        fingerprint, reporter.get_report(limhist=scope.limhist, limfcst=scope.limfcst)
    )


class HeatmapController:
    """
    All methods have to be called on the main thread.
    """

    def __init__(self, mw: AnkiQt, config: "ConfigManager"):
        self._mw = mw
        self._config: ConfigManager = config

        self._bridge: Optional[HeatmapBridge] = HeatmapBridge(self._mw, self._config)
        self._bridge.register()

        self._renderer = HeatmapRenderer(self._config)

        self._reports: "OrderedDict[_ReportScope, _CachedReport]" = OrderedDict()
        # Incremented when a collection is opened or closed. Results of calculations
        # started before that are discarded.
        self._generation: int = 0

        # Only the most recently drawn slot is of interest, as all supported views
        # share the same web view
        self._slot_count: int = 0
        self._pending_slot: Optional[_Slot] = None
        self._is_calculating: bool = False

    def register(self):
        from aqt import gui_hooks

        for hook_name, handler in (
            ("collection_did_load", self._on_collection_opened),
            ("collection_did_temporarily_close", self._on_collection_opened),
            ("collection_will_temporarily_close", self._on_collection_closing),
            ("profile_will_close", self._on_collection_closing),
            ("sync_did_finish", self._on_sync_finished),
        ):
            # not all hooks are available on all supported Anki versions
            hook = getattr(gui_hooks, hook_name, None)
            if hook is not None:
                hook.append(handler)

    # Rendering
    #########################################################################

    def render_for_view(
        self,
        view: HeatmapView,
        limhist: Optional[int] = None,
        limfcst: Optional[int] = None,
        current_deck_only: bool = False,
    ) -> str:
        """Return up-to-date heatmap HTML, blocking until it has been calculated"""
        col = self._mw.col
        if not col:
            raise CollectionError("Anki collection and/or database is not ready")

        deck_id = self._get_current_deck_id() if current_deck_only else None
        scope = _ReportScope(deck_id, limhist, limfcst)

        cached = _calculate(
            col, self._get_settings(), scope, cached=self._reports.get(scope)
        )
        self._store_report(scope, cached)

        return HTML_SCRIPTS + self._renderer.render(
            view, cached.report, current_deck_only=current_deck_only
        )

    def render_slot_for_view(
        self, view: HeatmapView, web: "AnkiWebView", current_deck_only: bool = False
    ) -> str:
        """Return heatmap HTML without waiting for any calculations

        The HTML consists of the last known heatmap or a placeholder. It is updated
        as soon as an up-to-date heatmap has been calculated in the background.

        Arguments:
            web: The web view that the HTML is going to be added to
        """
        # The deck has to be determined now, as another one might be selected by the
        # time we get to the calculation
        scope = _ReportScope(self._get_current_deck_id() if current_deck_only else None)

        cached = self._reports.get(scope)
        if cached:
            container = self._render_container(view, scope, cached)
        else:
            container = self._renderer.render_placeholder(view)

        self._slot_count += 1
        slot = _Slot(
            id=f"rh-slot-{self._slot_count}",
            web=web,
            view=view,
            scope=scope,
            settings=self._get_settings(),
            container=container,
        )

        self._pending_slot = slot
        # Wait for Anki to finish drawing the page
        QTimer.singleShot(0, self._process_pending_slot)

        return HTML_SCRIPTS + HTML_SLOT.format(slot_id=slot.id, container=container)

    def _render_container(
        self, view: HeatmapView, scope: _ReportScope, cached: _CachedReport
    ) -> str:
        return self._renderer.render(
            view, cached.report, current_deck_only=scope.deck_id is not None
        )

    # Background calculation
    #########################################################################

    def _process_pending_slot(self):
        if self._is_calculating or not self._pending_slot:
            # Slots that arrive during a calculation are processed once it is done
            return

        slot = self._pending_slot
        self._pending_slot = None

        if not self._is_showing(slot):
            return

        generation = self._generation
        cached = self._reports.get(slot.scope)

        def calculate(col: "Collection") -> _CachedReport:
            return _calculate(col, slot.settings, slot.scope, cached=cached)

        def on_success(result: _CachedReport):
            self._is_calculating = False
            try:
                if generation == self._generation:
                    self._store_report(slot.scope, result)
                    self._update_slot(slot, result)
            finally:
                self._process_pending_slot()

        def on_failure(exception: Exception):
            self._is_calculating = False
            self._process_pending_slot()
            if generation == self._generation and self._mw.col and self._mw.col.db:
                raise exception  # will be reported by Anki
            logger.debug("Ignored error while closing collection: %r", exception)

        self._is_calculating = True
        try:
            self._run_in_background(calculate, on_success, on_failure)
        except Exception:
            self._is_calculating = False
            raise

    def _run_in_background(
        self,
        op: Callable[["Collection"], _CachedReport],
        on_success: Callable[[_CachedReport], None],
        on_failure: Callable[[Exception], None],
    ):
        try:
            from aqt.operations import QueryOp
        except ImportError:  # < 2.1.50

            def on_done(future: Future):
                exception = future.exception()
                if exception:
                    on_failure(exception)  # type: ignore[arg-type]
                else:
                    on_success(future.result())

            self._mw.taskman.run_in_background(lambda: op(self._mw.col), on_done)
            return

        QueryOp(parent=self._mw, op=op, success=on_success).failure(
            on_failure
        ).run_in_background()

    def _is_showing(self, slot: _Slot) -> bool:
        return bool(self._mw.col) and self._mw.state == _VIEW_STATES[slot.view]

    def _update_slot(self, slot: _Slot, cached: _CachedReport):
        if not self._is_showing(slot):
            return

        container = self._render_container(slot.view, slot.scope, cached)
        if container == slot.container:
            return

        # Slot IDs are unique. If the page has been redrawn since, e.g. for another
        # deck, then the slot will not be found and nothing happens.
        slot.web.eval(
            JS_UPDATE_SLOT.format(
                slot_id=json.dumps(slot.id), container=json.dumps(container)
            )
        )

    # State
    #########################################################################

    def _get_settings(self) -> ActivitySettings:
        return ActivitySettings.from_config(self._config["synced"])

    def _get_current_deck_id(self) -> DeckId:
        deck_manager = self._mw.col.decks
        try:
            return deck_manager.get_current_id()
        except AttributeError:
            return deck_manager.selected()

    def _store_report(self, scope: _ReportScope, cached: _CachedReport):
        self._reports[scope] = cached
        self._reports.move_to_end(scope)
        while len(self._reports) > _MAX_CACHED_REPORTS:
            self._reports.popitem(last=False)

        if scope.deck_id is None and cached.report:
            self._save_current_perf(cached.report)

    def _save_current_perf(self, activity_report: ActivityReport):
        """
        Store current performance in mw object

        TODO: Make data like this available through a proper API

        Just a quick hack that allows us to assess user performance from
        other distant parts of the code / other add-ons
        """
        self._mw._hmStreakMax = activity_report.stats.streak_max.value  # type: ignore
        self._mw._hmStreakCur = activity_report.stats.streak_cur.value  # type: ignore
        self._mw._hmActivityDailyAvg = activity_report.stats.activity_daily_avg.value  # type: ignore

    def _on_collection_closing(self, *args):
        self._generation += 1
        self._pending_slot = None
        self._reports.clear()

    def _on_collection_opened(self, *args):
        self._on_collection_closing()
        self._reload_config()

    def _on_sync_finished(self):
        self._reload_config()

    def _reload_config(self):
        # ConfigManager only reads settings once and would otherwise hold on to the
        # ones of the first profile, or the ones from before the sync
        if self._mw.col and self._mw.col.db:
            self._config.load()


def initialize_controller(mw: "AnkiQt", config: "ConfigManager") -> HeatmapController:
    controller = HeatmapController(mw, config)
    controller.register()
    mw._review_heatmap = controller  # type: ignore
    return controller
