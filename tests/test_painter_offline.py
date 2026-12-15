"""Exercise the offline CLI, and native receipt publication with Painter API stubs."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from test_painter_pending_create import _load_plugin_with_import_stubs

READY = all(importlib.util.find_spec(m) for m in ("imagecodecs", "h5py", "lz4", "numpy", "tifffile"))
if READY:
    import h5py
    import imagecodecs
    import lz4.block
    import numpy as np
    import painter_offline as cli


@unittest.skipUnless(READY, "Run with the dependencies in painter_offline.py")
class OfflineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        local = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)})
        local.start()
        self.addCleanup(local.stop)
        self.spp = self.root / "샘플_SP.spp"
        self.out = self.root / "result"
        self.png = self.root / "Stone_Color.png"
        self.png.write_bytes(imagecodecs.png_encode(np.arange(12, dtype=np.uint8).reshape(2, 2, 3)))
        self.request = dict(spp=str(self.spp), texture_dir=str(self.root), request_id="one",
                            preset="Unreal_V2", texture_sets=["Stone"])
        with h5py.File(self.spp, "w") as f:
            doc = struct.pack("<I", 5) + b"Stone" + struct.pack("<Q", 100)
            f["paint/document.bin"] = np.frombuffer(doc, np.uint8)

    def call(self, *args, ok=True):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(list(map(str, args)))
        self.assertEqual(code, 0 if ok else 1, stderr.getvalue())
        self.assertFalse(stderr.getvalue() if ok else stdout.getvalue())
        return json.loads(stdout.getvalue() if ok else stderr.getvalue())

    def native(self, status="Success", **options):
        plugin, sp = _load_plugin_with_import_stubs()
        sp.project.is_open = lambda: True
        sp.project.file_path = lambda: str(self.spp)
        sp.project.is_busy = sp.project.needs_saving = lambda: False
        sp.textureset.all_texture_sets = lambda: [SimpleNamespace(
            name="Stone", all_stacks=lambda: [SimpleNamespace(name=lambda: "")])]
        request = self.root / plugin.EXPORT_REQUEST_FILENAME
        request.write_text(json.dumps(dict(self.request, **options)))
        plugin._export_preset_candidates = lambda req: ["Unreal_V2"]
        result = SimpleNamespace(status=SimpleNamespace(name=status), message="",
                                 textures={("Stone", ""): [str(self.png)]})
        plugin._export_textures_with_preset = mock.Mock(return_value=result)
        plugin._process_export_request()
        plugin._export_textures_with_preset.assert_called_once()
        return json.loads((self.root / plugin.EXPORT_RESULT_FILENAME).read_text(encoding="utf-8"))

    def test_success_receipt_survives_blender_rename(self):
        native = self.native()
        self.assertEqual(native["status"], "SUCCESS")
        self.assertEqual(native["request_id"], "one")
        target = self.png.rename(self.root / "T_Stone_Color.png")
        args = ("final", self.spp, "--role", "Color", "--set", "Stone", "--out", self.out)
        plan = self.call(*args, "--dry-run")
        self.assertFalse(self.out.exists())
        result = self.call(*args)
        self.assertEqual(result["files"][0]["sha256"], plan["files"][0]["sha256"])
        self.assertEqual(result["files"][0]["request_id"], "one")
        self.assertEqual((self.out / target.name).read_bytes(), target.read_bytes())
        self.call(*args, ok=False)
        self.assertEqual((self.out / target.name).read_bytes(), target.read_bytes())

    def test_changed_project_or_png_refused_even_with_legacy_flag(self):
        self.native()
        args = ("final", self.spp, "--role", "Color", "--set", "Stone", "--out", self.out, "--existing")
        old = self.png.read_bytes()
        self.png.write_bytes(b"replaced")
        self.call(*args, ok=False)
        self.png.write_bytes(old)
        self.spp.write_bytes(b"changed")
        self.call(*args, ok=False)
        self.assertFalse(self.out.exists())

    def test_failed_or_variant_exports_are_not_indexed(self):
        self.assertEqual(self.native("Error")["status"], "ERROR")
        self.assertIsNone(cli.receipts.lookup(self.spp))
        self.assertEqual(self.native(alpha_normal_visibility=False)["status"], "SUCCESS")
        self.assertIsNone(cli.receipts.lookup(self.spp))

    def test_historical_spp_hash_is_checked_even_with_unchanged_stamp(self):
        self.native()
        record = cli.receipts.lookup(self.spp)
        record["spp_sha256"] = "0" * 64
        cli.receipts.publish(self.spp, record)
        with self.assertRaisesRegex(ValueError, "SPP bytes"):
            cli.receipts.lookup(self.spp)
        saved = json.loads(cli.receipts.receipt_path(self.spp).read_text(encoding="utf8"))
        self.assertEqual(saved["spp_sha256"], "0" * 64)

    def test_missing_output_does_not_break_native_completion(self):
        self.png.unlink()
        self.assertEqual(self.native()["status"], "SUCCESS")
        self.assertIsNone(cli.receipts.lookup(self.spp))

    def test_missing_cache_never_falls_back_to_nearby_png(self):
        self.assertEqual(self.call("list", self.spp)["cache_channels"], 0)
        self.call("extract", self.spp, "--item", "cache/Stone/BaseColor", "--out", self.out, ok=False)
        self.assertFalse(self.out.exists())

    def test_cache_orientation_and_truncation(self):
        def string(text):
            raw = text.encode("utf-16be")
            return struct.pack(">I", len(raw)) + raw
        pixels = np.arange(16, dtype=np.uint8).reshape(2, 2, 4)
        hdr = dict(bufferSize=16, width=2, height=2, compression="lz4", internalFormat=0x8C43, version="v1")
        buf = struct.pack(">I", len(hdr))
        for name, value in hdr.items():
            buf += string(name)
            buf += (struct.pack(">IBI", 3, 0, value) if isinstance(value, int)
                    else struct.pack(">IB", 10, 0) + string(value))
        raw = lz4.block.compress(pixels.tobytes(), store_size=False)
        data = np.frombuffer(buf + struct.pack(">I", len(raw)) + raw, dtype=np.uint8)
        with h5py.File(self.spp, "r+") as f:
            f["texture-cache/100/1/0"] = data
            f["texture-cache/100/1/7"] = data[:-1]
        args = ("extract", self.spp, "--item", "cache/Stone/BaseColor", "--out", self.out)
        self.call(*args, "--item", "cache/Stone/Roughness", ok=False)
        self.assertFalse(self.out.exists())
        path = self.out / self.call(*args)["files"][0]["name"]
        np.testing.assert_array_equal(imagecodecs.png_decode(path.read_bytes()), pixels[::-1])

    def test_bake_refuses_missing_or_light_phase(self):
        args = ("bake", "--low", self.png, "--low-as-high", "--out", self.out)
        with mock.patch("subprocess.run") as run:
            self.call(*args, ok=False)
            with mock.patch("workstation_coordination.require_phase", return_value={"workload": "light"}):
                self.call(*args, "--phase", "test", ok=False)
            run.assert_not_called()

    def test_indirect_member_rejected(self):
        with h5py.File(self.spp, "r+") as f:
            f["resources"] = h5py.ExternalLink("unwanted.spp", "/resources")
        self.call("list", self.spp, ok=False)

    def test_transfer_keeps_request_and_checks_slot(self):
        low = self.root / "rock_low.fbx"
        high = self.root / "rock_high.fbx"
        low.write_bytes(b"low")
        high.write_bytes(b"high")
        req = self.root / ".substance_tools_request.json"
        payload = dict(self.request, action="UPDATE", status="SUCCESS", low_fbx=str(low),
                       settings=dict(resolution=1024, antialiasing="X2", match="BY_MESH_NAME",
                                     ao_self_occlusion="BY_MESH_NAME", id_source="FACE_SETS"),
                       high_entries=[dict(texture_set="Stone", fbxs=[str(high)])])
        req.write_text(json.dumps(payload))
        before = req.read_bytes()
        args = ("bake", "--spp", self.spp, "--map", "ao", "--map", "id",
                "--out", self.out, "--dry-run")
        ao, ids = self.call(*args)["files"]
        self.assertEqual(ao["source_request_id"], "one")
        for option in ("2x2", "1024,1024", str(high), str(low), "--secondary.mesh_match_mode"):
            self.assertIn(option, ao["argv"])
        self.assertIn("vertex", ids["argv"])
        self.assertEqual(req.read_bytes(), before)
        for change in (dict(spp="other.spp"), dict(status="PENDING"), dict(texture_sets=["A", "B"])):
            req.write_text(json.dumps(dict(payload, **change)))
            self.call(*args, ok=False)
        self.assertFalse(self.out.exists())

    def test_bake_plan_does_not_launch_and_failed_batch_leaves_no_files(self):
        low = self.root / "low.obj"
        low.write_bytes(b"low")
        args = ("bake", "--low", low, "--low-as-high", "--out", self.out, "--size", "128",
                "--map", "normal", "--map", "ao", "--phase", "test")
        def simulate(cmd, **kwargs):
            path = Path(kwargs["cwd"])
            if cmd[1] == "Normal.Raytraced":
                (path / "normal.png").write_bytes(imagecodecs.png_encode(np.zeros((128, 128, 3), np.uint8)))
                return SimpleNamespace(stdout="", returncode=0)
            return SimpleNamespace(stdout="", returncode=1)
        with mock.patch.object(cli, "check_phase", return_value="ticket"), \
             mock.patch("subprocess.run", side_effect=simulate) as run:
            self.call(*args, "--dry-run")
            run.assert_not_called()
            self.call(*args, ok=False)
            self.assertEqual(run.call_count, 2)
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.root.glob(".st-*")))
