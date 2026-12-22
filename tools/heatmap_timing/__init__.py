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
Measures how long Review Heatmap keeps Anki busy

A separate add-on, so that different versions of Review Heatmap can be compared in
the same way. Install it next to Review Heatmap and restart Anki. It then

- logs timings of all heatmap calculations, including the ones at startup, to
  user_files/timings.log in its add-on folder
- adds "Tools > Measure Review Heatmap", which times repeated calculations and
  shows a summary

Only durations and the numbers of cards and reviews are recorded. Remove the add-on
when done.
"""

import time
from collections import defaultdict
from functools import wraps
from pathlib import Path
from statistics import median
from threading import current_thread, main_thread
from types import SimpleNamespace
from typing import Any, Callable, DefaultDict, List

from aqt import gui_hooks, mw
from aqt.qt import QAction
from aqt.utils import showText

PATH_LOG = Path(__file__).parent / "user_files" / "timings.log"
ROUNDS = 7

MEASURED_METHODS = {
    "_cards_done": "history query",
    "_cards_due": "forecast query",
    "get_report": "complete calculation",
}
MEASURED_HOOKS = {
    "deck_browser_will_render_content": "drawing home screen",
    "overview_will_render_content": "drawing deck overview",
}

_timings: DefaultDict[str, List[float]] = defaultdict(list)
_hook_handlers = {}


def log(message: str):
    PATH_LOG.parent.mkdir(exist_ok=True)
    with PATH_LOG.open("a", encoding="utf-8") as file:
        file.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {message}\n")


def measured(function: Callable, label: str) -> Callable:
    @wraps(function)
    def wrapper(*args, **kwargs):
        start = time.perf_counter()
        try:
            return function(*args, **kwargs)
        finally:
            elapsed = (time.perf_counter() - start) * 1000
            on_main = current_thread() is main_thread()
            _timings[label].append(elapsed)
            log(
                f"{elapsed:8.1f} ms  {label}"
                f" ({'BLOCKING Anki' if on_main else 'in background'})"
            )

    return wrapper


def heatmap_module(name: str) -> Any:
    # The package name depends on how Review Heatmap was installed
    package = type(mw._review_heatmap).__module__.rsplit(".", 1)[0]
    return __import__(f"{package}.{name}", fromlist=[name])


def _calculates_in_background() -> bool:
    # v1.0.1 and earlier do not have this method
    return hasattr(mw._review_heatmap, "render_slot_for_view")


def forget_results():
    controller = mw._review_heatmap
    if hasattr(controller, "_reports"):
        controller._reports.clear()
    elif controller._renderer:  # <= 1.0.1
        controller._renderer.invalidate_cache()


def measure():
    revlog_count = mw.col.db.scalar("SELECT COUNT() FROM revlog")
    card_count = mw.col.card_count()
    lines = [
        f"Review Heatmap {heatmap_module('_version').__version__}"
        + (" (background)" if _calculates_in_background() else " (original)"),
        f"{card_count} cards, {revlog_count} reviews",
        f"Median and maximum of {ROUNDS} rounds, whole collection:",
        "",
    ]
    log("--- " + ", ".join(lines[:2]))

    view = heatmap_module("renderer").HeatmapView.deckbrowser
    drawing = MEASURED_HOOKS["deck_browser_will_render_content"]
    _timings.clear()
    for _ in range(ROUNDS):
        forget_results()
        mw._review_heatmap.render_for_view(view)
    calculation = {label: _timings[label] for label in MEASURED_METHODS.values()}

    _timings.clear()
    for _ in range(ROUNDS):
        forget_results()
        _hook_handlers[drawing](mw.deckBrowser, SimpleNamespace(stats=""))

    results = {**calculation, f"{drawing} (blocks Anki)": _timings[drawing]}
    for label, timings in results.items():
        lines.append(f"{median(timings):8.1f} ms  {max(timings):8.1f} ms  {label}")

    text = "\n".join(lines)
    log("Summary\n" + text)
    showText(f"{text}\n\nLog: {PATH_LOG}", title="Review Heatmap", copyBtn=True)


def on_main_window_did_init():
    if not hasattr(mw, "_review_heatmap"):
        return

    reporter = heatmap_module("activity").ActivityReporter
    for name, label in MEASURED_METHODS.items():
        setattr(reporter, name, measured(getattr(reporter, name), label))

    for name, label in MEASURED_HOOKS.items():
        hook = getattr(gui_hooks, name)
        for handler in list(hook._hooks):
            if type(getattr(handler, "__self__", None)).__name__ in (
                "DeckBrowserInjector",
                "OverviewInjector",
            ):
                hook.remove(handler)
                _hook_handlers[label] = measured(handler, label)
                hook.append(_hook_handlers[label])

    log(f"=== Anki started, Review Heatmap {heatmap_module('_version').__version__}")

    action = QAction("Measure Review Heatmap", mw)
    action.triggered.connect(lambda _: measure())
    mw.form.menuTools.addAction(action)


gui_hooks.main_window_did_init.append(on_main_window_did_init)
