"""Dispatch disposable Blender 5.2 fixtures through the real Painter SPP handoff.

blender --factory-startup --background --python-exit-code 1 --python tests/blender_cli_maps_smoke.py -- --root NEW_DIR --phase ID --action CREATE --backend CLI
Without --phase, check only in-memory data. After the CREATE is saved, pass the
same root and a new Painter phase with --action UPDATE for a full rebake.
The caller checks the final saved receipt and SPP before removing the fixture.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

import addon_utils
import bpy


SETS = ("Left", "Right")
SIZE = 1024
WIDTH = 0.08
HEIGHT = 0.005


def make_pair(low, high, name, base, x, height):
    # A long Y edge permits a shallow projection distance while the narrow X
    # span still produces an unambiguous normal, even after 8-bit quantization.
    material = bpy.data.materials.new("M_" + name)
    color = (1.0, 0.05, 0.02, 1.0) if name == "Left" else (0.02, 1.0, 0.10, 1.0)
    material.diffuse_color = color
    material.use_nodes = True
    material.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = color
    uv = [(0, 0), (1, 0), (1, 1), (0, 1), (0.5, 0.5)]
    for collection, suffix in ((low, "_low"), (high, "_high")):
        mesh = bpy.data.meshes.new(base + suffix)
        verts = [(x + u * WIDTH, v, 0) for u, v in uv[:4]]
        faces = [(0, 1, 2, 3)]
        if collection == high:
            verts.append((x + WIDTH / 2, 0.5, height))
            faces = [(i, (i + 1) % 4, 4) for i in range(4)]
        mesh.from_pydata(verts, [], faces)
        mesh.materials.append(material)
        layer = mesh.uv_layers.new(name="UVMap")
        for loop in mesh.loops:
            layer.data[loop.index].uv = uv[loop.vertex_index]
        mesh.update()
        collection.objects.link(bpy.data.objects.new(base + suffix, mesh))


def build_scene(core):
    scene = bpy.context.scene
    _, low, high, _ = core.ensure_baking_collections(scene)
    make_pair(low, high, "Left", "sample", 0, HEIGHT)
    make_pair(low, high, "Right", "inset", 2, -HEIGHT)
    props = scene.substance_tools_baking
    props.resolution = str(SIZE)
    props.antialiasing = "X2"
    props.match = "BY_MESH_NAME"
    props.id_source = "MATERIAL_COLOR"
    bpy.context.view_layer.update()
    source = low.objects["sample_low"]
    source.select_set(True)
    bpy.context.view_layer.objects.active = source


def check_scene(core):
    scene = bpy.context.scene
    _, low, high, _ = core.ensure_baking_collections(scene)
    props = scene.substance_tools_baking
    assert (props.resolution, props.antialiasing, props.match, props.id_source) == (
        str(SIZE), "X2", "BY_MESH_NAME", "MATERIAL_COLOR")
    assert core.low_texture_set_names(low.objects) == list(SETS)
    assert not any(core.unmatched_mesh_names(low.objects, high.objects))
    assert len(low.objects) == len(high.objects) == 2
    for name, base, height in (("Left", "sample", HEIGHT), ("Right", "inset", -HEIGHT)):
        plane = low.objects[base + "_low"].data
        pyramid = high.objects[base + "_high"].data
        assert plane.materials[0].name == pyramid.materials[0].name == "M_" + name
        assert len(plane.uv_layers.active.data) == len(pyramid.polygons) == 4
        assert abs(pyramid.vertices[4].co.z - height) < 1e-7


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def marker_data(blend):
    return {"fixture": "substance-tools-cli-spp-v1", "blend": str(blend),
            "sha256": hashlib.sha256(blend.read_bytes()).hexdigest()}


def validate_update(marker, blend, spp, receipt):
    root = blend.parent
    for path in (marker, blend, spp, receipt, root / "low", root / "high"):
        if path.resolve(strict=True) != path:
            raise RuntimeError(f"Unexpected redirected fixture path: {path}")
    if read_json(marker) != marker_data(blend):
        raise RuntimeError("The QA marker does not match this Blender fixture")
    prev = read_json(receipt)
    if (not spp.is_file() or not spp.stat().st_size or not prev.get("request_id")
            or prev.get("status") != "SUCCESS" or prev.get("native_completion_kind") != "saved"
            or Path(prev["blend_file"]).resolve() != blend or Path(prev["spp"]).resolve() != spp):
        raise RuntimeError("UPDATE requires a saved receipt for this exact fixture")
    return prev["request_id"]


def main():
    split = sys.argv.index("--") if "--" in sys.argv else len(sys.argv)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", default="")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--backend", choices=("CLI", "PAINTER", "AUTO"), default="AUTO")
    parser.add_argument("--action", choices=("CREATE", "UPDATE"), default="CREATE")
    args = parser.parse_args(sys.argv[split + 1:])
    if not bpy.app.background or "--factory-startup" not in sys.argv[:split] or bpy.data.filepath:
        raise RuntimeError("Run in a disposable background factory session without a blend file")
    if (args.phase or args.action == "UPDATE") and not args.root:
        parser.error("--root is required for a real dispatch or an UPDATE")

    previous_id = None
    if args.root:
        root = args.root.resolve()
        blend = root / "CliFixture.blend"
        marker = root / ".substance-tools-cli-qa.json"
        spp = root / "texture" / "CliFixture_SP.spp"
        receipt = spp.with_name(".substance_tools_request.json")
    if args.action == "UPDATE":
        previous_id = validate_update(marker, blend, spp, receipt)
        if bpy.ops.wm.open_mainfile(filepath=str(blend), load_ui=True, use_scripts=False) != {"FINISHED"}:
            raise RuntimeError("Could not open the QA fixture")
    else:
        bpy.ops.wm.read_factory_settings(use_empty=True)
    if addon_utils.enable("substance_tools", default_set=False) is None:
        raise RuntimeError("Could not register Substance Tools")
    from substance_tools import api, core, operators, workstation_coordination as workstation
    assert set(api.get_capabilities()['bake_backends']) == {'AUTO', 'PAINTER', 'CLI'}

    if args.action == "CREATE":
        build_scene(core)
    check_scene(core)
    if not args.phase:
        print("BLENDER_SPP_FIXTURE_OK", SETS, SIZE, "no dispatch")
        return

    phase = workstation.require_phase(args.phase)
    session = os.environ.get("CODEX_THREAD_ID")
    if not phase["heavy_slot"] or phase["workload"] != "heavy":
        raise RuntimeError("The Painter fixture requires the heavy slot")
    if session and (phase["session_id"] != session or phase["provider"] != "Codex"):
        raise RuntimeError("Another session owns the Painter phase")
    pending = core.pending_request_path()
    workstation.preflight_pending(pending)
    painter = core._DETECTED_PAINTER_PATH
    if not Path(painter).is_file():
        raise RuntimeError("Could not find the installed Painter executable")
    if args.action == "CREATE":
        root.mkdir(parents=True, exist_ok=True)
        if any(root.iterdir()):
            raise RuntimeError("CREATE requires a new, empty QA folder")
        if bpy.ops.wm.save_as_mainfile(filepath=str(blend)) != {"FINISHED"}:
            raise RuntimeError("Could not save the new QA fixture")
        marker.write_text(json.dumps(marker_data(blend)), encoding="utf-8")
    if Path(bpy.data.filepath).resolve() != blend or core.baking_paths()["spp"].resolve() != spp:
        raise RuntimeError("Fixture path mismatch")
    started = time.perf_counter()
    # With default_set=False there may be no persisted preferences entry.
    with patch.object(operators, "get_preferences", return_value={"painter_path": painter}):
        if args.action == "CREATE":
            result = api.dispatch_painter_request(workstation_phase_id=args.phase,
                                                  action="CREATE", bake_backend=args.backend)
        else:
            result = api.dispatch_painter_bake(workstation_phase_id=args.phase,
                                               bake_backend=args.backend)
    assert result['bake_backend_requested'] == args.backend
    elapsed = time.perf_counter() - started
    if result["status"] != "SUCCESS":
        raise RuntimeError(f"Dispatch failed: {result}")
    request = read_json(receipt)
    request_id = request.get("request_id")
    binding = request["workstation_phase"]
    if (not request_id or request_id == previous_id or request_id != binding["request_id"]
            or binding["phase_id"] != args.phase or request["action"] != args.action
            or Path(request["spp"]).resolve() != spp or Path(request["blend_file"]).resolve() != blend
            or sorted(request["rebake_texture_sets"]) != list(SETS)):
        raise RuntimeError(f"Dispatched request does not match the fixture: {request_id}")
    print("BLENDER_SPP_DISPATCH", json.dumps({
        "request_id": request_id, "spp": str(spp), "action": args.action,
        "backend_requested": args.backend, "phase": args.phase, "pending": pending.exists(),
        "status": request.get("status", "DISPATCHED"), "dispatch_seconds": round(elapsed, 3),
    }), flush=True)
    if request.get("status") == "FAILED":
        raise RuntimeError(request.get("failure", "Painter request failed"))
    check_scene(core)


if __name__ == "__main__":
    main()
