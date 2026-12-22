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
Test setup. Run with:

    pip install pytest aqt[qt6]
    python -m pytest tests

Tests use actual Anki collections, but do not launch Anki itself.
"""

import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import aqt
import pytest

PATH_ADDON = Path(__file__).parent.parent / "src" / "review_heatmap"

aqt.mw = MagicMock()
aqt.mw.pm.addonFolder.return_value = str(PATH_ADDON.parent)

# Bypass __init__.py, which would initialize the add-on
_package = ModuleType("review_heatmap")
_package.__path__ = [str(PATH_ADDON)]  # type: ignore[attr-defined]
sys.modules["review_heatmap"] = _package

# Depends on Qt forms that only exist in builds
sys.modules["review_heatmap.web_bridge"] = MagicMock()


@pytest.fixture
def synced_config():
    return {
        "colors": "lime",
        "mode": "year",
        "limdate": 0,
        "limhist": 0,
        "limfcst": 0,
        "limcdel": False,
        "limresched": True,
        "limdecks": [],
    }
