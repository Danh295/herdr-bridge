"""Tests never touch the real state dir (the bridge now keeps a Spaces file there, ticket 11):
everything uses one throwaway directory (even when run from a herdr pane or plugin context that
exports the real one), unless a test sets its own HERDR_PLUGIN_STATE_DIR."""
import atexit
import os
import shutil
import tempfile

_state = tempfile.mkdtemp(prefix="hbt")
os.environ["HERDR_PLUGIN_STATE_DIR"] = _state
atexit.register(shutil.rmtree, _state, True)
