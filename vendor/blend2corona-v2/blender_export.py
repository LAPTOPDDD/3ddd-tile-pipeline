"""Blender -> 3ds Max Corona Legacy Bridge v2 (Export + Asset Passport Support).

Supports TWO modes seamlessly:
  1. PASSPORT mode: When `asset_materials.json` exists next to `<Model>.blend`, uses its
     authoritative material classes (METAL, SEMI_METAL, GLASS, CARPAINT_COAT, FABRIC,
     WOOD, FOLIAGE, LEATHER, RUBBER_MATTE, CERAMIC_STONE, EMISSIVE, DIELECTRIC),
     texture paths under `textures/`, clearcoat/sheen/foliage settings, and validates them.
  2. AUTO mode: When no `asset_materials.json` exists, automatically reads Blender shader
     graphs and classifies every material (100% backward-compatible with v1).

Headless CLI:
    blender -b model.blend --python blender_export.py -- --out path/to/output_folder [--scope AUTO|SCENE|SELECTED|COLLECTION] [--passport path/to/asset_materials.json] [--bake-size 2048] [--no-lights] [--overwrite]
"""
bl_info = {
    'name': 'Corona Bridge v2 — Export package',
    'author': 'Corona Bridge',
    'version': (2, 1, 0),
    'blender': (4, 2, 0),
    'location': 'File > Export',
    'category': 'Import-Export',
}

import argparse
import collections
import csv
import hashlib
import json
import math
import os
import re
import shutil
import struct
import sys
import tempfile
import zlib
from pathlib import Path

import bpy
import numpy as np
from bpy.props import BoolProperty, EnumProperty, IntProperty, StringProperty

FORMAT = 'blender-corona-package'
VERSION = 2
SURFACES = {'MESH', 'CURVE', 'SURFACE', 'FONT', 'META'}
STUDIO_COLLECTION_RE = re.compile(
    r'^(studio|references?.*|ref_.*|backdrop|cameras?|studio_lights?)$',
    re.IGNORECASE,
)

VALID_CLASSES = {
    'METAL', 'SEMI_METAL', 'GLASS', 'CARPAINT_COAT', 'FABRIC', 'WOOD',
    'FOLIAGE', 'LEATHER', 'RUBBER_MATTE', 'CERAMIC_STONE', 'EMISSIVE', 'DIELECTRIC',
    'FABRIC_TRANSLUCENT', 'SSS', 'MIXED_METAL_MAP',
}

FIELDS = {
    'color': 'Base Color',
    'roughness': 'Roughness',
    'metal': 'Metallic',
    'ior': 'IOR',
    'specular': 'Specular IOR Level',
    'transmission': 'Transmission Weight',
    'coat': 'Coat Weight',
    'coat_roughness': 'Coat Roughness',
    'coat_ior': 'Coat IOR',
    'sheen': 'Sheen Weight',
    'sheen_roughness': 'Sheen Roughness',
    'sheen_color': 'Sheen Tint',
    'alpha': 'Alpha',
    'emission': 'Emission Color',
    'emission_strength': 'Emission Strength',
    'anisotropy': 'Anisotropic',
    'anisotropy_rotation': 'Anisotropic Rotation',
    'sss': 'Subsurface Weight',
}


def enc(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def key(s):
    return hashlib.sha256(s.encode('utf8')).hexdigest()[:12].upper()


def stem(s):
    return re.sub(r'[^\w-]+', '_', s, flags=re.ASCII).strip('_')[:45] or 'asset'


def sha(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def value(sock):
    v = sock.default_value
    return [float(x) for x in v][:3] if hasattr(v, '__len__') else float(v)


def linked(sock):
    return sock.links[0].from_socket if sock and sock.is_linked else None


def num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def rgb3(x):
    if isinstance(x, (list, tuple)):
        return [float(v) for v in x[:3]]
    return [float(x)] * 3


def mono(x):
    return float(x) if num(x) else sum(a * b for a, b in zip(rgb3(x), (0.2126, 0.7152, 0.0722)))


def clamp01(x):
    return max(0.0, min(1.0, float(x)))


def eval_mix(f, a, b, op='mix'):
    if op == 'mix':
        if num(f) and f <= 0:
            return a
        if num(f) and f >= 1:
            return b
        if a == b:
            return a
        if num(f) and not isinstance(a, dict) and not isinstance(b, dict):
            if num(a) and num(b):
                return a * (1.0 - f) + b * f
            aa, bb = rgb3(a), rgb3(b)
            return [x * (1.0 - f) + y * f for x, y in zip(aa, bb)]
        return {'op': 'mix', 'factor': f, 'a': a, 'b': b}
    if not isinstance(a, dict) and not isinstance(b, dict) and num(f):
        aa, bb = (float(a), float(b)) if num(a) and num(b) else (rgb3(a), rgb3(b))

        def comb(x, y):
            if op == 'multiply':
                return x * y
            if op == 'add':
                return x + y
            if op == 'subtract':
                return x - y
            if op == 'screen':
                return 1.0 - (1.0 - x) * (1.0 - y)
            return y

        if num(a) and num(b):
            return aa * (1.0 - f) + comb(aa, bb) * f
        return [x * (1.0 - f) + comb(x, y) * f for x, y in zip(aa, bb)]
    if op == 'multiply' and num(f) and f >= 1.0:
        if (num(a) and a == 1.0) or a == [1.0, 1.0, 1.0]:
            return b
        if (num(b) and b == 1.0) or b == [1.0, 1.0, 1.0]:
            return a
        if (num(a) and a == 0.0) or (num(b) and b == 0.0):
            return 0.0
    return {'op': op, 'factor': f, 'a': a, 'b': b}


def eval_ramp(factor, stops):
    if not stops:
        return [0.0, 0.0, 0.0]
    stops = sorted(stops, key=lambda item: item[0])
    if num(factor):
        t = clamp01(factor)
        if t <= stops[0][0]:
            return list(stops[0][1])
        if t >= stops[-1][0]:
            return list(stops[-1][1])
        for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
            if p0 <= t <= p1:
                u = (t - p0) / max(1e-8, p1 - p0)
                return [x * (1.0 - u) + y * u for x, y in zip(c0, c1)]
        return list(stops[-1][1])
    return {'op': 'ramp', 'factor': factor, 'stops': [[float(p), rgb3(c)] for p, c in stops]}


def png_gray(path, ar):
    h, w = ar.shape
    ar = np.ascontiguousarray(ar[::-1])
    scan = np.zeros((h, w + 1), np.uint8)
    scan[:, 1:] = ar

    def chunk(tag, body):
        return struct.pack('>I', len(body)) + tag + body + struct.pack('>I', zlib.crc32(tag + body) & 0xFFFFFFFF)

    path.write_bytes(
        b'\x89PNG\r\n\x1a\n'
        + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 0, 0, 0, 0))
        + chunk(b'IDAT', zlib.compress(scan.tobytes(), 5))
        + chunk(b'IEND', b'')
    )


def node_out(tree):
    return tree.get_output_node('CYCLES') or tree.get_output_node('ALL')


class Unsupported(Exception):
    pass


def bitmap_leaves(x):
    if isinstance(x, dict):
        if x.get('op') == 'bitmap':
            yield x
        else:
            for v in x.values():
                yield from bitmap_leaves(v)
    elif isinstance(x, list):
        for v in x:
            yield from bitmap_leaves(v)


def classify_material(pbr):
    """Automatic physical classification when no asset_materials.json passport entry exists."""
    metal = pbr.get('metal', 0.0)
    trans = pbr.get('transmission', 0.0)
    emit_s = pbr.get('emission_strength', 0.0)
    transl = pbr.get('translucency', 0.0)
    sheen = pbr.get('sheen', 0.0)
    coat = pbr.get('coat', 0.0)
    alpha = pbr.get('alpha', 1.0)
    sss = pbr.get('sss', 0.0)

    is_metal_map = isinstance(metal, dict)
    is_trans_map = isinstance(trans, dict)
    m = 0.0 if is_metal_map else mono(metal)
    t = 0.0 if is_trans_map else mono(trans)
    e = 1.0 if isinstance(emit_s, dict) else mono(emit_s)
    tr = 1.0 if isinstance(transl, dict) else mono(transl)
    sh = 1.0 if isinstance(sheen, dict) else mono(sheen)
    ct = 1.0 if isinstance(coat, dict) else mono(coat)
    ss = 1.0 if isinstance(sss, dict) else mono(sss)

    if is_metal_map:
        return 'MIXED_METAL_MAP'
    if e >= 0.5 and t < 0.2 and m < 0.2:
        return 'EMISSIVE'
    if is_trans_map or (t >= 0.45 and m < 0.2):
        return 'GLASS'
    if (isinstance(alpha, dict) or mono(alpha) < 0.99) and tr >= 0.1:
        return 'FOLIAGE'
    if ct >= 0.35 and (m >= 0.25 or mono(pbr.get('coat_roughness', 0.03)) <= 0.12):
        return 'CARPAINT_COAT'
    if m >= 0.70:
        return 'METAL'
    if m >= 0.15:
        return 'SEMI_METAL'
    if tr >= 0.05 or sh >= 0.15:
        return 'FABRIC'
    if ss >= 0.15:
        return 'SSS'
    return 'DIELECTRIC'


def load_passport(explicit_path=None):
    """Load optional asset_materials.json next to the .blend file."""
    if explicit_path:
        p = Path(explicit_path).expanduser().resolve()
    elif bpy.data.filepath:
        p = Path(bpy.data.filepath).resolve().parent / 'asset_materials.json'
    else:
        return None, None
    if not p.is_file():
        return None, None
    data = json.loads(p.read_text('utf-8-sig'))
    if data.get('schema') != 'blend-corona-asset-materials' or data.get('version') != 1:
        raise ValueError(f'Unsupported passport schema in {p}')
    return data, p


def write_guide(folder, d):
    names = {k: v['name'].replace('|', ' / ') for k, v in d['materials'].items()}
    classes = {k: v.get('class', 'DIELECTRIC') for k, v in d['materials'].items()}
    sources = {k: v.get('source', 'AUTO') for k, v in d['materials'].items()}

    def show(x):
        if isinstance(x, list):
            return '(' + ', '.join(f'{v:.3g}' for v in x) + ')'
        if isinstance(x, bool):
            return str(x)
        if num(x):
            return f'{x:.4g}'
        op = x['op']
        if op == 'bitmap':
            extra = f", tile_mm={x['tile_mm']}" if x.get('tile_mm') else ''
            return f"`{x['file']}` (UV {x['uv']}, {x['wrap']}, {x['space']}{extra})"
        if op in ('mix', 'multiply', 'add', 'subtract', 'screen'):
            return f"{op.capitalize()}({show(x['a'])} -> {show(x['b'])}; mask: {show(x.get('factor', 1.0))})"
        if op == 'ramp':
            stops = ', '.join(f"{p:.2f}:{show(c)}" for p, c in x['stops'])
            return f"ColorRamp({show(x['factor'])}; [{stops}])"
        if op == 'noise':
            return f"Noise({x.get('coord', 'object')}, period ~ {1000 * x['period_m']:.3g} mm, detail {x.get('detail', 2):.2g})"
        if op == 'ao':
            return f"AmbientOcclusion(dist ~ {1000 * x['distance_m']:.3g} mm, color {show(x['color'])})"
        if op == 'invert':
            return f"Invert({show(x['input'])}, fac {show(x.get('factor', 1.0))})"
        if op == 'remap':
            return f"Remap({show(x['input'])}, {x['from_min']:.3g}..{x['from_max']:.3g} -> {x['to_min']:.3g}..{x['to_max']:.3g})"
        if op == 'gamma':
            return f"Gamma({show(x['input'])}, {x['gamma']:.3g})"
        if op == 'bc':
            return f"BrightContrast({show(x['input'])}, B={x['bright']:.3g}, C={x['contrast']:.3g})"
        if op == 'hsv':
            return f"HueSatVal({show(x['input'])}, H={x['hue']:.3g}, S={x['sat']:.3g}, V={x['val']:.3g})"
        if op == 'tangent':
            return f"Normal: {show(x['map'])}, strength {x['strength']:.3g}"
        if op == 'height':
            base = f"Bump: {show(x['map'])}, {1000 * x['distance_m']:.3g} mm x {x['strength']:.3g}"
            if x.get('under'):
                base += f" + {show(x['under'])}"
            return base
        return str(op)

    passport_info = f" · паспорт: `{d['passport']}`" if d.get('passport') else ' · режим: `AUTO`'
    lines = [
        '# ' + d['asset'],
        '',
        f"Источник: `{d['source']}` · Blender `{d['blender']}` · геометрия: `{d['fbx']}`{passport_info}",
        '',
        '## Материалы (рецепты Blender / Passport -> CoronaLegacyMtl v2)',
        'Значения RGB ниже — линейные. Пути текстур даны от папки пакета.',
        '',
    ]
    role_labels = dict(FIELDS)
    role_labels.update({
        'translucency': 'Translucency Factor',
        'translucency_color': 'Translucency Color',
        'thin': 'Thin Wall',
        'opacity_cutout': 'Opacity Cutout',
        'sheen_lift': 'Fabric Falloff Lift',
        'normal': 'Normal / Bump',
        'coat_normal': 'Coat Normal',
        'sss_radius': 'Subsurface Radius',
        'sss_scale': 'Subsurface Scale (m)',
    })
    for mid, mat in sorted(d['materials'].items(), key=lambda kv: kv[1]['name'].casefold()):
        mcls = mat.get('class', 'DIELECTRIC')
        msrc = mat.get('source', 'AUTO')
        mmode = mat.get('mode', 'parametric')
        lines.extend([
            f"### {mat['name']} [{mcls}]",
            f"`{mid}` · Класс: **{mcls}** · Режим: `{mmode}` · Источник: `{msrc}`",
            '',
            '| Параметр | Значение или рецепт |',
            '|---|---|',
        ])
        for role, x in mat['pbr'].items():
            if x is None:
                continue
            if role in ('coat_roughness', 'coat_ior', 'coat_normal') and not mat['pbr'].get('coat'):
                continue
            if role in ('sheen_roughness', 'sheen_color') and not mat['pbr'].get('sheen'):
                continue
            if role in ('anisotropy_rotation',) and not mat['pbr'].get('anisotropy'):
                continue
            if role not in ('color', 'roughness', 'metal', 'ior', 'alpha') and (
                x == 0 or x is False or (role == 'emission' and mat['pbr'].get('emission_strength') == 0)
            ):
                continue
            lines.append('| ' + role_labels.get(role, role) + ' | ' + show(x) + ' |')
        lines.append('')

    lines.extend([
        '## Таблица назначения материалов по деталям',
        '| Объект / деталь | Коллекция | Материалы (треугольников) |',
        '|---|---|---|',
    ])
    for o in d['objects']:
        if 'geometry' in o:
            hist = d['geometry'][o['geometry']]['triangles_by_material']
            mats_str = '; '.join(f"{names[mid]} [{classes[mid]} / {sources[mid]}]: {n}" for mid, n in hist.items())
            col = o.get('collection', '').replace('|', ' / ')
            lines.append(f"| {o['name'].replace('|', ' / ')} | {col} | {mats_str} |")

    lines.extend([
        '',
        '## Файлы текстур и карт',
        *(['- `' + f + '` — ' + spec['kind'] for f, spec in d['files'].items()] or ['Нет внешних или запечённых файлов карт.']),
        '',
        '## Замечания экспортёра',
    ])
    lines.extend(['- **' + n['kind'] + '** ' + n['message'] for n in d['notes']] or ['Нет замечаний экспортёра.'])
    (Path(folder) / 'materials.md').write_text('\n'.join(lines) + '\n', 'utf8')


def write_csv_table(folder, d):
    names = {k: v['name'] for k, v in d['materials'].items()}
    classes = {k: v.get('class', 'DIELECTRIC') for k, v in d['materials'].items()}
    sources = {k: v.get('source', 'AUTO') for k, v in d['materials'].items()}
    modes = {k: v.get('mode', 'parametric') for k, v in d['materials'].items()}
    csv_path = Path(folder) / 'materials_table.csv'
    with csv_path.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f, delimiter=';')
        w.writerow(['Object', 'Collection', 'Type', 'Material_ID', 'Material_Name', 'Material_Class', 'Mode', 'Source', 'Triangles', 'UV_Channels'])
        for o in d['objects']:
            if 'geometry' in o:
                g = d['geometry'][o['geometry']]
                uv_count = len(g['uv'])
                for mid, tri_count in g['triangles_by_material'].items():
                    w.writerow([
                        o['name'],
                        o.get('collection', ''),
                        o['type'],
                        mid,
                        names[mid],
                        classes[mid],
                        modes[mid],
                        sources[mid],
                        tri_count,
                        uv_count,
                    ])
            else:
                w.writerow([o['name'], o.get('collection', ''), o['type'], '', '', '', '', '', 0, 0])


class Atlas:
    def __init__(self, package, size, units, passport=None, passport_dir=None):
        self.dir = package
        (package / 'maps').mkdir()
        self.size = size
        self.units = units
        self.passport = passport
        self.passport_dir = passport_dir
        self.files = {}
        self.images = {}
        self.disk_files = {}
        self.bakes = {}
        self.notes = set()
        self.memo = {}
        self.materials = {}
        self.mat_extents = collections.defaultdict(list)
        self.temp_scene = None
        self.plane = None

    def note(self, level, msg):
        self.notes.add((level, msg))

    def material_extent_m(self, mat):
        vals = self.mat_extents.get(mat.as_pointer() if mat else 0)
        if not vals:
            return 0.25
        rms = math.sqrt(sum(v * v for v in vals) / len(vals))
        return max(0.01, float(rms))

    def register_file(self, path, kind):
        rel = path.relative_to(self.dir).as_posix()
        self.files[rel] = {'sha256': sha(path), 'bytes': path.stat().st_size, 'kind': kind}
        return rel

    def copy_disk_texture(self, src_path: Path, role_label: str):
        resolved = src_path.resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f'Missing passport texture ({role_label}): {resolved}')
        k = str(resolved).lower()
        if k in self.disk_files:
            return self.disk_files[k]
        ident = key(str(resolved))
        parent_tag = stem(resolved.parent.name)
        name_tag = stem(resolved.stem)
        ext = resolved.suffix.lower() or '.png'
        dst = self.dir / 'maps' / f'{ident}_{parent_tag}_{name_tag}{ext}'
        shutil.copyfile(resolved, dst)
        rel = self.register_file(dst, f'passport {role_label}')
        self.disk_files[k] = rel
        return rel

    def image(self, im, channel=None):
        k = (im.as_pointer(), channel)
        if k in self.images:
            return self.images[k]
        if im.source not in {'FILE', 'GENERATED'}:
            raise Unsupported('Image source ' + im.source + ' / ' + im.name)
        raw = Path(bpy.path.abspath(im.filepath, library=im.library))
        packed = im.packed_file
        if im.source == 'FILE' and not packed and not raw.is_file():
            raise FileNotFoundError(f'Missing Blender image: {im.name} ({raw})')
        ident = key(im.name_full + '|' + str(im.filepath) + '|' + (im.library.filepath if im.library else ''))
        prefix = ident + '_' + stem(raw.stem or im.name)
        path = self.dir / 'maps'
        if channel is not None:
            self.image(im)
            w, h = im.size[:]
            pix = np.empty(w * h * 4, np.float32)
            im.pixels.foreach_get(pix)
            a = pix.reshape(h, w, 4)[:, :, channel]
            dst = path / (prefix + '_' + 'RGBA'[channel] + '.png')
            png_gray(dst, np.rint(np.clip(a, 0, 1) * 255).astype(np.uint8))
            kind = 'channel mask'
        else:
            ext = {
                'JPEG': '.jpg', 'TARGA': '.tga', 'TARGA_RAW': '.tga', 'OPEN_EXR': '.exr',
                'TIFF': '.tif', 'PNG': '.png', 'HDR': '.hdr', 'BMP': '.bmp', 'WEBP': '.webp',
            }.get(im.file_format, raw.suffix.lower() or '.png')
            dst = path / (prefix + ext)
            if im.is_dirty or im.source == 'GENERATED':
                im.save(filepath=str(dst), save_copy=True)
            elif packed:
                dst.write_bytes(packed.data)
            else:
                shutil.copyfile(raw, dst)
            kind = 'original image'
        self.images[k] = self.register_file(dst, kind)
        return self.images[k]

    def bake(self, mat, out, uvnames, active, role):
        coords = set()
        seen = set()
        allowed = {
            'TEX_NOISE', 'TEX_WAVE', 'TEX_VORONOI', 'TEX_CHECKER', 'TEX_GRADIENT', 'TEX_BRICK',
            'TEX_WHITE_NOISE', 'TEX_IMAGE', 'MIX', 'MIX_RGB', 'MATH', 'VECT_MATH', 'VECTOR_MATH',
            'MAP_RANGE', 'VALTORGB', 'HUE_SAT', 'GAMMA', 'INVERT', 'RGBTOBW', 'RGB', 'VALUE',
            'MAPPING', 'SEPXYZ', 'COMBXYZ', 'SEPARATE_COLOR', 'COMBINE_COLOR', 'CLAMP',
            'CURVE_RGB', 'BRIGHTCONTRAST', 'REROUTE',
        }

        def walk(s):
            node = s.node
            sig = (node.as_pointer(), s.identifier)
            if sig in seen:
                return
            seen.add(sig)
            if node.type == 'UVMAP':
                coords.add(node.uv_map or active)
                return
            if node.type == 'TEX_COORD' and s.name == 'UV':
                coords.add(active)
                return
            if node.type not in allowed:
                raise Unsupported('requires object/special coordinates or graph: ' + node.bl_idname)
            if node.type.startswith('TEX_') and 'Vector' in node.inputs and not node.inputs['Vector'].is_linked:
                if node.type == 'TEX_IMAGE':
                    coords.add(active)
                else:
                    raise Unsupported('implicit Generated coordinates: ' + node.name)
            if node.type == 'TEX_IMAGE' and node.image:
                self.image(node.image)
            for inp in node.inputs:
                if inp.is_linked and inp.enabled:
                    walk(linked(inp))

        walk(out)
        if len(coords) != 1 or not coords.issubset(uvnames):
            raise Unsupported('UV bake needs one existing named UV set')
        uv = next(iter(coords))
        color = role in {'color', 'emission', 'sheen_color', 'translucency_color'}
        k = (mat.name_full, out.node.name, out.identifier, uv, self.size, color)
        if k not in self.bakes:
            if self.temp_scene is None:
                sc = self.temp_scene = bpy.data.scenes.new('_BCB_Bake')
                sc.render.engine = 'CYCLES'
                sc.cycles.samples = 1
                sc.cycles.device = 'CPU'
                sc.render.bake.use_clear = True
                me = bpy.data.meshes.new('_BCB_Plane')
                me.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2, 3)])
                me.update()
                me.uv_layers.new()
                self.plane = bpy.data.objects.new('_BCB_Plane', me)
                sc.collection.objects.link(self.plane)
            sc = self.temp_scene
            win = bpy.context.window
            old = win.scene
            win.scene = sc
            me = self.plane.data
            me.uv_layers[0].name = uv
            me.uv_layers[0].data.foreach_set('uv', [0, 0, 1, 0, 1, 1, 0, 1])
            tmp = mat.copy()
            img = bpy.data.images.new('_BCB_tile', self.size, self.size, alpha=False, float_buffer=not color)
            img.colorspace_settings.name = 'sRGB' if color else 'Non-Color'
            try:
                me.materials.clear()
                me.materials.append(tmp)
                nt = tmp.node_tree
                src = next(s for s in nt.nodes[out.node.name].outputs if s.identifier == out.identifier)
                emit = nt.nodes.new('ShaderNodeEmission')
                nt.links.new(src, emit.inputs['Color'])
                nt.links.new(emit.outputs[0], node_out(nt).inputs['Surface'])
                target = nt.nodes.new('ShaderNodeTexImage')
                target.image = img
                nt.nodes.active = target
                self.plane.select_set(True)
                sc.view_layers[0].objects.active = self.plane
                print('Bake UV:', mat.name, role, self.size, flush=True)
                bpy.ops.object.bake(type='EMIT', margin=0, use_selected_to_active=False, uv_layer=uv)
                ext = '.png' if color else '.exr'
                dst = self.dir / 'maps' / ('BAKE_' + key(enc(k)) + '_' + role + ext)
                img.filepath_raw = str(dst)
                img.file_format = 'PNG' if color else 'OPEN_EXR'
                img.save()
                self.bakes[k] = self.register_file(dst, 'UV bake / ' + role)
            finally:
                me.materials.clear()
                bpy.data.materials.remove(tmp)
                bpy.data.images.remove(img)
                win.scene = old
        self.note('BAKED', f'{mat.name} / {role}: {self.size}px, UV {uv}')
        return {
            'op': 'bitmap',
            'file': self.bakes[k],
            'uv': uvnames.index(uv) + 1,
            'space': 'srgb' if color else 'linear',
            'wrap': 'REPEAT',
            'transform': [1.0, 1.0, 0.0, 0.0, 0.0],
        }

    def close(self):
        if self.temp_scene:
            me = self.plane.data
            bpy.data.objects.remove(self.plane, do_unlink=True)
            bpy.data.meshes.remove(me)
            bpy.data.scenes.remove(self.temp_scene)


class Reader:
    def __init__(self, atlas, mat, uv, active):
        self.at = atlas
        self.mat = mat
        self.uv = uv
        self.active = active

    def coords(self, node):
        s = linked(node.inputs['Vector'])
        tr = [1.0, 1.0, 0.0, 0.0, 0.0]
        if s and s.node.type == 'MAPPING':
            m = s.node
            if m.vector_type != 'POINT' or any(m.inputs[k].is_linked for k in ('Location', 'Rotation', 'Scale')):
                raise Unsupported('nonconstant Mapping')
            shift, rot, scale = [value(m.inputs[k]) for k in ('Location', 'Rotation', 'Scale')]
            if any(abs(x) > 1e-7 for x in rot) or min(abs(x) for x in scale[:2]) < 1e-8:
                raise Unsupported('rotated or zero-scale Mapping')
            tr = [scale[0], scale[1], shift[0], shift[1], 0.0]
            s = linked(m.inputs['Vector'])
        if s is None or (s.node.type == 'TEX_COORD' and s.name == 'UV'):
            uv = self.active
        elif s.node.type == 'UVMAP':
            uv = s.node.uv_map or self.active
        else:
            raise Unsupported('non-UV bitmap coordinates')
        if uv not in self.uv:
            raise Unsupported('missing UV ' + str(uv))
        return self.uv.index(uv) + 1, tr

    def bitmap(self, n, channel=None):
        if n.image is None or n.projection != 'FLAT' or n.extension not in {'CLIP', 'REPEAT', 'MIRROR', 'EXTEND'}:
            raise Unsupported('bitmap projection/extension')
        uv, tr = self.coords(n)
        space = n.image.colorspace_settings.name
        if space not in {'sRGB', 'Non-Color', 'Linear', 'Linear Rec.709', 'Raw'}:
            raise Unsupported('image color space ' + space)
        return {
            'op': 'bitmap',
            'file': self.at.image(n.image, channel),
            'uv': uv,
            'space': 'linear' if channel is not None or space != 'sRGB' else 'srgb',
            'wrap': n.extension,
            'transform': tr,
        }

    def noise_coord_period(self, n):
        scale = float(value(n.inputs['Scale']))
        if scale <= 0:
            raise Unsupported('non-positive Noise scale')
        v = linked(n.inputs['Vector'])
        map_scale = 1.0
        if v and v.node.type == 'MAPPING':
            m = v.node
            if any(m.inputs[k].is_linked for k in ('Location', 'Rotation', 'Scale')):
                raise Unsupported('nonconstant Noise Mapping')
            sc = [abs(x) for x in value(m.inputs['Scale'])]
            map_scale = max(1e-6, (sc[0] + sc[1] + sc[2]) / 3.0)
            v = linked(m.inputs['Vector'])
        eff_scale = scale * map_scale
        if v is None or (v.node.type == 'TEX_COORD' and v.name == 'Generated'):
            ref_m = self.at.material_extent_m(self.mat)
            return 'generated', ref_m / eff_scale
        if v.node.type == 'TEX_COORD' and v.name == 'Object' and not v.node.object:
            return 'object', self.at.units / eff_scale
        if v.node.type == 'UVMAP' or (v.node.type == 'TEX_COORD' and v.name == 'UV'):
            ref_m = self.at.material_extent_m(self.mat)
            return 'uv_approx', ref_m / eff_scale
        raise Unsupported('unsupported Noise coordinates')

    def inp(self, s, role):
        if not s or not s.is_linked:
            return value(s) if s else 0.0
        out = linked(s)
        try:
            return self.expr(out, role)
        except Unsupported as e:
            try:
                return self.at.bake(self.mat, out, self.uv, self.active, role)
            except Unsupported as why:
                self.at.note('REVIEW', f'{self.mat.name} / {role}: {e}; {why}; socket default used')
                return value(s)

    def raw(self, s, role):
        return self.expr(linked(s), role) if s.is_linked else value(s)

    def expr(self, s, role):
        n = s.node
        t = n.type
        if n.mute:
            raise Unsupported('muted ' + n.bl_idname)
        if t == 'REROUTE':
            return self.raw(n.inputs[0], role)
        if t in {'VALUE', 'RGB'}:
            return value(s)
        if t == 'TEX_IMAGE':
            return self.bitmap(n, 3 if s.name == 'Alpha' else None)
        if t in {'SEPARATE_COLOR', 'SEPXYZ'}:
            src = linked(n.inputs[0])
            ix = list(n.outputs).index(s)
            if src and src.node.type == 'TEX_IMAGE' and src.name == 'Color' and ix in (0, 1, 2):
                return self.bitmap(src.node, ix)
        if t == 'MIX_RGB' and n.blend_type in {'MIX', 'MULTIPLY', 'ADD', 'SUBTRACT', 'SCREEN'} and not getattr(n, 'use_alpha', False):
            op = n.blend_type.lower()
            return eval_mix(self.raw(n.inputs[0], role), self.raw(n.inputs[1], role), self.raw(n.inputs[2], role), op)
        if t == 'MIX' and n.data_type in {'RGBA', 'FLOAT'} and n.blend_type in {'MIX', 'MULTIPLY', 'ADD', 'SUBTRACT', 'SCREEN'}:
            enabled = {i.name: i for i in n.inputs if i.enabled}
            op = n.blend_type.lower()
            return eval_mix(
                self.raw(enabled['Factor'], role),
                self.raw(enabled['A'], role),
                self.raw(enabled['B'], role),
                op,
            )
        if t == 'VALTORGB':
            fac = self.raw(n.inputs['Fac'], role)
            cr = n.color_ramp
            stops = [(float(e.position), [float(c) for c in e.color[:3]]) for e in cr.elements]
            return eval_ramp(fac, stops)
        if t == 'INVERT':
            fac = self.raw(n.inputs['Fac'], role)
            col = self.raw(n.inputs['Color'], role)
            if not isinstance(col, dict) and num(fac):
                inv = [1.0 - x for x in rgb3(col)] if isinstance(col, list) else (1.0 - float(col))
                return eval_mix(fac, col, inv, 'mix')
            return {'op': 'invert', 'factor': fac, 'input': col}
        if t == 'GAMMA':
            col = self.raw(n.inputs['Color'], role)
            g = self.raw(n.inputs['Gamma'], role)
            if num(g):
                if not isinstance(col, dict):
                    return [max(0.0, x) ** g for x in rgb3(col)] if isinstance(col, list) else (max(0.0, float(col)) ** g)
                return {'op': 'gamma', 'input': col, 'gamma': float(g)}
        if t == 'BRIGHTCONTRAST':
            col = self.raw(n.inputs['Color'], role)
            br = self.raw(n.inputs['Bright'], role)
            ct = self.raw(n.inputs['Contrast'], role)
            if num(br) and num(ct):
                return {'op': 'bc', 'input': col, 'bright': float(br), 'contrast': float(ct)}
        if t == 'HUE_SAT':
            col = self.raw(n.inputs['Color'], role)
            h = self.raw(n.inputs['Hue'], role)
            sat = self.raw(n.inputs['Saturation'], role)
            val = self.raw(n.inputs['Value'], role)
            fac = self.raw(n.inputs['Fac'], role)
            if all(num(x) for x in (h, sat, val, fac)):
                res = {'op': 'hsv', 'input': col, 'hue': float(h), 'sat': float(sat), 'val': float(val)}
                return eval_mix(fac, col, res, 'mix')
        if t == 'RGBTOBW':
            col = self.raw(n.inputs['Color'], role)
            return mono(col) if not isinstance(col, dict) else col
        if t == 'CLAMP':
            val = self.raw(n.inputs['Value'], role)
            lo = self.raw(n.inputs['Min'], role)
            hi = self.raw(n.inputs['Max'], role)
            if num(lo) and num(hi):
                if num(val):
                    return max(lo, min(hi, float(val)))
                return {'op': 'remap', 'input': val, 'from_min': float(lo), 'from_max': float(hi), 'to_min': float(lo), 'to_max': float(hi), 'clamp': True}
        if t == 'MAP_RANGE' and n.data_type == 'FLOAT' and n.interpolation_type == 'LINEAR':
            if all(not n.inputs[j].is_linked for j in range(1, 5)):
                fac = self.raw(n.inputs[0], role)
                f0, f1, t0, t1 = [float(value(n.inputs[j])) for j in range(1, 5)]
                if num(fac):
                    u = (float(fac) - f0) / max(1e-8, f1 - f0)
                    if n.clamp:
                        u = clamp01(u)
                    return t0 + u * (t1 - t0)
                if abs(f0) < 1e-6 and abs(f1 - 1.0) < 1e-6:
                    return eval_mix(fac, t0, t1, 'mix')
                return {'op': 'remap', 'input': fac, 'from_min': f0, 'from_max': f1, 'to_min': t0, 'to_max': t1, 'clamp': bool(n.clamp)}
        if t == 'MATH':
            a = self.raw(n.inputs[0], role)
            b = self.raw(n.inputs[1], role) if len(n.inputs) > 1 else 0.0
            op = n.operation
            if op == 'MULTIPLY':
                return eval_mix(1.0, a, b, 'multiply')
            if op == 'ADD':
                return eval_mix(1.0, a, b, 'add')
            if op == 'SUBTRACT':
                return eval_mix(1.0, a, b, 'subtract')
            if num(a) and num(b):
                if op == 'DIVIDE':
                    return a / b if abs(b) > 1e-9 else 0.0
                if op == 'POWER':
                    return max(0.0, a) ** b
                if op == 'MINIMUM':
                    return min(a, b)
                if op == 'MAXIMUM':
                    return max(a, b)
        if t == 'TEX_NOISE' and s.identifier in {'Fac', 'Factor'} and n.noise_dimensions in {'3D', '2D'}:
            if not any(n.inputs[k].is_linked for k in ('Scale', 'Detail', 'Roughness', 'Distortion') if k in n.inputs):
                coord_kind, period_m = self.noise_coord_period(n)
                detail = float(value(n.inputs['Detail'])) if 'Detail' in n.inputs else 2.0
                rough = float(value(n.inputs['Roughness'])) if 'Roughness' in n.inputs else 0.5
                self.at.note('APPROX', f'{self.mat.name} / процедурный Noise ({coord_kind}) -> 3ds Max Noise (период ~ {1000 * period_m:.2g} мм)')
                return {'op': 'noise', 'coord': coord_kind, 'period_m': float(period_m), 'detail': detail, 'roughness': rough}
        if t == 'AMBIENT_OCCLUSION':
            dist = float(value(n.inputs['Distance'])) * self.at.units if not n.inputs['Distance'].is_linked else 0.1
            col = self.raw(n.inputs['Color'], role) if s.name == 'Color' else [1.0, 1.0, 1.0]
            return {'op': 'ao', 'color': col, 'distance_m': dist}
        raise Unsupported(n.bl_idname + ' / ' + s.name)

    def normal(self, inp):
        if not inp or not inp.is_linked:
            return None
        n = linked(inp).node
        if n.type == 'NORMAL_MAP' and n.space == 'TANGENT' and not n.inputs['Strength'].is_linked:
            uv = n.uv_map or self.active
            return {
                'op': 'tangent',
                'map': self.inp(n.inputs['Color'], 'normal_color'),
                'strength': float(value(n.inputs['Strength'])),
                'tangent_uv': self.uv.index(uv) + 1 if uv in self.uv else 1,
            }
        if n.type == 'BUMP' and not n.inputs['Strength'].is_linked and not n.inputs['Distance'].is_linked:
            return {
                'op': 'height',
                'map': self.inp(n.inputs['Height'], 'height'),
                'strength': float(value(n.inputs['Strength'])),
                'distance_m': self.at.units * float(value(n.inputs['Distance'])),
                'invert': bool(n.invert),
                'under': self.normal(n.inputs.get('Normal')),
            }
        self.at.note('REVIEW', self.mat.name + ' / unsupported normal ' + n.bl_idname)
        return None

    def read_principled(self, bs):
        base = {}
        for field, sock_name in FIELDS.items():
            if sock_name in bs.inputs:
                base[field] = self.inp(bs.inputs[sock_name], field)
        base['normal'] = self.normal(bs.inputs.get('Normal'))
        base['coat_normal'] = self.normal(bs.inputs.get('Coat Normal'))
        if 'Thin Wall' in bs.inputs:
            base['thin'] = bool(bs.inputs['Thin Wall'].default_value)
        if base.get('sss') and 'Subsurface Scale' in bs.inputs:
            base['sss_radius'] = self.inp(bs.inputs['Subsurface Radius'], 'sss_radius')
            base['sss_scale'] = self.units_scale(bs.inputs['Subsurface Scale'])
        return base

    def read_surface(self, src, fallback):
        if src is None:
            return fallback
        node = src.node
        t = node.type
        if t == 'REROUTE':
            return self.read_surface(linked(node.inputs[0]), fallback)
        if t == 'BSDF_PRINCIPLED':
            d = dict(fallback)
            d.update(self.read_principled(node))
            return d
        if t == 'EMISSION':
            return dict(fallback, emission=self.inp(node.inputs['Color'], 'emission'), emission_strength=self.inp(node.inputs['Strength'], 'emission_strength'))
        if t == 'BSDF_GLASS':
            return dict(fallback, color=self.inp(node.inputs['Color'], 'color'), roughness=self.inp(node.inputs['Roughness'], 'roughness'), ior=self.inp(node.inputs['IOR'], 'ior'), transmission=1.0, normal=self.normal(node.inputs.get('Normal')))
        if t == 'BSDF_DIFFUSE':
            return dict(fallback, color=self.inp(node.inputs['Color'], 'color'), roughness=1.0, specular=0.0, normal=self.normal(node.inputs.get('Normal')))
        if t == 'BSDF_GLOSSY':
            return dict(fallback, color=self.inp(node.inputs['Color'], 'color'), roughness=self.inp(node.inputs['Roughness'], 'roughness'), metal=1.0, normal=self.normal(node.inputs.get('Normal')))
        if t == 'BSDF_TRANSLUCENT':
            c = self.inp(node.inputs['Color'], 'translucency_color')
            return dict(fallback, color=c, roughness=0.85, translucency=0.8, translucency_color=c, normal=self.normal(node.inputs.get('Normal')))
        if t == 'MIX_SHADER':
            fac = self.inp(node.inputs[0], 'mix_shader_factor')
            s1 = linked(node.inputs[1])
            s2 = linked(node.inputs[2])
            t1 = s1.node.type if s1 else None
            t2 = s2.node.type if s2 else None
            if t2 == 'BSDF_TRANSLUCENT' and s1 is not None:
                d = self.read_surface(s1, fallback)
                d['translucency'] = fac
                d['translucency_color'] = self.inp(s2.node.inputs['Color'], 'translucency_color')
                return d
            if t1 == 'BSDF_TRANSLUCENT' and s2 is not None:
                d = self.read_surface(s2, fallback)
                d['translucency'] = eval_mix(fac, 1.0, 0.0, 'mix')
                d['translucency_color'] = self.inp(s1.node.inputs['Color'], 'translucency_color')
                return d
            if t2 == 'BSDF_TRANSPARENT' and s1 is not None:
                d = self.read_surface(s1, fallback)
                d['alpha'] = eval_mix(fac, 1.0, 0.0, 'mix')
                return d
            if t1 == 'BSDF_TRANSPARENT' and s2 is not None:
                d = self.read_surface(s2, fallback)
                d['alpha'] = fac
                return d
            if t2 == 'EMISSION' and s1 is not None:
                d = self.read_surface(s1, fallback)
                d['emission'] = self.inp(s2.node.inputs['Color'], 'emission')
                d['emission_strength'] = eval_mix(1.0, self.inp(s2.node.inputs['Strength'], 'emission_strength'), fac, 'multiply')
                return d
            if t1 == 'EMISSION' and s2 is not None:
                d = self.read_surface(s2, fallback)
                d['emission'] = self.inp(s1.node.inputs['Color'], 'emission')
                d['emission_strength'] = eval_mix(1.0, self.inp(s1.node.inputs['Strength'], 'emission_strength'), eval_mix(fac, 1.0, 0.0, 'mix'), 'multiply')
                return d
        if t == 'ADD_SHADER':
            s1 = linked(node.inputs[0])
            s2 = linked(node.inputs[1])
            if s2 and s2.node.type == 'EMISSION' and s1 is not None:
                d = self.read_surface(s1, fallback)
                d['emission'] = self.inp(s2.node.inputs['Color'], 'emission')
                d['emission_strength'] = self.inp(s2.node.inputs['Strength'], 'emission_strength')
                return d
            if s1 and s1.node.type == 'EMISSION' and s2 is not None:
                d = self.read_surface(s2, fallback)
                d['emission'] = self.inp(s1.node.inputs['Color'], 'emission')
                d['emission_strength'] = self.inp(s1.node.inputs['Strength'], 'emission_strength')
                return d
        self.at.note('REVIEW', self.mat.name + ' / ' + node.bl_idname + '; viewport fallback')
        return fallback

    def recipe(self):
        m = self.mat
        base = {
            'color': list(m.diffuse_color[:3]) if m else [0.6, 0.6, 0.6],
            'roughness': float(m.roughness) if m else 0.5,
            'metal': float(m.metallic) if m else 0.0,
        }
        if m is None or m.node_tree is None:
            return base
        out = node_out(m.node_tree)
        src = linked(out.inputs['Surface']) if out else None
        return self.read_surface(src, base)

    def units_scale(self, sock):
        if sock.is_linked:
            self.at.note('REVIEW', self.mat.name + ' / linked Subsurface Scale; default distance used')
        return float(value(sock)) * self.at.units


def build_passport_recipe(at, mat, uv, active, mdef):
    """Build authoritative PBR descriptor from an asset_materials.json entry."""
    mcls = str(mdef.get('class', 'DIELECTRIC')).upper()
    if mcls not in VALID_CLASSES:
        raise ValueError(f'Invalid material class "{mcls}" for {mat.name if mat else "Unassigned"}')
    mode = str(mdef.get('mode', 'parametric')).lower()

    # Start from Blender defaults if available, then apply authoritative passport values
    base = {
        'color': [0.6, 0.6, 0.6],
        'roughness': 0.5,
        'metal': 0.0,
        'ior': 1.5,
        'specular': 0.5,
        'transmission': 0.0,
        'alpha': 1.0,
        'coat': 0.0,
        'coat_roughness': 0.03,
        'coat_ior': 1.52,
        'sheen': 0.0,
        'sheen_lift': 0.0,
        'translucency': 0.0,
        'emission': [0.0, 0.0, 0.0],
        'emission_strength': 0.0,
        'thin': False,
        'opacity_cutout': False,
    }
    # Copy scalar overrides from passport
    scalar_map = [
        ('color', 'color'),
        ('roughness', 'roughness'),
        ('metallic', 'metal'),
        ('metal', 'metal'),
        ('ior', 'ior'),
        ('specular', 'specular'),
        ('transmission', 'transmission'),
        ('alpha', 'alpha'),
        ('clearcoat', 'coat'),
        ('coat', 'coat'),
        ('coat_roughness', 'coat_roughness'),
        ('coat_ior', 'coat_ior'),
        ('sheen', 'sheen'),
        ('sheen_lift', 'sheen_lift'),
        ('translucency', 'translucency'),
        ('translucency_color', 'translucency_color'),
        ('emission_color', 'emission'),
        ('emission', 'emission'),
        ('emission_strength', 'emission_strength'),
        ('anisotropy', 'anisotropy'),
        ('anisotropy_rotation', 'anisotropy_rotation'),
    ]
    for src_k, dst_k in scalar_map:
        if src_k in mdef and mdef[src_k] is not None:
            v = mdef[src_k]
            base[dst_k] = [float(x) for x in v[:3]] if isinstance(v, list) else float(v)

    if 'thin' in mdef:
        base['thin'] = bool(mdef['thin'])
    elif mcls == 'FOLIAGE':
        base['thin'] = True

    if 'opacity_cutout' in mdef:
        base['opacity_cutout'] = bool(mdef['opacity_cutout'])
    elif mcls == 'FOLIAGE':
        base['opacity_cutout'] = True

    # Smart defaults per class when not explicitly set
    if mcls == 'CARPAINT_COAT' and base['coat'] <= 0.0:
        base['coat'] = 1.0
    if mcls == 'FABRIC' and base['sheen_lift'] <= 0.0:
        base['sheen_lift'] = max(0.28, base['sheen'] * 0.65)
    if mcls == 'FOLIAGE' and base['translucency'] <= 0.0:
        base['translucency'] = 0.35

    if mode == 'textured':
        if not uv:
            at.note('REVIEW', f'{mat.name if mat else "Unassigned"} (textured passport): mesh has NO UV map!')
        uv_mode = str(mdef.get('uv_mode', 'uv')).lower()
        wrap = 'CLIP' if uv_mode == 'unique' else 'REPEAT'
        tile_uv = mdef.get('tile_uv', [1.0, 1.0])
        sx, sy = float(tile_uv[0]), float(tile_uv[1])
        tile_mm = mdef.get('tile_mm')

        def make_bmp(rel_path, space, role_label):
            full = (at.passport_dir / rel_path).resolve()
            copied = at.copy_disk_texture(full, role_label)
            b = {
                'op': 'bitmap',
                'file': copied,
                'uv': 1,
                'space': space,
                'wrap': wrap,
                'transform': [sx, sy, 0.0, 0.0, 0.0],
            }
            if uv_mode == 'realworld_mm' and tile_mm and len(tile_mm) >= 2:
                b['tile_mm'] = [float(tile_mm[0]), float(tile_mm[1])]
            return b

        maps = mdef.get('maps') or {}
        if maps.get('basecolor'):
            base['color'] = make_bmp(maps['basecolor'], 'srgb', 'basecolor')
        if maps.get('roughness'):
            base['roughness'] = make_bmp(maps['roughness'], 'linear', 'roughness')
        if maps.get('metallic'):
            base['metal'] = make_bmp(maps['metallic'], 'linear', 'metallic')
        if maps.get('opacity'):
            base['alpha'] = make_bmp(maps['opacity'], 'linear', 'opacity')
        if maps.get('translucency'):
            base['translucency_color'] = make_bmp(maps['translucency'], 'srgb', 'translucency')
            if base['translucency'] <= 0.0:
                base['translucency'] = 0.35
        if maps.get('emission'):
            base['emission'] = make_bmp(maps['emission'], 'srgb', 'emission')
        if maps.get('normal'):
            n_str = float(mdef.get('normal_strength', 1.0))
            base['normal'] = {
                'op': 'tangent',
                'map': make_bmp(maps['normal'], 'linear', 'normal'),
                'strength': n_str,
                'tangent_uv': 1,
            }
        elif maps.get('bump'):
            b_dist = float(mdef.get('bump_distance_mm', 1.0)) / 1000.0
            b_str = float(mdef.get('bump_strength', 0.5))
            base['normal'] = {
                'op': 'height',
                'map': make_bmp(maps['bump'], 'linear', 'bump'),
                'strength': b_str,
                'distance_m': b_dist,
                'invert': False,
                'under': None,
            }
    return base, mcls, mode


def describe_material(at, mat, uv, active):
    sig = (mat.as_pointer() if mat else 0, tuple(uv), active)
    if sig in at.memo:
        return at.memo[sig]
    name = mat.name_full if mat else 'Unassigned'
    passport_mats = (at.passport or {}).get('materials', {})
    # Match by exact mat.name (preferred) or mat.name_full
    mdef = None
    if mat is not None:
        mdef = passport_mats.get(mat.name) or passport_mats.get(mat.name_full)

    if mdef is not None:
        desc, mcls, mode = build_passport_recipe(at, mat, uv, active, mdef)
        source = 'PASSPORT'
    else:
        desc = Reader(at, mat, uv, active).recipe()
        mcls = classify_material(desc)
        has_maps = any(True for _ in bitmap_leaves(desc))
        mode = 'textured' if has_maps else 'parametric'
        source = 'AUTO'
        if at.passport is not None and mat is not None:
            at.note('REVIEW', f'Материал "{mat.name}" не указан в asset_materials.json — использован авто-разбор ({mcls})')

    mid = 'BCM_' + key(name + '|' + mcls + '|' + source + '|' + (mat.library.filepath if mat and mat.library else '') + '|' + enc(desc))
    at.materials[mid] = {
        'name': name,
        'class': mcls,
        'mode': mode,
        'source': source,
        'pbr': desc,
    }
    at.memo[sig] = mid
    return mid


def _render_hidden_objects(sc):
    excluded = set()
    visible = set()

    def walk(lc, parent_excluded=False, parent_hidden=False):
        col = lc.collection
        is_excl = parent_excluded or lc.exclude
        is_hid = parent_hidden or col.hide_render
        for o in col.objects:
            if is_excl or is_hid:
                excluded.add(o)
            else:
                visible.add(o)
        for ch in lc.children:
            walk(ch, is_excl, is_hid)

    walk(bpy.context.view_layer.layer_collection)
    return excluded - visible


def collect(scope, collection, notes_out=None):
    sc = bpy.context.scene
    title = Path(bpy.data.filepath).stem or sc.name
    if scope == 'COLLECTION':
        col = (sc.collection if collection == sc.collection.name else bpy.data.collections.get(collection)) if collection else bpy.context.collection
        if not col:
            raise ValueError('Collection not found: ' + collection)
        return set(col.all_objects), col.name
    if scope == 'SCENE':
        return set(sc.objects), title
    if scope == 'AUTO':
        hidden_by_col = _render_hidden_objects(sc)
        studio_cols = [c for c in sc.collection.children if STUDIO_COLLECTION_RE.match(c.name.strip())]
        other_cols = [c for c in sc.collection.children if c not in studio_cols]
        non_studio_meshes = [o for o in sc.collection.objects if o.type in SURFACES and not o.hide_render and o not in hidden_by_col]
        for c in other_cols:
            non_studio_meshes.extend(o for o in c.all_objects if o.type in SURFACES and not o.hide_render and o not in hidden_by_col)
        chosen = set(sc.objects) - hidden_by_col
        if studio_cols and non_studio_meshes:
            studio_objs = set()
            for c in studio_cols:
                studio_objs.update(c.all_objects)
            keep_objs = set(sc.collection.objects)
            for c in other_cols:
                keep_objs.update(c.all_objects)
            drop = studio_objs - keep_objs
            chosen -= drop
            if notes_out is not None and drop:
                names = ', '.join(c.name for c in studio_cols)
                notes_out.append(('INFO', f'AUTO-режим: пропущены студийные/референсные коллекции ({names}); для полной сцены используйте --scope SCENE'))
        return chosen, title
    sel = set(bpy.context.selected_objects)
    sel.update(c for o in list(sel) for c in o.children_recursive)
    return sel, Path(bpy.data.filepath).stem or 'Selection'


def run_export(folder, scope='AUTO', collection='', bake_size=2048, lights=True, overwrite=False, passport_path=None, keep_subd=True):
    folder = Path(folder).resolve()
    folder.parent.mkdir(parents=True, exist_ok=True)
    if folder.exists():
        if not folder.is_dir():
            raise FileExistsError('Output path is a file: ' + str(folder))
        if any(folder.iterdir()) and not overwrite:
            raise FileExistsError('Choose a new or empty package folder (or pass --overwrite): ' + str(folder))

    passport, passport_file = load_passport(passport_path)
    original = bpy.context.scene
    win = bpy.context.window
    collect_notes = []
    chosen, title = collect(scope, collection, collect_notes)
    if not chosen:
        raise ValueError('No objects found in scope ' + scope)

    def ident_fn(o):
        return (o.library.filepath + '|' if o.library else '') + o.name_full

    # Preserve clean quad SubD base cage by temporarily suspending trailing Catmull-Clark SUBSURF
    # and passing its iteration counts to 3ds Max (which recreates a native TurboSmooth modifier).
    disabled_subsurfs = []
    obj_subsurf_info = {}
    if keep_subd:
        for o in chosen:
            if o.type == 'MESH' and o.modifiers:
                active_mods = [m for m in o.modifiers if m.show_render]
                if active_mods and active_mods[-1].type == 'SUBSURF' and active_mods[-1].subdivision_type == 'CATMULL_CLARK':
                    sm = active_mods[-1]
                    if sm.levels > 0 or sm.render_levels > 0:
                        disabled_subsurfs.append((sm, sm.show_viewport, sm.show_render))
                        obj_subsurf_info[ident_fn(o)] = {
                            'levels': int(sm.levels),
                            'render_levels': int(sm.render_levels),
                        }
                        sm.show_viewport = False
                        sm.show_render = False
        if disabled_subsurfs:
            bpy.context.view_layer.update()

    dg = bpy.context.evaluated_depsgraph_get()

    units = original.unit_settings.scale_length if original.unit_settings.system != 'NONE' else 1.0
    stage = bpy.data.scenes.new('_BCB_Export')
    stage.unit_settings.system = 'METRIC'
    stage.unit_settings.scale_length = units

    tmp = Path(tempfile.mkdtemp(prefix='.bridge-', dir=folder.parent))
    at = Atlas(tmp, bake_size, units, passport=passport, passport_dir=passport_file.parent if passport_file else None)
    if passport_file:
        at.note('INFO', f'Использован паспорт материалов: {passport_file.name}')
    for lvl, msg in collect_notes:
        at.note(lvl, msg)

    own_mesh = []
    proxies = {}
    newobs = []
    states = []
    geometries = {}
    meshcache = {}
    entries = []
    handles = {}
    records = []

    try:
        def add(ev, matworld, label, parent, ident_str):
            orig = ev.original
            typ = orig.type
            if typ == 'EMPTY' and orig.empty_display_type == 'IMAGE':
                return
            if typ not in SURFACES | {'EMPTY', 'LIGHT'}:
                at.note('SKIP', orig.name + ' / ' + typ)
                return
            if typ == 'LIGHT' and (not lights or ev.data.type not in {'POINT', 'AREA'}):
                at.note('SKIP', orig.name + ' / ' + ev.data.type + ' light')
                return
            oid = 'BCO_' + key(ident_str)
            rec = {
                'id': oid,
                'name': label,
                'parent_src': parent,
                'type': 'MESH' if typ in SURFACES else typ,
                'collection': orig.users_collection[0].name if orig.users_collection else '',
            }
            if ident_str in obj_subsurf_info:
                rec['subsurf'] = obj_subsurf_info[ident_str]
            mesh = None
            if typ in SURFACES:
                slots = tuple(s.material for s in ev.material_slots)
                cache = (
                    ev.data.as_pointer(),
                    tuple(m.as_pointer() if m else 0 for m in slots),
                    ev.as_pointer() if ev.modifiers else 0,
                )
                if cache not in meshcache:
                    mesh = bpy.data.meshes.new_from_object(ev, preserve_all_data_layers=True, depsgraph=dg)
                    own_mesh.append(mesh)
                    if not slots:
                        slots = tuple(mesh.materials) or (None,)
                    uv = [u.name for u in mesh.uv_layers]
                    active = next((u.name for u in mesh.uv_layers if u.active_render), uv[0] if uv else '')
                    geom = 'BCG_' + key(ident_str)
                    states.append((mesh, slots, uv, active, geom))
                    meshcache[cache] = (mesh, geom)
                mesh, rec['geometry'] = meshcache[cache]
                if not len(mesh.polygons):
                    at.note('SKIP', label + ' / empty evaluated surface')
                    return
                if len(mesh.vertices):
                    co = np.empty(len(mesh.vertices) * 3, np.float32)
                    mesh.vertices.foreach_get('co', co)
                    co = co.reshape(-1, 3)
                    m_arr = np.array(matworld)
                    pts = (co @ m_arr[:3, :3].T + m_arr[:3, 3]) * units
                    span = pts.max(0) - pts.min(0)
                    ext = float(max(span))
                    if ext > 1e-4:
                        for sm in set(slots):
                            at.mat_extents[sm.as_pointer() if sm else 0].append(ext)
            elif typ == 'LIGHT':
                d = ev.data
                rec['light'] = {
                    'kind': d.type,
                    'shape': getattr(d, 'shape', 'SPHERE'),
                    'power': float(d.energy),
                    'color': [float(c) for c in d.color[:3]],
                    'radius_m': units * float(getattr(d, 'shadow_soft_size', 0.0)),
                    'width_m': units * float(getattr(d, 'size', 0.0)),
                    'height_m': units * float(getattr(d, 'size_y', 0.0)),
                }
            ob = bpy.data.objects.new(oid, mesh)
            stage.collection.objects.link(ob)
            newobs.append(ob)
            entries.append((ob, matworld, rec))
            handles[ident_str] = oid

        def ident(o):
            return (o.library.filepath + '|' if o.library else '') + o.name_full

        for o in sorted(chosen, key=ident):
            if o.hide_render and o.type != 'EMPTY':
                continue
            ev = o.evaluated_get(dg)
            add(ev, ev.matrix_world.copy(), o.name, ident(o.parent) if o.parent in chosen else None, ident(o))

        for ins in dg.object_instances:
            if not ins.is_instance or not ins.parent or ins.parent.original not in chosen or not ins.show_self:
                continue
            ev = ins.object
            par = ins.parent.original
            if ev.type not in SURFACES | {'LIGHT'}:
                continue
            iid = ident(par) + '|' + ident(ev.original) + '|' + str(tuple(ins.persistent_id))
            add(ev, ins.matrix_world.copy(), ev.original.name, ident(par), iid)

        if not any(r['type'] == 'MESH' for _, _, r in entries):
            raise ValueError('Scope contains no evaluated mesh faces')

        for mesh, slots, uv, active, geom in states:
            if not len(mesh.polygons):
                continue
            ids = [describe_material(at, m, uv, active) for m in slots]
            face_slots = np.empty(len(mesh.polygons), np.int32)
            mesh.polygons.foreach_get('material_index', face_slots)
            mesh.calc_loop_triangles()
            hist = collections.Counter(ids[min(face_slots[t.polygon_index], len(ids) - 1)] for t in mesh.loop_triangles)
            mesh.materials.clear()
            for mid in ids:
                if mid not in proxies:
                    proxies[mid] = bpy.data.materials.new(mid)
                mesh.materials.append(proxies[mid])
            mesh.polygons.foreach_set('material_index', np.clip(face_slots, 0, len(ids) - 1))
            mesh.update()

            coords = np.empty(len(mesh.vertices) * 3, np.float32)
            mesh.vertices.foreach_get('co', coords)
            coords = coords.reshape(-1, 3)

            bounds = []
            for u in mesh.uv_layers:
                a = np.empty(len(mesh.loops) * 2, np.float32)
                u.data.foreach_get('uv', a)
                a = a.reshape(-1, 2)
                bounds.append([a.min(0).tolist(), a.max(0).tolist()])

            for mid in set(ids):
                for leaf in bitmap_leaves(at.materials[mid]['pbr']):
                    if leaf['file'] in at.bakes.values():
                        lo, hi = bounds[leaf['uv'] - 1]
                        if min(lo) < -1e-5 or max(hi) > 1.00001:
                            at.note('REVIEW', at.materials[mid]['name'] + ' / UV bake: some mesh UVs are outside 0-1; baked tile repeats')

            geometries[geom] = {
                'slots': ids,
                'triangles_by_material': dict(hist),
                'triangles': sum(hist.values()),
                'uv': uv,
                'uv_bounds': bounds,
                '_coords': coords,
            }

        byid = {r['id']: (o, mw) for o, mw, r in entries}
        win.scene = stage
        for ob, mw, r in entries:
            parent = handles.get(r.pop('parent_src'))
            r['parent'] = parent
            if parent:
                ob.parent = byid[parent][0]
                ob.matrix_basis = byid[parent][1].inverted_safe() @ mw
            else:
                ob.matrix_world = mw
            if r['type'] == 'MESH':
                xyz = geometries[r['geometry']]['_coords']
                mat_np = np.array(mw)
                pts = (xyz @ mat_np[:3, :3].T + mat_np[:3, 3]) * units
                r['bounds_m'] = [pts.min(0).tolist(), pts.max(0).tolist()]
            r['world_matrix_m'] = [
                [float(mw[i][j]) * (units if j == 3 and i < 3 else 1.0) for j in range(4)]
                for i in range(4)
            ]
            records.append(r)

        for g in geometries.values():
            g.pop('_coords')

        bpy.context.view_layer.update()
        fbx = tmp / 'geometry.fbx'
        bpy.ops.export_scene.fbx(
            filepath=str(fbx),
            object_types={'MESH', 'EMPTY'},
            apply_scale_options='FBX_SCALE_UNITS',
            global_scale=1.0,
            apply_unit_scale=True,
            axis_forward='-Y',
            axis_up='Z',
            use_mesh_modifiers=False,
            bake_anim=False,
            add_leaf_bones=False,
            use_triangles=(not keep_subd),
            mesh_smooth_type='FACE' if keep_subd else 'OFF',
            path_mode='STRIP',
        )

        data = {
            'format': FORMAT,
            'version': VERSION,
            'asset': title,
            'source': Path(bpy.data.filepath).name,
            'passport': passport_file.name if passport_file else None,
            'blender': bpy.app.version_string,
            'fbx': fbx.name,
            'fbx_sha256': sha(fbx),
            'objects': records,
            'geometry': geometries,
            'materials': at.materials,
            'files': at.files,
            'notes': [{'kind': k, 'message': m} for k, m in sorted(at.notes)],
        }
        (tmp / 'materials.json').write_text(json.dumps(data, ensure_ascii=False, indent=2), 'utf8')
        write_guide(tmp, data)
        write_csv_table(tmp, data)

        if folder.exists():
            if overwrite:
                try:
                    shutil.rmtree(folder)
                    tmp.rename(folder)
                except PermissionError:
                    # Windows Explorer often holds a handle on an open output directory:
                    # replace files in-place cleanly instead of failing with WinError 32.
                    old_maps = folder / 'maps'
                    if old_maps.exists():
                        shutil.rmtree(old_maps, ignore_errors=True)
                    for item in tmp.iterdir():
                        dst_item = folder / item.name
                        if item.is_dir():
                            shutil.copytree(item, dst_item, dirs_exist_ok=True)
                        else:
                            shutil.copy2(item, dst_item)
                    shutil.rmtree(tmp, ignore_errors=True)
            else:
                folder.rmdir()
                tmp.rename(folder)
        else:
            tmp.rename(folder)
        print(
            'EXPORTED:', folder,
            'passport:', passport_file.name if passport_file else 'AUTO',
            'nodes:', len(records),
            'materials:', len(at.materials),
            'maps:', len(at.files),
            flush=True,
        )
        return data
    finally:
        for sm, old_vp, old_ren in disabled_subsurfs:
            sm.show_viewport = old_vp
            sm.show_render = old_ren
        win.scene = original
        at.close()
        for o in newobs:
            bpy.data.objects.remove(o, do_unlink=True)
        for m in own_mesh:
            bpy.data.meshes.remove(m)
        for m in proxies.values():
            bpy.data.materials.remove(m)
        bpy.data.scenes.remove(stage)
        if tmp.exists():
            shutil.rmtree(tmp)


class BCB_OT_export(bpy.types.Operator):
    bl_idname = 'export_scene.corona_bridge_v2'
    bl_label = 'Экспортировать пакет Corona v2'
    directory: StringProperty(name='Родительский каталог', subtype='DIR_PATH', options={'SKIP_SAVE'})
    package_name: StringProperty(name='Имя папки пакета', default='Asset_Corona')
    scope: EnumProperty(
        name='Объекты',
        items=[
            ('AUTO', 'Авто (модель без студии)', ''),
            ('SELECTED', 'Выделенные и потомки', ''),
            ('COLLECTION', 'Коллекция', ''),
            ('SCENE', 'Вся сцена', ''),
        ],
        default='AUTO',
    )
    collection_name: StringProperty(name='Коллекция', default='')
    size: IntProperty(name='UV bake, px', default=2048, min=128, max=8192)
    lights: BoolProperty(name='Переносить свет Point / Area', default=True)
    overwrite: BoolProperty(name='Перезаписать существующую папку', default=True)

    def invoke(self, ctx, event):
        src = Path(bpy.data.filepath) if bpy.data.filepath else Path.home() / 'Asset.blend'
        self.collection_name = ctx.collection.name
        self.directory = str(src.parent) + os.sep
        self.package_name = src.stem + '_Corona'
        ctx.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, ctx):
        try:
            name = self.package_name.strip()
            if not name or name in ('.', '..') or name != Path(name).name:
                raise ValueError('Введите имя новой папки пакета')
            folder = Path(bpy.path.abspath(self.directory)) / name
            data = run_export(folder, self.scope, self.collection_name, self.size, self.lights, self.overwrite)
            self.report({'INFO'}, f"{len(data['materials'])} материалов: {folder}")
            return {'FINISHED'}
        except Exception as exc:
            import traceback
            traceback.print_exc()
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}


if __name__ == '__main__':
    if bpy.app.background:
        parser = argparse.ArgumentParser()
        parser.add_argument('--out', required=True)
        parser.add_argument('--collection')
        parser.add_argument('--scope', choices=['AUTO', 'SELECTED', 'COLLECTION', 'SCENE'], default='AUTO')
        parser.add_argument('--passport', default=None)
        parser.add_argument('--bake-size', type=int, default=2048)
        parser.add_argument('--no-lights', action='store_true')
        parser.add_argument('--bake-subd', action='store_true', help='Bake Subsurf and triangulate instead of preserving quad cage + TurboSmooth')
        parser.add_argument('--overwrite', action='store_true')
        argv = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
        args = parser.parse_args(argv)
        run_export(
            args.out,
            'COLLECTION' if args.collection else args.scope,
            args.collection or '',
            args.bake_size,
            not args.no_lights,
            args.overwrite,
            args.passport,
            keep_subd=(not args.bake_subd),
        )
    else:
        if bpy.types.Operator.bl_rna_get_subclass_py('EXPORT_SCENE_OT_corona_bridge_v2') is None:
            bpy.utils.register_class(BCB_OT_export)
        bpy.ops.export_scene.corona_bridge_v2('INVOKE_DEFAULT')
