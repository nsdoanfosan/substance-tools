"""CLI-to-SPP boundary tests. Never open Painter or execute an Adobe baker."""
import importlib.util
import json
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from test_painter_pending_create import _load_plugin_with_import_stubs

READY = all(importlib.util.find_spec(m) for m in ("imagecodecs", "h5py", "lz4", "numpy", "tifffile"))
if READY:
    import imagecodecs
    import numpy as np
    import painter_offline as cli


@unittest.skipUnless(READY, "Run with the dependencies in painter_offline.py")
class HandoffTests(unittest.TestCase):
    def setUp(self):
        plugin, self.sp = _load_plugin_with_import_stubs()
        self.plugin = plugin
        self.backend = importlib.import_module(".cli_bake", plugin.__name__)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.low = root / "low.fbx"
        self.low.write_bytes(b"low")
        self.out = root / "maps"
        self.args = cli.parse(["bake", "--handoff", str(root / "request.json"), "--out", str(self.out)])
        self.state = dict(enabled_bakers=["AO", "Position"], id_baker_omitted=True)
        self.req = dict(
            action="UPDATE", request_id="req", spp=str(root / "sample.spp"), low_fbx=str(self.low),
            workstation_phase=dict(phase_id="phase", ticket_id="ticket", session_id="owner", provider="Codex",
                                   resource="painter:main", pipeline="substance-tools"),
            texture_sets=["Stone", "Wood"], rebake_texture_sets=["Stone"],
            settings=dict(resolution=64, antialiasing="X2", low_as_high_texture_sets=["Stone"]),
            bake_settings_result=dict(texture_sets={"Stone": self.state, "Wood": dict(enabled_bakers=[])}),
            source_normal_mesh_map_result=dict(normal_baker_omitted_texture_sets=["Stone"]),
            bake_backend_result={})
        self.inputs = {}
        info = "".join(f"  Mesh: {name}\n    Path: /root/{name}\n    Material ID: M_{name}\n"
                       "    UV 0:\n      UV tiles : 0x0\n      Udim tiles : 1001\n"
                       for name in ("Stone", "Wood"))
        probe = mock.patch.object(cli, "low_info", return_value=info)
        probe.start()
        self.addCleanup(probe.stop)

    def manifest(self):
        rows = cli.handoff_commands(self.args, self.req, self.inputs)
        with cli.output(self.args, rows, self.inputs) as stage:
            for index, row in enumerate(rows):
                row.update(phase_id="phase", elapsed_ms=12.3)
                (stage / row["name"]).write_bytes(imagecodecs.png_encode(np.full((64, 64), index, np.uint8)))
        return json.loads((self.out / "manifest.json").read_text(encoding="utf8"))

    def test_selected_set_import_readback_and_retry_preserve_id_and_source_normal(self):
        rows = self.backend.validate(self.req, self.out, self.manifest())
        self.assertEqual([r["usage"] for r in rows], ["AO", "Position"])
        for row in rows:
            self.assertIn("/root/Stone", row["argv"])
            self.assertNotIn("/root/Wood", row["argv"])
        maps = dict(ID="authored", Normal="source")
        stone = SimpleNamespace(get_mesh_map_resource=maps.get, set_mesh_map_resource=maps.__setitem__)
        self.sp.textureset.MeshMapUsage = SimpleNamespace(AO="AO", Position="Position")
        self.sp.resource.Usage = SimpleNamespace(TEXTURE="texture")
        self.sp.resource.import_project_resource = mock.Mock(
            side_effect=lambda path, usage, name, group: SimpleNamespace(identifier=lambda: SimpleNamespace(name=name)))
        guard = mock.Mock()
        for _ in range(2):
            self.backend.assign(self.sp, self.req, self.out, rows, {"Stone": stone}, guard)
            self.backend.verify(self.sp, self.req, {"Stone": stone})
        self.assertEqual(guard.call_count, 4)
        self.assertEqual(self.sp.resource.import_project_resource.call_count, 4)
        self.assertEqual((maps["ID"], maps["Normal"]), ("authored", "source"))
        del maps["AO"]
        with self.assertRaises(RuntimeError):
            self.backend.verify(self.sp, self.req, {"Stone": stone})

    def test_create_uses_low_hashes_and_unique_outputs_across_sets(self):
        del self.req["texture_sets"]
        self.req.update(action="CREATE", low_hashes={"Stone": "s", "Wood": "w"},
                        rebake_texture_sets=["Stone", "Wood"])
        self.req["settings"]["low_as_high_texture_sets"].append("Wood")
        self.req["bake_settings_result"]["texture_sets"]["Wood"]["enabled_bakers"] = ["AO"]
        rows = self.backend.validate(self.req, self.out, self.manifest())
        self.assertEqual(len({r["name"] for r in rows}), 3)
        self.assertEqual({(r["texture_set"], r["usage"]) for r in rows},
                         {("Stone", "AO"), ("Stone", "Position"), ("Wood", "AO")})

    def test_fbx_export_ids_preserve_geometry_connections_and_material_changes(self):
        def digest(ids, target=1, color=b'red', vertex=1.0):
            # Minimal 7400 with two mesh nodes, one material and one connection.
            buf = bytearray(b'Kaydara FBX Binary  \0\x1a\0\xe8\x1c\0\0')

            def node(name, data=b'', children=()):
                offset = len(buf)
                buf.extend(struct.pack('<IIIB', 0, int(bool(data)), len(data), len(name)) + name + data)
                for child in children:
                    node(*child)
                if children:
                    buf.extend(bytes(13))
                struct.pack_into('<I', buf, offset, len(buf))

            stamps = b''.join(bytes([len(k)]) + k + b'I' + bytes(4)
                              for k in (b'Year', b'Month', b'Day', b'Hour', b'Minute', b'Second', b'Millisecond'))
            node(b'FBXHeaderExtension', (b'CreationTimeStamp'.ljust(160) + stamps).ljust(350) + b'Blender' + bytes(200))
            labels = [b'L' + struct.pack('<q', i) for i in ids]
            node(b'Objects', children=[
                (b'Geometry', labels[0], [(b'Vertices', struct.pack('<d', vertex))]),
                (b'Model', labels[1]), (b'Material', labels[2], [(b'Color', color)])])
            node(b'Connections', children=[(b'C', b'S\x02\0\0\0OO' + labels[0] + labels[target])])
            self.low.write_bytes(buf)
            return self.backend.mesh_digest(self.low)

        keys = (81, 23, 96)
        expected = digest(keys)
        self.assertEqual(expected, digest((10, 95, 11)))
        self.assertNotEqual(expected, digest(keys, target=2))
        self.assertNotEqual(expected, digest(keys, vertex=1.01))
        self.assertNotEqual(expected, digest(keys, color=b'tan'))

    def test_reuse_needs_unchanged_inputs_options_and_assigned_versions(self):
        rows = self.backend.validate(self.req, self.out, self.manifest())
        ids = {r["usage"]: SimpleNamespace(name=r["usage"]) for r in rows}
        versions = {r["usage"]: "resource://project0/" + r["usage"] + "?version=123" for r in rows}
        self.sp.resource.Resource = SimpleNamespace(retrieve=lambda rid: [
            SimpleNamespace(identifier=lambda: SimpleNamespace(url=lambda: versions[rid.name]))])
        self.sp.textureset.MeshMapUsage = SimpleNamespace(AO="AO", Position="Position")
        sets = {"Stone": SimpleNamespace(get_mesh_map_resource=ids.get)}
        cache = {}
        metadata = SimpleNamespace(get=cache.get, set=cache.__setitem__)
        with mock.patch.object(self.backend, "BAKER", self.low):
            result = self.req["bake_backend_result"]
            result.update(used="CLI", input_key=self.backend.input_key(self.req),
                          maps=[dict(row, resource=row["usage"]) for row in rows])
            self.backend.remember(self.sp, self.req, sets, metadata)
            fresh = dict(self.req, request_id="next", bake_backend_result={})
            versions.update({k: v.replace("project0/", "project1/") for k, v in versions.items()})
            self.assertTrue(self.backend.reuse(self.sp, fresh, sets, metadata))
            self.assertEqual(fresh["bake_backend_result"]["used"], "CLI_REUSE")
            self.assertEqual(fresh["bake_backend_result"]["source_request_id"], "req")
            with mock.patch.dict(versions, AO="resource://project1/AO?version=999"):
                self.assertFalse(self.backend.reuse(self.sp, fresh, sets, metadata))
            with mock.patch.dict(fresh["settings"], resolution=128):
                self.assertFalse(self.backend.reuse(self.sp, fresh, sets, metadata))
            self.low.write_bytes(b"new")
            self.assertFalse(self.backend.reuse(self.sp, fresh, sets, metadata))

    def test_auto_preserves_special_native_workflows(self):
        self.req["settings"]["cage"] = "AUTOMATIC"
        self.assertEqual(self.backend.NATIVE_DEFAULT, self.backend.native_reason(self.req))
        with mock.patch.dict(self.req['settings'], cage="FILE"):
            self.assertEqual(self.backend.NATIVE_DEFAULT, self.backend.native_reason(self.req))
        for change in (dict(id_only=True), dict(reuse_existing_painter_sources=True),
                       dict(strict_bake_settings=True), dict(bake_backend="PAINTER"),
                       dict(workstation_phase=None)):
            with self.subTest(change=change):
                self.assertTrue(self.backend.native_reason(dict(self.req, **change)))
        with mock.patch.object(self.backend, "BAKER", self.low), mock.patch("shutil.which", return_value="uv"):
            self.assertEqual(self.backend.native_reason(dict(self.req, bake_backend="CLI")), "")

    def test_auto_routes_to_exact_spp_save_only_on_a_verified_hit(self):
        plugin = self.plugin
        self.sp.project.Metadata = mock.Mock()
        with mock.patch.object(plugin, "_cli_sets", return_value={}), \
             mock.patch.object(plugin, "_single_shot_guarded") as schedule, \
             mock.patch.object(self.backend, "Job") as worker, \
             mock.patch.object(self.backend, "reuse", return_value=True) as hit:
            self.assertTrue(plugin._route_bake(self.req))
            schedule.assert_called_once_with(0, plugin._save_successful_request, self.req)
            schedule.reset_mock()
            hit.side_effect = ValueError("unreadable metadata")
            self.assertFalse(plugin._route_bake(self.req))
            self.assertEqual(self.req["bake_backend_result"]["used"], "PAINTER")
            for change in (dict(action="CREATE"), dict(bake_backend="PAINTER"),
                           dict(strict_bake_settings=True), dict(workstation_phase=None)):
                self.assertFalse(plugin._route_bake(dict(self.req, **change)))
            self.assertEqual(hit.call_count, 2)
            schedule.assert_not_called()
            worker.assert_not_called()

    def test_explicit_cli_cannot_claim_success_for_unsupported_native_work(self):
        for change in (dict(strict_bake_settings=True), dict(id_only=True), dict(workstation_phase=None),
                       dict(manual_bake_start=True), dict(bake_settings_result={}), dict(settings={})):
            with self.subTest(change=change), self.assertRaisesRegex(RuntimeError, "Cannot honor explicit CLI"):
                self.plugin._route_bake(dict(self.req, bake_backend="CLI", **change))

    def test_protected_maps_out_of_scope_sets_and_terminal_requests_rejected(self):
        for usage in ("Normal", "ID"):
            with self.subTest(usage=usage), mock.patch.dict(self.state, enabled_bakers=[usage]):
                with self.assertRaisesRegex(ValueError, "Protected"):
                    cli.handoff_commands(self.args, self.req, {})
        for change in (dict(rebake_texture_sets=["Wood"]), dict(status="SUCCESS"), dict(status="FAILED")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                cli.handoff_commands(self.args, dict(self.req, **change), {})

    def test_verify_bake_rejects_a_different_saved_request_for_the_same_spp(self):
        spp = Path(self.req["spp"])
        spp.write_bytes(b"no project read until identity is verified")
        path = spp.with_name(".substance_tools_request.json")
        path.write_text(json.dumps(dict(self.req, status="SUCCESS", native_completion_kind="saved")))
        for wrong in (dict(request_id="another"), dict(action="CREATE")):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(ValueError, "ID or action"):
                cli.verify_bake(spp, {}, **wrong)

    def test_worker_requires_same_active_heavy_painter_execution(self):
        phase = dict(self.req["workstation_phase"], workload="heavy", heavy_slot=True)
        with mock.patch("workstation_coordination.require_phase", return_value=phase) as require, \
             mock.patch("workstation_coordination.can_execute", return_value=True) as allowed:
            self.assertEqual(cli.handoff_ticket(self.req), "ticket")
            require.assert_called_once_with("phase", resource="painter:main")
            for change in (dict(workload="light"), dict(heavy_slot=False), dict(ticket_id="recovered"),
                           dict(session_id="other"), dict(provider="other")):
                with self.subTest(change=change), mock.patch.dict(phase, change), self.assertRaises(RuntimeError):
                    cli.handoff_ticket(self.req)
            allowed.return_value = False
            with self.assertRaises(RuntimeError):
                cli.handoff_ticket(self.req)

    def test_wrong_identity_missing_or_corrupted_maps_and_stale_inputs_rejected(self):
        manifest = self.manifest()
        first, second = manifest["files"]
        for change in (dict(phase_id="other"), dict(source_request_id="old"), dict(source_spp="other.spp"),
                       dict(width=32), dict(texture_set="Wood"), dict(name="../other.png")):
            with self.subTest(change=change), mock.patch.dict(first, change), self.assertRaises(ValueError):
                self.backend.validate(self.req, self.out, manifest)
        for files in ([first], [first, first]):
            with self.assertRaises(ValueError):
                self.backend.validate(self.req, self.out, dict(manifest, files=files))
        path = self.out / second["name"]
        original = path.read_bytes()
        path.unlink()
        with self.assertRaises((ValueError, FileNotFoundError)):
            self.backend.validate(self.req, self.out, manifest)
        path.write_bytes(b"damaged")
        with self.assertRaises(ValueError):
            self.backend.validate(self.req, self.out, manifest)
        path.write_bytes(original)
        self.low.write_bytes(b"modified low")
        with self.assertRaises(ValueError):
            self.backend.validate(self.req, self.out, manifest)
