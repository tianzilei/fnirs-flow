"""Separate reference recordings from the checkout containing the code under test."""

import os
from pathlib import Path

DATA_ROOT = Path(os.environ.get("FNIRS_TEST_DATA_ROOT", Path(__file__).resolve().parents[1]))
