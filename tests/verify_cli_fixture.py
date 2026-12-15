"""Read the actual saved two-set QA project, with Painter closed or the project unloaded."""
import argparse
import json
from pathlib import Path
import sys
import tempfile

import h5py
import imagecodecs
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import painter_offline as cli


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    spp = root / "texture" / "CliFixture_SP.spp"
    data = json.loads(spp.with_name(".substance_tools_request.json").read_text(encoding="utf-8-sig"))
    result = cli.verify_bake(spp, {spp: cli.receipts.stamp(spp)})
    assert result["backend"] in {"CLI", "CLI_REUSE"} and result["embedded_maps_checked"] == 14, result
    maps = data["bake_backend_result"]["maps"]
    samples = {}
    with tempfile.TemporaryDirectory(prefix="ST-map-check-") as work, h5py.File(spp, "r") as f:
        resources = {i.key.rsplit("/", 1)[-1]: i for i in cli.items(f) if i.meta.get("indexed")}
        for row in maps:
            name = row["texture_set"]
            usage = row["usage"]
            item = resources[row["resource"]]
            path = Path(work) / ("map" + item.meta["ext"])
            item.write(path)
            assert path.suffix == ".png"
            pixels = imagecodecs.png_decode(path.read_bytes())
            assert pixels.shape[:2] == (1024, 1024)
            if usage not in ("Normal", "ID"):
                continue
            colors = pixels[512, [128, 896], :3].astype(float) / np.iinfo(pixels.dtype).max
            samples[name + "_" + usage] = colors.round(4).tolist()
            if usage == "Normal":
                # Width .08, signed apex .005 above or below the plane. The slope is +/-0.125.
                sign = 1 if name == "Left" else -1
                expected = sign * np.array([-1., 1.]) / np.sqrt(65.)
                np.testing.assert_allclose(2 * colors[:, 0] - 1, expected, atol=.02)
                assert np.all(colors[:, 2] > .97)
            else:
                assert np.all(colors.argmax(axis=1) == (0 if name == "Left" else 1)), samples
    assert len(samples) == 4
    print(json.dumps(dict(result, samples=samples)))


if __name__ == "__main__":
    main()
