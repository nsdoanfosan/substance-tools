"""Small local receipts for the last saved Substance Tools export. Stdlib only."""
import hashlib
import json
import os
from pathlib import Path
import tempfile


def stamp(path):
    p = Path(path).resolve(strict=True)
    st = p.stat()
    if not p.is_file() or getattr(st, "st_file_attributes", 0) & 0x441000:
        raise ValueError(f"Not a local regular file: {p}")
    return [os.path.normcase(str(p)), st.st_size, st.st_mtime_ns, st.st_ino]


def sha256(path):
    before = stamp(path)
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if stamp(path) != before:
        raise ValueError(f"Changed during read: {path}")
    return digest.hexdigest()


def receipt_path(spp):
    key = hashlib.sha256(os.path.normcase(str(Path(spp).resolve())).encode()).hexdigest()
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share")
    return base / "SubstanceTools" / "offline" / (key + ".json")


def canonical(name):
    # Mirror core.painter_export_canonical_replacements without importing bpy.
    stem = Path(name).stem.removeprefix("T_").removeprefix("M_")
    return "T_" + stem + ".png"


def capture(request, textures, before):
    if before is None or before != stamp(request["spp"]) or request.get("alpha_normal_visibility") is not None:
        return None
    root = Path(request["texture_dir"]).resolve(strict=True)
    files = {}
    for group, paths in textures.items():
        for value in paths:
            path = Path(value)
            if not path.is_absolute():
                path = root / path
            path = path.resolve(strict=True)
            if path.parent != root or path.suffix.lower() != ".png":
                raise ValueError("Export path is outside the flat PNG output directory")
            key = canonical(path.name)
            if key in files:
                raise ValueError("Ambiguous canonical output")
            files[key] = dict(original=path.name, sha256=sha256(path), group=group[0])
    if not files or before != stamp(request["spp"]):
        return None
    return dict(version=1, spp=before, request_id=request["request_id"],
                preset=request.get("preset"), texture_dir=str(root), files=files)


def publish(spp, record):
    if not record:
        return
    target = receipt_path(spp)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(json.dumps(record, ensure_ascii=False).encode("utf-8"))
    try:
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def lookup(spp):
    path = receipt_path(spp)
    if not path.exists():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    if record.get("version") != 1 or record.get("spp") != stamp(spp):
        raise ValueError("SPP changed since the last recorded export. A fresh Painter export is required.")
    if "spp_sha256" in record and sha256(spp) != record["spp_sha256"]:
        raise ValueError("SPP bytes do not match the recorded project")
    return record
