"""Compute only configured mesh maps off the UI thread, under the original Painter lease."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import time

from .offline_exports import sha256, stamp

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / 'painter_offline.py'
BAKER = Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'Adobe/Adobe Substance 3D Designer/substance3d_baker.exe'
CACHE_KEY = 'st_cli_mesh_maps_v1'
NATIVE_DEFAULT = 'fresh bake defaults to Painter to avoid CLI process and import overhead'


def expected_maps(request):
    states = request['bake_settings_result']['texture_sets']
    return {(name, usage) for name, state in states.items() for usage in state['enabled_bakers']}


def _children(stream, pos, limit):
    """Read only the node headers in a binary FBX 7400 container, skipping mesh arrays."""
    while pos + 13 <= limit:
        stream.seek(pos)
        end, _, length, size = struct.unpack('<IIIB', stream.read(13))
        if not end:
            return
        name = stream.read(size)
        start = stream.tell()
        if start + length > end or end > limit:
            raise ValueError('Invalid FBX node extent')
        yield name, start, start + length, end
        pos = end


def _id_fields(stream):
    # Blender derives IDs from Python's per-process hash. Label the declarations
    # in file order and rewrite BOTH ends of each edge with those same labels.
    # Only handle static mesh-only exports. Never mask geometry or material bytes.
    ids = {bytes(8): bytes(8)}
    fields = {}
    for group, _, first, limit in _children(stream, 27, os.fstat(stream.fileno()).st_size):
        if group not in (b'Documents', b'Objects', b'Connections'):
            continue
        for name, start, stop, _ in _children(stream, first, limit):
            data = stream.read(min(25, stop - start))
            if group == b'Connections':
                if (name != b'C' or len(data) != 25 or data[:7] != b'S\x02\0\0\0OO'
                        or data[7:8] != b'L' or data[16:17] != b'L'):
                    return {}
                for pos in (8, 17):
                    key = data[pos:pos+8]
                    if key not in ids:
                        return {}
                    fields[start + pos] = ids[key]
            elif group == b'Documents' and name == b'Count':
                continue
            else:
                if name not in (b'Document', b'Geometry', b'Model', b'Material') or data[:1] != b'L':
                    return {}
                key = data[1:9]
                if len(key) != 8 or key in ids:
                    return {}
                ids[key] = len(ids).to_bytes(8, 'little')
                fields[start+1] = ids[key]
    return fields


def mesh_digest(path):
    """Normalize Blender's export clock and volatile IDs, retaining the connection graph."""
    before = stamp(path)
    with Path(path).open('rb') as stream:
        header = bytearray(stream.read(512))
        fields = {}
        if (header.startswith(b'Kaydara FBX Binary  \0\x1a\0\xe8\x1c\0\0')
                and b'FBXHeaderExtension' in header[:70] and b'Blender' in header[397:]
                and b'CreationTimeStamp' in header[:190]):
            for field in (b'Year', b'Month', b'Day', b'Hour', b'Minute', b'Second', b'Millisecond'):
                key = bytes([len(field)]) + field + b'I'
                offset = header.index(key, 207, 372) + len(key)
                header[offset:offset+4] = bytes(4)
            fields = _id_fields(stream)
            stream.seek(len(header))
        digest = hashlib.sha256(header)
        for pos, label in fields.items():
            while stream.tell() < pos:
                block = stream.read(min(pos - stream.tell(), 1024 * 1024))
                if not block:
                    raise ValueError('Truncated FBX')
                digest.update(block)
            digest.update(label)
            stream.seek(pos + 8)
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    if before != stamp(path):
        raise RuntimeError('Mesh changed during digest')
    return digest.hexdigest()


def input_key(req):
    # Sorting sets affects only iteration. Keep the original ordering of High files.
    selected = sorted({name for name, _ in expected_maps(req)})
    entries = [e for e in req.get('high_entries', []) if e['texture_set'] in selected]
    cages = req.get('cage_fbx_by_material') or {}
    paths = {req['low_fbx'], req.get('cage_fbx'), req.get('high_fbx'), *cages.values()}
    for entry in entries:
        paths.update(entry.get('fbxs') or [entry.get('fbx')])
    payload = dict(
        spp=req['spp'], settings={'manual_bake_start': False, **req['settings']},
        maps=sorted(expected_maps(req)), cages=cages,
        low=req['low_fbx'], high=req.get('high_fbx'), cage=req.get('cage_fbx'),
        entries=[(e['texture_set'], e.get('fbxs') or [e.get('fbx')]) for e in entries],
        meshes={p: mesh_digest(p) for p in paths if p}, baker=stamp(BAKER),
        worker=sha256(SCRIPT), selector=sha256(ROOT / 'bake_sets.py'))
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def versions(sp, request, sets):
    versions = []
    for name, usage in sorted(expected_maps(request)):
        ts = sets[name]
        rid = ts.get_mesh_map_resource(getattr(sp.textureset.MeshMapUsage, usage))
        found = sp.resource.Resource.retrieve(rid) if rid else []
        if len(found) != 1:
            return None
        url = found[0].identifier().url()
        if not url or '?version=' not in url:
            return None
        versions.append(url)
    return versions or None


def remember(sp, req, sets, metadata):
    result = req['bake_backend_result']
    current = versions(sp, req, sets)
    if current:
        result['versions'] = current
        record = dict(key=result['input_key'], maps=result['maps'], versions=current,
                      request_id=req['request_id'])
        metadata.set(CACHE_KEY, json.dumps(record, sort_keys=True))
    else:
        metadata.set(CACHE_KEY, "")


def _stable_versions(urls):
    # The project0/project1 mount changes on reopen. Keep the exact path and version.
    return [re.sub(r'^resource://project[0-9]+/', 'resource://project/', url) for url in urls]


def reuse(sp, req, sets, metadata):
    """Match what is actually assigned in this project, including Painter resource versions."""
    raw = metadata.get(CACHE_KEY)
    if not raw:
        return False
    record = json.loads(raw)
    current = versions(sp, req, sets)
    if not current or not record.get('versions') or _stable_versions(current) != _stable_versions(record['versions']):
        return False
    if input_key(req) != record['key']:
        return False
    result = dict(requested='AUTO', used='CLI_REUSE', reason='retained verified CLI maps and their original projection',
                  input_key=record['key'], source_request_id=record['request_id'],
                  maps=record['maps'], versions=current, bake_ms=0, import_ms=0)
    verify(sp, dict(req, bake_backend_result=result), sets)
    req['bake_backend_result'] = result
    return True


def native_reason(req):
    mode = req.get('bake_backend', 'AUTO')
    if mode not in ('AUTO', 'CLI', 'PAINTER'):
        raise ValueError('Unknown Painter bake backend')
    if mode == 'PAINTER':
        return 'explicit Painter bake'
    if not req.get('workstation_phase'):
        return 'manual session without an admitted Painter phase'
    if not req.get('settings') or not req.get('bake_settings_result', {}).get('texture_sets'):
        return 'missing configured CLI map selection'
    settings = req['settings']
    if (settings.get('manual_bake_start') or req.get('manual_bake_start')
            or req.get('id_only') or req.get('strict_bake_settings')):
        return 'manual, authored ID migration or strict source contract'
    if req.get('reuse_existing_painter_sources'):
        return 'native embedded source preservation'
    if any(len(entry.get('fbxs', [])) > 1 for entry in req.get('high_entries', [])
           if entry['texture_set'] in req['bake_settings_result']['texture_sets']
           and req['bake_settings_result']['texture_sets'][entry['texture_set']]['enabled_bakers']):
        return 'multiple High files for one Texture Set'
    if not expected_maps(req):
        return 'no eligible maps'
    if mode == 'AUTO':
        return NATIVE_DEFAULT
    if not BAKER.is_file() or not SCRIPT.is_file() or not shutil.which('uv'):
        return 'Adobe baker or offline runner unavailable'
    return ''


class Job:
    def __init__(self, req):
        self.started = time.perf_counter()
        self.temp = tempfile.TemporaryDirectory(prefix='ST-CLI-')
        self.root = Path(self.temp.name)
        self.out = self.root / 'maps'
        self.log = self.root / 'errors.log'
        plan = self.root / 'request.json'
        # The configured snapshot is private. Only Painter owns the actual pending ticket.
        plan.write_text(json.dumps(req, ensure_ascii=True), encoding='utf8')
        env = os.environ.copy()
        for key in ('PYTHONHOME', 'PYTHONPATH', 'VIRTUAL_ENV', 'QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH', 'OCIO'):
            env.pop(key, None)
        with self.log.open('wb') as errors:
            self.process = subprocess.Popen(
                [shutil.which('uv'), 'run', '--offline', str(SCRIPT), 'bake',
                 '--handoff', str(plan), '--out', str(self.out)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
                cwd=self.root, env=env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))

    def result(self, request):
        if self.process.returncode != 0:
            raise RuntimeError('CLI worker failed: ' + self.log.read_text(encoding='utf8', errors='replace')[-700:])
        manifest = json.loads((self.out / 'manifest.json').read_text(encoding='utf8'))
        return validate(request, self.out, manifest)


def validate(request, folder, manifest):
    """Validate the complete batch before importing a single project resource."""
    rows = manifest['files']
    expected = expected_maps(request)
    if (manifest.get('operation') != 'bake' or not expected or len(rows) != len(expected)
            or len({row['name'].casefold() for row in rows}) != len(rows)
            or {(row['texture_set'], row['usage']) for row in rows} != expected):
        raise ValueError('CLI output does not cover the exact enabled Painter maps')
    if not manifest['inputs'] or any(stamp(item[0]) != item for item in manifest['inputs']):
        raise ValueError('CLI inputs changed before import')
    size = int(request['settings']['resolution'])
    for row in rows:
        path = folder / row['name']
        if (row['phase_id'] != request['workstation_phase']['phase_id']
                or row['source_request_id'] != request['request_id'] or row['source_spp'] != request['spp']
                or (row['width'], row['height']) != (size, size)
                or path.name != row['name'] or path.suffix != '.png' or path.resolve().parent != folder.resolve()
                or path.is_symlink() or sha256(path) != row['sha256']):
            raise ValueError('Invalid CLI target, size or digest: ' + row['name'])
    return rows


def assign(sp, request, folder, rows, sets, guard):
    """Import named embedded resources only for exact enabled usages, with readback."""
    result = []
    for row in rows:
        guard()
        ts = sets[row['texture_set']]
        usage = getattr(sp.textureset.MeshMapUsage, row['usage'])
        # Never trust an existing resource by name. Its contents may have been replaced.
        signature = hashlib.sha256((str(request['request_id']) + ':' + row['sha256']).encode()).hexdigest()
        name = 'ST_CLI_' + row['name'][:-4] + '_' + signature[:20]
        resource = sp.resource.import_project_resource(
            str(folder / row['name']), sp.resource.Usage.TEXTURE, name=name, group='Substance Tools')
        ts.set_mesh_map_resource(usage, resource.identifier())
        actual = ts.get_mesh_map_resource(usage)
        if not actual or actual.name != name:
            raise RuntimeError('Painter did not assign the expected ' + name)
        result.append(dict(texture_set=row['texture_set'], usage=row['usage'], resource=name,
                           sha256=row['sha256'], elapsed_ms=row['elapsed_ms']))
    request['bake_backend_result']['maps'] = result


def verify(sp, request, sets):
    result = request['bake_backend_result']
    if result.get('versions') and versions(sp, request, sets) != result['versions']:
        raise RuntimeError('CLI resource version changed')
    if {(m['texture_set'], m['usage']) for m in result['maps']} != expected_maps(request):
        raise RuntimeError('Incomplete CLI assignments')
    for row in result['maps']:
        ts = sets[row['texture_set']]
        usage = getattr(sp.textureset.MeshMapUsage, row['usage'])
        if getattr(ts.get_mesh_map_resource(usage), 'name', None) != row['resource']:
            raise RuntimeError('CLI resource no longer assigned: ' + row['resource'])
