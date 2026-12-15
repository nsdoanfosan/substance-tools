# /// script
# requires-python = ">=3.10,<3.11"
# dependencies = ["h5py==3.16.0", "numpy==2.2.6", "imagecodecs==2025.3.30", "lz4==4.4.5", "tifffile==2025.5.10"]
# ///
"""Opt-in local integration test for Adobe's standalone baker. No Painter session."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import imagecodecs
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
LOW = """o sample_low
v 0 0 0
v 1 0 0
v 1 1 0
v 0 1 0
vt 0 0
vt 1 0
vt 1 1
vt 0 1
vn 0 0 1
f 1/1/1 2/2/1 3/3/1
f 1/1/1 3/3/1 4/4/1
"""
HIGH = """o sample_high
v 0 0 0
v 1 0 0
v 1 1 0
v 0 1 0
v 0.5 0.5 0.15
vt 0 0
vt 1 0
vt 1 1
vt 0 1
vt 0.5 0.5
vn 0 -0.28734789 0.95782629
vn 0.28734789 0 0.95782629
vn 0 0.28734789 0.95782629
vn -0.28734789 0 0.95782629
s off
f 1/1/1 2/2/1 5/5/1
f 2/2/2 3/3/2 5/5/2
f 3/3/3 4/4/3 5/5/3
f 4/4/4 1/1/4 5/5/4
"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ST bake ") as directory:
        work = Path(directory)
        (work / "low.obj").write_text(LOW, encoding="ascii")
        (work / "high.obj").write_text(HIGH, encoding="ascii")
        cmd = [sys.executable, str(ROOT / "painter_offline.py"), "bake", "--low", "low.obj",
               "--high", "high.obj", "--size", "128", "--cpu", "--front", "0.25", "--out", "out"]
        for kind in ("normal", "ao", "curvature", "world", "position", "height",
                     "thickness", "bent", "opacity", "id"):
            cmd += ["--map", kind]
        cmd += ["--id-source", "mesh_index"]
        if args.phase:
            cmd += ["--phase", args.phase]
        plan = json.loads(subprocess.check_output(cmd + ["--dry-run"], cwd=work))
        assert not (work / "out").exists()
        if args.dry_run:
            print([row["name"] for row in plan["files"]])
            return
        actual = json.loads(subprocess.check_output(cmd, cwd=work))
        assert [row["name"] for row in plan["files"]] == [row["name"] for row in actual["files"]]
        print([(row["name"], row["bytes"], row["min"], row["max"]) for row in actual["files"]])
        normal = imagecodecs.png_decode((work / "out/normal.png").read_bytes())
        assert normal.shape[:2] == (128, 128)
        print("Normal samples:", normal[64, 16].tolist(), normal[64, 112].tolist())
        # A flat Low plane has no X component. Both opposite slopes must come from High.
        signed = normal[:, :, :3].astype(float) * (2 / np.iinfo(normal.dtype).max) - 1
        np.testing.assert_allclose(signed[64, [16, 112]], [[-0.28735, 0, 0.95783],
                                                          [0.28735, 0, 0.95783]], atol=0.015)
        assert np.ptp(signed[4:-4, 4:-4, 1]) > 0.5


if __name__ == "__main__":
    main()
