"""Select one Substance Tools Texture Set without guessing from FBX names."""
import re


def _valid_name(name):
    return (isinstance(name, str) and name and name == name.strip()
            and name.isprintable() and "\ufffd" not in name)


def _names(values, kind, field):
    if not isinstance(values, kind) or not values or not all(map(_valid_name, values)):
        raise ValueError(f"Missing or invalid Texture Set names in {field}")
    names = set(values)
    if len(names) != len(values) or any("M_" + name in names for name in names):
        raise ValueError(f"Duplicate or ambiguous Texture Sets in {field}")
    return names


def select_set(data, requested=None) -> tuple[str, bool]:
    """Return the exact set and whether the Low FBX requires mesh filtering.

    Bake Selected names the full project. Ordinary CREATE/UPDATE requests
    instead record all Low hashes and may report only the baked subset.
    """
    if not isinstance(data, dict):
        raise ValueError("Expected a Substance Tools request")
    explicit = "texture_sets" in data
    if explicit:
        names = _names(data["texture_sets"], list, "texture_sets")
    if not explicit or "low_hashes" in data:
        low = _names(data.get("low_hashes"), dict, "low_hashes")
        if explicit and names != low:
            raise ValueError("Texture Sets disagree with low_hashes")
        names = low
    available = names
    if not explicit or "bake_settings_result" in data:
        receipt = data.get("bake_settings_result")
        if not isinstance(receipt, dict):
            raise ValueError("Missing or invalid bake_settings_result")
        available = _names(receipt.get("texture_sets"), dict, "bake_settings_result.texture_sets")
        if not available <= names:
            raise ValueError("Bake settings refer to Texture Sets outside the Low FBX")
    multi = len(names) > 1
    if requested is None:
        if multi:
            raise ValueError("Multiple Texture Sets. Choose one with --set from: "
                             + ", ".join(sorted(available)))
        requested = next(iter(names))
    if not _valid_name(requested) or requested not in available:
        raise ValueError(f"No matching Texture Set in this bake request: {requested!r}")
    return requested, multi


def _field(lines, key):
    values = [value.strip() for label, sep, value in (line.partition(":") for line in lines)
              if sep and label.strip() == key]
    if len(values) != 1 or not _valid_name(values[0]):
        raise ValueError(f"Missing or ambiguous {key} in Adobe baker info")
    return values[0]


def _check_uv(mesh, path):
    # The CLI bakes UV channel 0. Ignore other channels and the scene summary.
    channels = re.split(r"(?m)(?=^    \S)", mesh)
    base = [part for part in channels if part.startswith("    UV 0:")]
    if len(base) != 1:
        raise ValueError(f"Missing or ambiguous UV 0 for {path}")
    lines = base[0].splitlines()
    if _field(lines, "UV tiles") != "0x0" or _field(lines, "Udim tiles") != "1001":
        raise ValueError(f"Only UV tile 1001 is supported for {path}")


def mesh_paths(info_text, name) -> list[str]:
    """Read Designer 'info --list-all --list-uv-tiles' for exactly one Low scene."""
    if not _valid_name(name) or not isinstance(info_text, str) or "\ufffd" in info_text:
        raise ValueError("Invalid Texture Set or unreadable Adobe baker info")
    blocks = re.split(r"(?m)(?=^  \S)", info_text)
    meshes = [block for block in blocks if block.startswith("  Mesh:")]
    if (len(re.findall(r'(?m)^File "', info_text)) > 1 or not meshes
            or len(meshes) != len(re.findall(r"(?m)^[ \t]*Mesh:", info_text))):
        raise ValueError("Expected one Low scene with unambiguous Mesh records")
    paths = []
    seen = set()
    materials = set()
    for mesh in meshes:
        lines = mesh.splitlines()
        path = _field(lines, "Path")
        material = _field(lines, "Material ID")
        if (not path.startswith("/") or any(part in ("", ".", "..") for part in path.split("/")[1:])
                or path in seen):
            raise ValueError(f"Invalid or duplicate Low mesh path: {path}")
        seen.add(path)
        if material in (name, "M_" + name):
            materials.add(material)
            _check_uv(mesh, path)
            paths.append(path)
    if len(materials) != 1:
        raise ValueError(f"Missing or ambiguous Low Material ID for Texture Set {name!r}")
    return paths
