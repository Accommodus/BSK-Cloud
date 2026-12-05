"""Extract plotly.js from the plotly Python wheel into a directory.

The web UI is served with its Plotly bundle so it works without a CDN (private
clusters, restricted egress). The plotly wheel on PyPI ships plotly.min.js;
plotly 5.24.1 bundles plotly.js 2.35.2, the version web/index.html falls back to.

    python docker/vendor_plotly.py web/vendor [PLOTLY_PY_VERSION]
"""

from __future__ import annotations

import glob
import os
import subprocess
import sys
import tempfile
import zipfile

DEFAULT_VERSION = "5.24.1"


def main() -> int:
    out = sys.argv[1] if len(sys.argv) > 1 else "web/vendor"
    version = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_VERSION
    with tempfile.TemporaryDirectory(prefix="plotly-") as d:
        subprocess.run([sys.executable, "-m", "pip", "download", "-q", "--no-deps", "-d", d, f"plotly=={version}"],
                       check=True)
        with zipfile.ZipFile(glob.glob(os.path.join(d, "*.whl"))[0]) as z:
            data = z.read("plotly/package_data/plotly.min.js")
    os.makedirs(out, exist_ok=True)
    path = os.path.join(out, "plotly.min.js")
    with open(path, "wb") as f:
        f.write(data)
    print(f"wrote {path} ({len(data) // 1024} KiB, plotly {version})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
