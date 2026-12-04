"""Start the TritMind service (TritMind as a model for Shared Canvas + the connector's tools).

The TritMind connector starts this automatically when Shared Canvas starts. To run it by hand:

    python tritmind_service.py                          # runs until you stop it
    python tritmind_service.py --follow-shared-canvas   # stops a couple of minutes after Shared Canvas closes
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tritmind.service import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
