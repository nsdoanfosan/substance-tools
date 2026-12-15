"""Read saved Painter HDF5 payloads. Never render a layer stack or edit the SPP."""
from __future__ import annotations

from dataclasses import dataclass
import io
import re
import struct

import h5py
import imagecodecs
import lz4.block
import numpy as np

# Known Painter 12 texture-cache slots. Unknown slots keep their numeric IDs.
CHANNELS = {"0": "BaseColor", "1": "Height", "7": "Roughness",
            "13": "Metallic", "22": "Normal"}
# GL internal format -> channels, storage type
GL = {0x8C43: (4, "u1"), 0x8058: (4, "u1"), 0x805B: (4, "<u2"),
      0x881A: (4, "<f2"), 0x8814: (4, "<f4"), 0x822B: (2, "u1"),
      0x822C: (2, "<u2"), 0x822F: (2, "<f2"), 0x8230: (2, "<f4")}
PIXELS = {"BGRA8": (4, "u1"), "RGBA8": (4, "u1"), "RGBA16": (4, "<u2"),
          "RGBA16F": (4, "<f2"), "RGBA32F": (4, "<f4"),
          "LUM8": (1, "u1"), "LUM16": (1, "<u2"), "LUM16F": (1, "<f2"),
          "LUM32F": (1, "<f4")}
MAX_BYTES = 1024**3


class Stream(io.BytesIO):
    def take(self, n):
        if n < 0 or n > MAX_BYTES:
            raise ValueError("Invalid record length")
        data = self.read(n)
        if len(data) != n:
            raise ValueError("Truncated SPP record")
        return data

    def number(self, n=4):
        return int.from_bytes(self.take(n), "big")

    def count(self, limit=65536):
        value = self.number()
        if value > limit:
            raise ValueError("Unsupported SPP record count")
        return value

    def string(self):
        return self.take(self.count()).decode("utf-16be")


def header(data):
    """Small Qt QVariantMap at the start of cache v1 and image v2 records."""
    r = Stream(data)
    result = {}
    for _ in range(r.count(64)):
        key = r.string()
        kind = r.number()
        if r.number(1) or kind not in (2, 3, 4, 5, 10) or key in result:
            raise ValueError("Unsupported SPP image header")
        result[key] = r.string() if kind == 10 else r.number(8 if kind in (4, 5) else 4)
    return result, r.tell()


def member(group, name, cls):
    if "/" in name or name in ("", ".", "..") or not isinstance(group.get(name, getlink=True), h5py.HardLink):
        raise ValueError(f"Missing or indirect SPP member: {name}")
    obj = group[name]
    if not isinstance(obj, cls):
        raise ValueError(f"Unexpected SPP member: {name}")
    if cls == h5py.Dataset and (obj.is_virtual or obj.external or obj.ndim != 1 or obj.dtype != np.uint8):
        raise ValueError(f"Unsupported SPP dataset: {name}")
    return obj


def read(node, limit=MAX_BYTES):
    if node.size > limit:
        raise ValueError(f"SPP member too large: {node.name}")
    return node[:].tobytes()


def labels(file):
    if "resources.toc" not in file:
        return {}
    r = Stream(read(member(file, "resources.toc", h5py.Dataset), 32 << 20))
    names = {}
    for _ in range(r.count()):
        r.string()  # resource class
        for _ in range(r.count()):
            label, sep, key = r.string().partition("?version=")
            if sep:
                names.setdefault(key, []).append(label.lstrip("/"))
    return names


def material_label(doc, uid):
    # In DataMaterial, a length-prefixed UTF-8 name immediately precedes its uint64 UID.
    end = doc.find(struct.pack("<Q", int(uid)))
    for start in range(end - 5, max(-1, end - 1029), -1):
        if struct.unpack_from("<I", doc, start)[0] == end - start - 4:
            try:
                name = doc[start + 4:end].decode()
            except UnicodeError:
                continue
            if name.isprintable():
                return name
    return uid


def tile_names(index, names):
    r = Stream(read(index, 2 << 20))
    if r.take(8) != b".S4TID.." or r.number() != 1 or r.number():
        return
    key = index.name.rsplit("/", 1)[1]
    for _ in range(r.count(4096)):
        u, v = r.number(), r.number()
        ref = r.take(r.count(128)).decode("ascii")
        for label in names.get(key, [key]):
            names.setdefault(ref, []).append(f"{label}@{u},{v}")


@dataclass
class Item:
    key: str
    data: h5py.Dataset
    meta: dict

    def describe(self):
        return dict(key=self.key, stored_bytes=self.data.size, **self.meta)

    def write(self, target):
        buf = read(self.data)
        if self.key.startswith("file/"):
            target.write_bytes(buf)
            return
        a, start = header(buf)
        raw = memoryview(buf)[start:]
        if self.key.startswith("cache/"):
            size = a["bufferSize"]
            if a["compression"] != "lz4" or a["version"] != "v1" or int.from_bytes(raw[:4], "big") != len(raw) - 4:
                raise ValueError("Unsupported or incomplete cache")
            pixels = unpack(raw[4:], a, size)[::-1]
            if pixels.shape[2] == 2:
                pixels = pixels[:, :, 0]  # scalar, second component is coverage
        else:
            if a["version"] != "v2":
                raise ValueError("Unsupported embedded image version")
            icc = a.get("ICCdataSize", 0)
            if icc:
                raw = raw[:-icc]
            if a["compression"] == "jp2":
                pixels = decode_tiles(raw, a)
            elif a["compression"] == "lz4" and len(raw) == a["dataSizeLZ4"]:
                pixels = unpack(raw, a, a["dataSizeRaw"])
                if a["format"] == "BGRA8":
                    pixels = pixels[:, :, [2, 1, 0, 3]]
                elif pixels.shape[2] == 1:
                    pixels = pixels[:, :, 0]
            else:
                raise ValueError("Unsupported image compression or size")
        pixels = np.ascontiguousarray(pixels)
        if pixels.dtype.kind == "f":
            import tifffile
            tifffile.imwrite(target, pixels, photometric="rgb" if pixels.ndim == 3 else "minisblack",
                             metadata=None)
        else:
            target.write_bytes(imagecodecs.png_encode(pixels))


def layout(a):
    w, h = a["width"], a["height"]
    channels, fmt = GL[a["internalFormat"]] if "internalFormat" in a else PIXELS[a["format"]]
    row = w * channels * np.dtype(fmt).itemsize
    if not (0 < w <= 16384 and 0 < h <= 16384 and row * h <= MAX_BYTES):
        raise ValueError("Unsupported dimensions")
    if a.get("pitch", row) != row or a.get("dataSizeRaw", row * h) != row * h:
        raise ValueError("Unexpected SPP pixel stride")
    return h, w, channels, np.dtype(fmt)


def unpack(raw, a, size):
    h, w, channels, dtype = layout(a)
    if size != h * w * channels * dtype.itemsize:
        raise ValueError("Unexpected SPP buffer size")
    pixels = lz4.block.decompress(raw, uncompressed_size=size)
    return np.frombuffer(pixels, dtype).reshape(h, w, channels)


def decode_tiles(raw, a):
    h, w, channels, dtype = layout(a)
    if channels not in (1, 4) or dtype.kind != "u" or not 0 < a["tilesCount"] <= 16384:
        raise ValueError("Unsupported JPEG 2000 tiling")
    result = np.empty((h, w, channels) if channels == 4 else (h, w), dtype)
    coverage = np.zeros((h, w), dtype=bool)
    pos = 0
    for _ in range(a["tilesCount"]):
        x, y, right, bottom, size = struct.unpack_from("<IIIIQ", raw, pos)
        pos += 24
        if not (x < right <= w and y < bottom <= h and pos + size <= len(raw)):
            raise ValueError("Invalid JPEG 2000 tile bounds")
        covered = coverage[y:bottom, x:right]
        if covered.any() or raw[pos + 4:pos + 8] != b"jP  ":
            raise ValueError("Invalid or overlapping JPEG 2000 tiles")
        if struct.unpack_from(">II", raw, pos + 48) != covered.shape:
            raise ValueError("JPEG 2000 tile dimensions do not match")
        tile = imagecodecs.jpeg2k_decode(raw[pos:pos + size])
        dest = result[y:bottom, x:right]
        if tile.dtype != dtype or tile.shape[:2] != covered.shape:
            raise ValueError("Unexpected JPEG 2000 tile format")
        if channels == 4 and tile.shape == (*covered.shape, 3):
            dest[:, :, :3] = tile
            dest[:, :, 3] = np.iinfo(dtype).max
        elif tile.shape == dest.shape:
            dest[:] = tile
        else:
            raise ValueError("Unexpected JPEG 2000 component count")
        covered[:] = True
        pos += (size + 7) & ~7
    if pos != len(raw) or not coverage.all():
        raise ValueError("Incomplete JPEG 2000 image")
    return result


def items(file):
    """Enumerate only saved payloads. Never follow HDF5 external links."""
    if "paint" not in file:
        raise ValueError("No Painter project data")
    paint = member(file, "paint", h5py.Group)
    if "texture-cache" in file:
        cache = member(file, "texture-cache", h5py.Group)
        doc = read(member(paint, "document.bin", h5py.Dataset), 256 << 20)
        for uid in cache:
            if not uid.isdecimal():
                continue
            group = member(cache, uid, h5py.Group)
            name = material_label(doc, uid)
            for stack_id in group:
                stack = member(group, stack_id, h5py.Group)
                label = name if len(group) == 1 else f"{name}@{stack_id}"
                active = None
                if "list" in stack:
                    index = read(member(stack, "list", h5py.Dataset), 1 << 20)
                    if len(index) % 16:
                        raise ValueError("Unsupported cache index")
                    active = {str(n) for n, in struct.iter_unpack(">12xI", index)}
                for slot in stack:
                    if not slot.isdecimal() or (active is not None and slot not in active):
                        continue
                    node = member(stack, slot, h5py.Dataset)
                    key = f"cache/{label}/{CHANNELS.get(slot, slot)}"
                    yield describe_image(key, node, texture_set=name, uid=uid, slot=slot, stack_id=stack_id)
    if "resources" in file:
        names = labels(file)
        resources = member(file, "resources", h5py.Group)
        images = []
        for key in resources:
            if not re.fullmatch(r"[a-f0-9]{40}(\.image|\.sbsar)?", key):
                continue
            node = member(resources, key, h5py.Dataset)
            if key.endswith(".sbsar"):
                yield Item("file/" + key, node, {"ext": ".sbsar", "names": names.get(key, [])})
            elif node[:8].tobytes() == b".S4TID..":
                tile_names(node, names)
            else:
                images.append((key, node))
        for key, node in images:
            aliases = names.get(key, [])
            for alias in dict.fromkeys(aliases or [key]):
                yield describe_image("image/" + alias, node, resource=key, indexed=bool(aliases))
    if "scene.assbin" in paint:
        yield Item("file/scene.assbin", member(paint, "scene.assbin", h5py.Dataset), {"ext": ".assbin"})


def describe_image(key, node, **info):
    try:
        a, _ = header(node[:4096].tobytes())
        h, w, _, dtype = layout(a)
        info.update(width=w, height=h, format=a.get("format") or hex(a["internalFormat"]),
                    compression=a["compression"], icc_bytes=a.get("ICCdataSize", 0),
                    ext=".tif" if dtype.kind == "f" else ".png")
    except (ValueError, TypeError, KeyError, struct.error) as exc:
        info.update(unsupported=str(exc))
    return Item(key, node, info)
