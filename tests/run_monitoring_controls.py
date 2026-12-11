"""Optional Node.js check of browser-local monitoring controls, without network or data."""
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from platelog.monitoring import JS

if __name__ == '__main__':
    node = shutil.which('node')
    if not node:
        raise SystemExit('This optional frontend check needs Node.js; PlateLog itself does not.')
    raise SystemExit(subprocess.run([node, str(Path(__file__).with_name('monitoring_controls.js'))],
                                   input=JS.encode(), check=False).returncode)
