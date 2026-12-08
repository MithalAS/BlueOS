import pathlib
import sys
from typing import Dict

import pytest

sys.path.append(str(pathlib.Path(__file__).resolve().parents[2] / "libs" / "commonwealth"))

from autopilot_manager import AutoPilotManager
from typedefs import TLogMode


@pytest.mark.parametrize(
    ("configuration", "expected"),
    [
        ({}, TLogMode.always),
        ({"tlog_mode": "invalid"}, TLogMode.always),
        *[({"tlog_mode": mode.value}, mode) for mode in TLogMode],
    ],
)
def test_load_tlog_mode(configuration: Dict[str, str], expected: TLogMode) -> None:
    manager = object.__new__(AutoPilotManager)
    manager.configuration = configuration
    assert manager.load_tlog_mode() == expected
