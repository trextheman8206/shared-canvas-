import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


@pytest.fixture
def tmp_data(tmp_path):
    """A fresh data directory for memories, workspaces and models."""
    return str(tmp_path / "data")
