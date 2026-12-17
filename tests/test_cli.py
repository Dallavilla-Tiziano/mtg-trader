"""The orders job installs only requirements.txt (no numpy): its command must start without numpy."""
import subprocess
import sys


def test_orders_command_starts_without_numpy():
    code = "import sys; sys.modules['numpy'] = None; import ctapp.__main__"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
