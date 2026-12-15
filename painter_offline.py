# /// script
# requires-python = ">=3.10,<3.11"
# dependencies = ["h5py==3.16.0", "numpy==2.2.6", "imagecodecs==2025.3.30", "lz4==4.4.5", "tifffile==2025.5.10"]
# ///
"""Read saved Painter data or bake mesh maps with Designer, without opening Painter."""
from __future__ import annotations

import argparse
from copy import copy
from contextlib import contextmanager
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

import h5py
import imagecodecs

from spp_reader import items
from bake_sets import mesh_paths, select_set

ROOT = Path(__file__).resolve().parent
# Import the same stdlib receipt helper as the Painter startup plug-in without initializing Painter.
_spec = importlib.util.spec_from_file_location(
    "offline_exports", ROOT / "painter/startup/substance_tools_unreal_viewport/offline_exports.py")
receipts = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(receipts)

BAKER = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Adobe/Adobe Substance 3D Designer/substance3d_baker.exe"
BAKES = {"normal": "Normal", "world": "Normal", "ao": "AmbientOcclusion", "id": "Color",
         "curvature": "Curvature", "position": "Position", "thickness": "Thickness",
         "height": "Height", "opacity": "Opacity", "bent": "Normal.BentNormals"}
ROLES = ("Color", "Normal", "Extra", "Height", "Emissive", "Opacity", "SheenColor",
         "SheenOpacity", "SheenRoughness", "ID")
RESOURCE = "substance3d_baker:cli"
USAGES = {"Normal": "normal", "WorldSpaceNormal": "world", "ID": "id", "AO": "ao",
          "Curvature": "curvature", "Position": "position", "Thickness": "thickness"}


def unique(values):
    if not values or len(set(values)) != len(values):
        raise ValueError("Selections must be nonempty and unique")
    return values


def safe_name(value):
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    if not text or len(text) > 180:
        raise ValueError("Invalid output filename")
    return text


@contextmanager
def output(args, rows, inputs):
    """Never merge, overwrite, or publish a partial batch."""
    names = unique([r["name"].casefold() for r in rows])
    if any(safe_name(n) != n for n in names):
        raise ValueError("Invalid output filename")
    out = args.out.absolute()
    if os.path.lexists(out):
        raise FileExistsError(f"Use a new output directory: {out}")
    if args.dry_run:
        yield None
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".st-") as temp:
        stage = Path(temp)
        yield stage
        for row in rows:
            path = stage / row["name"]
            if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
                raise RuntimeError(f"Missing output: {path.name}")
            digest = receipts.sha256(path)
            if row.get("sha256", digest) != digest:
                raise ValueError(f"File changed or checksum mismatch: {path.name}")
            row.update(sha256=digest, bytes=path.stat().st_size)
        if any(receipts.stamp(p) != initial for p, initial in inputs.items()):
            raise RuntimeError("An input changed during processing")
        if set(p.name.casefold() for p in stage.iterdir()) != set(names):
            raise RuntimeError("Unexpected output from the baker")
        manifest = dict(operation=args.command, inputs=list(inputs.values()), files=rows)
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf8")
        if os.path.lexists(out):
            raise FileExistsError(str(out))
        stage.rename(out)


def describe(args, rows):
    return dict(operation=args.command, dry_run=args.dry_run, directory=str(args.out.absolute()), files=rows)


def extract(args, file, inputs):
    available = list(items(file))
    if args.command == "list":
        return dict(spp=str(args.spp), cache_channels=sum(i.key.startswith("cache/") for i in available),
                    export_index=receipts.receipt_path(args.spp).is_file(),
                    items=[i.describe() for i in available])
    chosen, rows = [], []
    for key in unique(args.item):
        matches = [i for i in available if i.key == key]
        if len(matches) != 1:
            raise ValueError(f"Missing or ambiguous saved item: {key}. Use list to inspect this SPP.")
        item = matches[0]
        if "unsupported" in item.meta:
            raise ValueError(f"{key}: {item.meta['unsupported']}")
        name = safe_name(key)
        if not key.startswith("file/"):
            name += item.meta["ext"]
        rows.append(dict(item.describe(), name=name))
        chosen.append(item)
    with output(args, rows, inputs) as stage:
        if stage is not None:
            for item, row in zip(chosen, rows):
                item.write(stage / row["name"])
    return describe(args, rows)


def final(args, inputs):
    """Reuse exact exported PNG bytes. Cached layers are never passed off as a preset."""
    spp = args.spp
    record = receipts.lookup(spp)
    if not record and not args.existing:
        raise ValueError("No recorded export. Use extract for saved channels or --existing for legacy PNGs.")
    folder = Path(record["texture_dir"]).resolve(strict=True) if record else spp.parent
    if not args.set or safe_name(args.set) != args.set:
        raise ValueError("Invalid Texture Set")
    if not record:
        with h5py.File(spp, "r") as file:
            if args.set not in {i.meta.get("texture_set") for i in items(file)}:
                raise ValueError("No matching saved Texture Set for legacy export")
    rows, sources = [], []
    sizes = set()
    for role in unique(args.role or ["Color", "Normal", "Extra"]):
        name = receipts.canonical(f"{args.set}_{role}.png")
        meta = record["files"].get(name) if record else None
        if record and (not meta or meta["group"] != args.set):
            raise ValueError(f"Not present in the recorded export: {args.set}/{role}")
        candidates = [name] if not meta else list(dict.fromkeys([name, meta["original"]]))
        for filename in candidates:
            if Path(filename).name != filename or safe_name(filename) != filename:
                raise ValueError("Invalid PNG path in receipt")
            path = folder / filename
            if not path.is_file() or path.resolve().parent != folder:
                continue
            before = receipts.stamp(path)
            if not record and before[2] < inputs[spp][2]:
                raise ValueError(f"Legacy output predates the SPP: {name}")
            digest = receipts.sha256(path)
            if not meta or digest == meta["sha256"]:
                break
        else:
            raise ValueError(f"Missing or changed PNG for {name}. Re-export in Painter.")
        inputs[path] = before
        pixels = imagecodecs.png_decode(path.read_bytes())
        h, w = pixels.shape[:2]
        sizes.add((w, h))
        rows.append(dict(name=name, source=str(path), sha256=digest, width=w, height=h,
                         request_id=record["request_id"] if record else None,
                         preset=record.get("preset") if record else None,
                         evidence="recorded_export" if record else "unverified_existing_png"))
        sources.append(path)
    if len(sizes) != 1:
        raise ValueError("Output resolutions differ")
    with output(args, rows, inputs) as stage:
        if stage is not None:
            for p, row in zip(sources, rows):
                shutil.copyfile(p, stage / row["name"])
    return describe(args, rows)


def check_phase(phase_id):
    if not phase_id:
        raise ValueError(f"Baking needs an active heavy --phase for {RESOURCE} with exclusive editor")
    import workstation_coordination
    phase = workstation_coordination.require_phase(phase_id, resource=RESOURCE)
    if phase["workload"] != "heavy" or not phase["heavy_slot"]:
        raise ValueError("A heavy bake phase is required")
    session = os.environ.get("CODEX_THREAD_ID")
    if session and (phase["provider"] != "Codex" or phase["session_id"] != session):
        raise ValueError("Bake phase belongs to another session")
    return phase["ticket_id"]


def low_info(path):
    receipts.stamp(path)
    result = subprocess.run([str(BAKER), "info", "--list-all", "--list-uv-tiles", str(path)],
                            stdin=subprocess.DEVNULL, capture_output=True, encoding="utf8", errors="replace")
    if result.returncode:
        raise ValueError(f"Cannot inspect Low mesh: {result.stderr[-500:]}")
    return result.stdout


def request_inputs(args):
    """Inspect a completed transfer without claiming its slot or changing its SPP."""
    if not args.spp:
        if args.set:
            raise ValueError("--set requires --spp")
        if not args.low or not (args.high or args.low_as_high):
            raise ValueError("Supply --low and either --high or --low-as-high")
        return {}, {}
    if args.high or args.low_as_high:
        raise ValueError("Use --low to override the stored High/Low inputs")
    spp = args.spp.resolve(strict=True)
    req = spp.with_name(".substance_tools_request.json")
    inputs = {p: receipts.stamp(p) for p in (spp, req)}
    data = json.loads(req.read_text(encoding="utf-8-sig"))
    if (spp.suffix.lower() != ".spp" or data.get("status") != "SUCCESS"
            or not data.get("request_id") or Path(data["spp"]).resolve() != spp):
        raise ValueError("The last successful Substance Tools request must match this exact SPP")
    name, multi = select_set(data, args.set)
    if multi:
        if args.mesh:
            raise ValueError("Cannot override a named Texture Set with --mesh")
        low = Path(data["low_fbx"]).resolve(strict=True)
        inputs[low] = receipts.stamp(low)
        args.mesh = mesh_paths(low_info(low), name)
    configure(args, data, name)
    return inputs, dict(source_request_id=data["request_id"], texture_set=name, source_spp=str(spp))


def configure(args, data, name):
    settings = data["settings"]
    args.low = Path(data["low_fbx"])
    entries = [e for e in data.get("high_entries", []) if e["texture_set"] == name]
    if len(entries) > 1:
        raise ValueError("Ambiguous High entries")
    high = entries[0] if entries else {"fbx": data.get("high_fbx")}
    files = high.get("fbxs") or ([high["fbx"]] if high.get("fbx") else [])
    args.low_as_high = name in settings.get("low_as_high_texture_sets", [])
    args.high = [] if args.low_as_high else [Path(p) for p in files]
    if not args.high and not args.low_as_high:
        raise ValueError("No matching High input. Use explicit --low and --low-as-high if intended.")
    cages = data.get("cage_fbx_by_material") or {}
    matches = [v for k, v in cages.items() if k in (name, "M_" + name)]
    if cages and len(matches) != 1:
        raise ValueError(f"Missing or ambiguous projection cage for {name}")
    cage = matches[0] if cages else data.get("cage_fbx")
    if settings.get("cage") == "FILE" and not (cage or args.cage):
        raise ValueError(f"Missing projection cage for {name}")
    if cage and not args.cage:
        args.cage = Path(cage)
    if args.size is None:
        args.size = settings["resolution"]
    args.aa = args.aa or {"NONE": "none", "X2": "2x2", "X4": "4x4", "X8": "8x8"}[settings["antialiasing"]]
    args.match_names |= settings.get("match") == "BY_MESH_NAME"
    args.ao_same_name |= settings.get("ao_self_occlusion") == "BY_MESH_NAME"
    if "id" in (args.map or []) and not args.id_source:
        args.id_source = {"VERTEX_COLOR": "vertex", "MATERIAL_COLOR": "mesh_color",
                          "FACE_SETS": "vertex"}[settings["id_source"]]


def commands(args, inputs, source, prefix=""):
    args.low = args.low.resolve(strict=True)
    args.high = [p.resolve(strict=True) for p in args.high or []]
    if args.cage:
        args.cage = args.cage.resolve(strict=True)
    if args.size is None:
        args.size = 2048
    paths = [args.low, *(args.high or []), *([args.cage] if args.cage else [])]
    if any(";" in str(p) for p in paths):
        raise ValueError("Semicolons are not allowed in mesh paths")
    for path in paths:
        if path not in inputs:
            inputs[path] = receipts.stamp(path)
    if not 32 <= args.size <= 8192 or args.size & (args.size - 1):
        raise ValueError("Size must be a power of two from 32 through 8192")
    rows = []
    for kind in unique(args.map or ["normal"]):
        sub = BAKES[kind] + ("" if kind == "bent" else ".Raytraced")
        cmd = [str(BAKER), sub, "--output_format", "png", "--output_name", prefix + kind,
               "--output_size", f"{args.size},{args.size}", "--projection.sampling_rate", args.aa or "none"]
        if args.high:
            for high in unique(args.high):
                cmd += ["--high_scene_paths", str(high)]
        else:
            cmd += ["--use_lowdef_as_highdef", "true"]
        if args.cage:
            cmd += ["--use_cage", "true", "--cage_scene_path", str(args.cage)]
        else:
            if not all(math.isfinite(v) and v >= 0 for v in (args.front, args.rear)):
                raise ValueError("Invalid projection distances")
            cmd += ["--projection.max_height", str(args.front), "--projection.max_depth", str(args.rear)]
        if args.match_names:
            cmd += ["--projection.mesh_match_mode", "match_mesh_name"]
        if kind == "ao" and args.ao_same_name:
            cmd += ["--secondary.mesh_match_mode", "match_mesh_name"]
        if kind in ("normal", "world"):
            cmd += ["--output_texture_space", "world_space" if kind == "world" else "tangent_space",
                    "--output_texture_orientation", "directx"]
        if kind == "id":
            cmd += ["--color_source", args.id_source or "mesh_color"]
        if args.cpu:
            cmd += ["--cpu"]
        if args.mesh:
            for mesh in args.mesh:
                cmd += ["--selected_meshes", mesh]
        rows.append(dict(name=prefix + kind + ".png", width=args.size, height=args.size, kind=kind,
                         argv=cmd + [str(args.low)], **source))
    return rows


def handoff_ticket(request):
    """The Painter child shares its exact admitted bake. It never takes a second heavy slot."""
    import workstation_coordination as workstation
    bound = request["workstation_phase"]
    phase = workstation.require_phase(bound["phase_id"], resource="painter:main")
    if (phase["workload"] != "heavy" or not phase["heavy_slot"]
            or bound["pipeline"] != "substance-tools" or bound["resource"] != "painter:main"
            or any(phase[k] != bound[k] for k in ("provider", "session_id", "ticket_id"))
            or not workstation.can_execute(request)):
        raise RuntimeError("Inactive or mismatched Painter bake handoff")
    return phase["ticket_id"]


def handoff_commands(args, data, inputs):
    if data["action"] not in ("CREATE", "UPDATE") or not data["request_id"] or data.get("status") in ("SUCCESS", "FAILED"):
        raise ValueError("Expected the active Blender bake request")
    low = Path(data["low_fbx"]).resolve(strict=True)
    inputs[low] = receipts.stamp(low)
    info = low_info(low)
    rows = []
    observed = data["bake_settings_result"]["texture_sets"]
    selected = set(data.get("rebake_texture_sets") or observed)
    if selected != {name for name, state in observed.items() if state["enabled_bakers"]}:
        raise ValueError("Painter's configured sets differ from the requested bake")
    for index, name in enumerate(sorted(selected)):
        select_set(data, name)
        state = observed[name]
        opt = copy(args)
        opt.mesh = mesh_paths(info, name)
        opt.map = [USAGES[k] for k in unique(state["enabled_bakers"])]
        if ("id" in opt.map and state.get("id_baker_omitted")) or (
                "normal" in opt.map and name in data.get("source_normal_mesh_map_result", {}).get(
                    "normal_baker_omitted_texture_sets", [])):
            raise ValueError(f"Protected ID or normal cannot be replaced for {name}")
        configure(opt, data, name)
        if len(opt.high) > 1:
            raise ValueError("Multiple High scenes per set require native Painter")
        source = dict(source_request_id=data["request_id"], texture_set=name, source_spp=data["spp"])
        batch = commands(opt, inputs, source, f"set{index:03d}_")
        for usage, row in zip(state["enabled_bakers"], batch):
            row["usage"] = usage
        rows.extend(batch)
    return rows


def bake(args):
    if not BAKER.is_file():
        raise FileNotFoundError(str(BAKER))
    if args.handoff:
        if any((args.set, args.mesh, args.high, args.low_as_high, args.cage, args.map, args.id_source,
                args.aa, args.match_names, args.ao_same_name, args.size, args.phase, args.cpu, args.dry_run)):
            raise ValueError("The Painter plugin owns all handoff settings")
        inputs = {args.handoff: receipts.stamp(args.handoff)}
        data = json.loads(args.handoff.read_text(encoding="utf8"))
        args.phase = data["workstation_phase"]["phase_id"]
        def check():
            return handoff_ticket(data)
        ticket = check()
        rows = handoff_commands(args, data, inputs)
    else:
        inputs, source = request_inputs(args)
        rows = commands(args, inputs, source)
        def check():
            return check_phase(args.phase)
        ticket = None if args.dry_run else check()
    with output(args, rows, inputs) as stage:
        if stage is not None:
            for row in rows:
                if check() != ticket:
                    raise RuntimeError("Bake lease changed")
                cmd = row["argv"]
                started = time.perf_counter()
                proc = subprocess.run(cmd[:-1] + ["--output_path", str(stage), cmd[-1]],
                                      cwd=stage, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, encoding="utf8", errors="replace")
                if proc.stdout:
                    print(proc.stdout.rstrip(), file=sys.stderr)
                if proc.returncode:
                    raise RuntimeError(f"Baker exited with {proc.returncode}")
                image = imagecodecs.png_decode((stage / row["name"]).read_bytes())
                if image.shape[:2] != (row["height"], row["width"]):
                    raise RuntimeError("Baker returned incorrect dimensions")
                row.update(min=int(image.min()), max=int(image.max()), phase_id=args.phase,
                           elapsed_ms=round((time.perf_counter() - started) * 1000, 1))
            if check() != ticket:
                raise RuntimeError("Bake lease changed")
    return describe(args, rows)


def verify_bake(spp, inputs, *, request_id=None, action=None):
    req = spp.with_name(".substance_tools_request.json")
    inputs[req] = receipts.stamp(req)
    data = json.loads(req.read_text(encoding="utf-8-sig"))
    backend = data.get("bake_backend_result", {})
    if (not data.get("request_id") or data.get("action") not in ("CREATE", "UPDATE")
            or data.get("status") != "SUCCESS" or Path(data["spp"]).resolve() != spp
            or data.get("native_completion_kind") != "saved"):
        raise ValueError("No matching completed, saved Painter request for this SPP")
    if (request_id is not None and str(data["request_id"]) != request_id
            or action is not None and data["action"] != action):
        raise ValueError("Saved request ID or action does not match the expected bake")
    if backend and Path(backend["saved_spp"]).resolve() != spp:
        raise ValueError("Wrong saved SPP in the bake result")
    with h5py.File(spp, "r") as project:
        if "paint" not in project:
            raise ValueError("Missing Painter project data")
        checked = 0
        if backend.get("used") in ("CLI", "CLI_REUSE"):
            maps = backend["maps"]
            expected = {(name, usage) for name, state in data["bake_settings_result"]["texture_sets"].items()
                        for usage in state["enabled_bakers"]}
            if (not expected or len(maps) != len(expected)
                    or {(m["texture_set"], m["usage"]) for m in maps} != expected):
                raise ValueError("Incomplete CLI bake receipt")
            images = [i for i in items(project) if i.meta.get("indexed")]
            resolution = int(data["settings"]["resolution"])
            for row in maps:
                matches = [i for i in images if i.key.rsplit("/", 1)[-1] == row["resource"]]
                if len(matches) != 1 or any(matches[0].meta.get(k) != resolution for k in ("width", "height")):
                    raise ValueError("Missing or ambiguous embedded map: " + row["resource"])
                checked += 1
    if any(receipts.stamp(p) != original for p, original in inputs.items()):
        raise ValueError("SPP or receipt changed during verification")
    return dict(spp=str(spp), request_id=data["request_id"], action=data["action"],
                backend=backend.get("used", "unknown"), embedded_maps_checked=checked,
                timing_ms={k: v for k, v in backend.items() if k.endswith("_ms")},
                requested=backend.get("requested"), source_request_id=backend.get("source_request_id"),
                reason=backend.get("reason"), relaunches=backend.get("relaunches"))


def parse(argv):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = p.add_subparsers(dest="command", required=True)
    example = '"C:/Program Files/Adobe/Adobe Substance 3D Painter/resources/samples/JadeToad.spp"'
    commands = {
        "list": ("List saved channels and embedded files", example),
        "verify-bake": ("Read the saved Painter receipt and check embedded CLI map names and sizes",
                        "./texture/CliFixture_SP.spp"),
        "extract": ("Read exact keys from list", example + ' --item cache/Toad/BaseColor --out ./toad'),
        "final": ("Reuse Substance Tools PNGs without re-rendering",
                  './texture/asset_SP.spp --set asset --role Color --out ./published --dry-run'),
        "bake": ("Run standalone Adobe mesh baking",
                 '--low ./low.obj --high ./high.obj --map normal --size 512 --out ./maps --dry-run'),
    }
    for name, (help_text, sample) in commands.items():
        cmd = sub.add_parser(name, help=help_text, description=help_text, allow_abbrev=False,
                             epilog=f"uv run painter_offline.py {name} {sample}")
        if name != "bake":
            cmd.add_argument("spp", type=Path)
        if name == "verify-bake":
            cmd.add_argument("--request-id", help="Fail if the saved request ID differs")
            cmd.add_argument("--action", choices=("CREATE", "UPDATE"), help="Require this saved action")
        if name not in ("list", "verify-bake"):
            cmd.add_argument("--out", type=Path, required=True, help="New directory only")
            cmd.add_argument("--dry-run", action="store_true")
        if name == "extract":
            cmd.add_argument("--item", required=True, action="append", help="Exact saved key, repeatable")
        if name == "final":
            cmd.add_argument("--set", required=True, help="Exact native Texture Set")
            cmd.add_argument("--role", action="append", choices=ROLES, help="Repeatable. Default Color Normal Extra")
            cmd.add_argument("--existing", action="store_true",
                             help="Accept unverified existing T_ PNGs when no export index exists")
    cmd = sub.choices["bake"]
    cmd.add_argument("--phase", help=f"Active heavy {RESOURCE} phase, exclusive editor")
    origin = cmd.add_mutually_exclusive_group(required=True)
    origin.add_argument("--low", type=Path)
    origin.add_argument("--spp", type=Path, help="Reuse matching completed Substance Tools transfer inputs")
    origin.add_argument("--handoff", type=Path, help=argparse.SUPPRESS)
    cmd.add_argument("--set", help="Exact Texture Set for --spp (required for multiple sets)")
    group = cmd.add_mutually_exclusive_group()
    group.add_argument("--high", type=Path, action="append", help="High poly input, repeatable")
    group.add_argument("--low-as-high", action="store_true")
    cmd.add_argument("--cage", type=Path)
    cmd.add_argument("--mesh", action="append", help="Select full low mesh path, repeatable")
    cmd.add_argument("--match-names", action="store_true", help="Match _low to _high")
    cmd.add_argument("--ao-same-name", action="store_true", help="Limit AO secondary rays by mesh name")
    cmd.add_argument("--map", action="append", choices=BAKES, help="Repeatable. Default normal")
    cmd.add_argument("--id-source", choices=["mesh_color", "vertex", "scene_id", "mesh_index"])
    cmd.add_argument("--size", type=int)
    cmd.add_argument("--aa", choices=["none", "2x2", "4x4", "8x8"])
    cmd.add_argument("--front", type=float, default=0.01)
    cmd.add_argument("--rear", type=float, default=0.01)
    cmd.add_argument("--cpu", action="store_true")
    return p.parse_args(argv)


def main(argv=None):
    args = parse(argv)
    try:
        if args.command == "bake":
            result = bake(args)
        else:
            args.spp = args.spp.resolve(strict=True)
            if args.spp.suffix.lower() != ".spp":
                raise ValueError("Expected a local .spp")
            inputs = {args.spp: receipts.stamp(args.spp)}
            if args.command == "verify-bake":
                result = verify_bake(args.spp, inputs, request_id=args.request_id, action=args.action)
            elif args.command == "final":
                result = final(args, inputs)
            else:
                with h5py.File(args.spp, "r") as file:
                    result = extract(args, file, inputs)
        print(json.dumps(result, ensure_ascii=True))
        return 0
    except Exception as exc:
        print(json.dumps(dict(error=type(exc).__name__, message=str(exc))), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
