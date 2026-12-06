"""OMM record-flag profiles for task recordings with event markers."""

from __future__ import annotations

import pytest

from fnirs_flow.acquisition._omm.omm_to_nirs_spm import supported_record_flag


@pytest.mark.parametrize("flag", [0, 2, 10, 320, 576, 832, 1088, 1344, 0x40])
def test_task_recording_flags_are_supported(flag):
    assert supported_record_flag(flag) is True


@pytest.mark.parametrize("flag", [1, 16, 0x80, 0x1000, 0x8000])
def test_unknown_flags_stay_rejected(flag):
    assert supported_record_flag(flag) is False
