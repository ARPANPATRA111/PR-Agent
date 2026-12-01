"""Test import bootstrap independent of collection order."""

import os
import sys
from pathlib import Path

# Set before any test imports config: a developer's .env (real bot token,
# database URL, provider keys) must never leak into the test run.
os.environ.setdefault("PR_AGENT_IGNORE_ENV_FILE", "1")

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
