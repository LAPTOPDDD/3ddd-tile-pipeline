"""Blender -> 3ds Max Corona Legacy Bridge v2 (Import + 12 Material Classes + CoronaLayeredMtl Clearcoat + HDRI Studio + Control Render).

Supports package format v1 and v2 (both Passport `asset_materials.json` and Auto modes).

Class-specific CoronaLegacyMtl / CoronaLayeredMtl recipes:
  - METAL / SEMI_METAL     : physical conductor Fresnel + Reflect tint + Glossiness
  - GLASS                  : zero diffuse + Refract + IOR + Glossiness + Thin
  - CARPAINT_COAT          : 2-layer CoronaLayeredMtl (base CoronaLegacyMtl + Fresnel Falloff transparent Clearcoat)
  - FABRIC                 : CoronaLegacyMtl + Perpendicular/Parallel Falloff cloth sheen + weave normal
  - WOOD                   : CoronaLegacyMtl wood grain + optional CoronaLayeredMtl varnish clearcoat
  - FOLIAGE                : CoronaLegacyMtl + opacityCutout + thin + backlit levelTranslucency + vein normal
  - LEATHER                : CoronaLegacyMtl pebble/grain normal + IOR 1.52 + satin glossiness
  - RUBBER_MATTE           : CoronaLegacyMtl low specular + matte glossiness + tread normal
  - CERAMIC_STONE          : CoronaLegacyMtl + optional glaze clearcoat
  - EMISSIVE               : CoronaLegacyMtl self-illumination
  - DIELECTRIC             : standard CoronaLegacyMtl dielectric

Extra env var in v2:
  BCB_CLASS_OVERRIDES  - optional JSON object {"MaterialName": "CARPAINT_COAT", ...}
"""
import collections
import hashlib
import json
import math
import os
import re
import time
from pathlib import Path

import pymxs
from pymxs import runtime as rt

PREFERRED_HDRIS = [
    r'D:\HDRI\monochrome_studio_02_4k.exr',
    r'D:\HDRI\studio_kontrast_04_4k.exr',
    r'D:\HDRI\brown_photostudio_02_4k.exr',
    r'D:\HDRI\monochrome_studio_04_4k.exr',
    r'D:\HDRI\white_studio_03_4k.exr',
]


def check(condition, message):
    if not condition:
        raise RuntimeError(str(message))


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def package(path):
    path = Path(path).expanduser().resolve()
    if path.is_dir():
        path /= 'materials.json'
    data = json.loads(path.read_text('utf-8-sig'))
    check(
        data.get('format') == 'blender-corona-package' and data.get('version') in (1, 2),
        'Неизвестный формат пакета: ' + str(path),
    )
    root = path.parent
    files = {}
    for rel, info in [(data['fbx'], {'sha256': data['fbx_sha256']}), *data['files'].items()]:
        p = (root / rel).resolve()
        check(not Path(rel).is_absolute() and root in p.parents, 'Expected a package-relative path: ' + rel)
        check(p.is_file() and digest(p) == info['sha256'], 'Файл отсутствует или изменён: ' + str(p))
        files[rel] = p
    return data, files, root


def hid(obj):
    return int(rt.getHandleByAnim(obj))


def clamp01(v):
    return max(0.0, min(1.0, float(v)))


def rgb(v):
    return [float(x) for x in v[:3]] if isinstance(v, (list, tuple)) else [float(v)] * 3


def color(v):
    c = rgb(v)
    return rt.Color(max(0.0, 255.0 * c[0]), max(0.0, 255.0 * c[1]), max(0.0, 255.0 * c[2]))


def scalar(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    return sum(x * w for x, w in zip(rgb(v), (0.2126, 0.7152, 0.0722)))


def encode(x):
    return json.dumps(x, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def expr_mix(a, b, factor):
    if not isinstance(factor, dict):
        f = clamp01(scalar(factor))
        if f <= 1e-6:
            return a
        if f >= 1.0 - 1e-6:
            return b
        if not isinstance(a, dict) and not isinstance(b, dict):
            if isinstance(a, (int, float)) and isinstance(b, (int, float)):
                return float(a) * (1.0 - f) + float(b) * f
            aa, bb = rgb(a), rgb(b)
            return [x * (1.0 - f) + y * f for x, y in zip(aa, bb)]
    return {'op': 'mix', 'a': a, 'b': b, 'factor': factor}


def expr_mul(a, b):
    if not isinstance(a, dict) and not isinstance(b, dict):
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return float(a) * float(b)
        aa, bb = rgb(a), rgb(b)
        return [x * y for x, y in zip(aa, bb)]
    return {'op': 'multiply', 'a': a, 'b': b, 'factor': 1.0}


def expr_invert01(x):
    if not isinstance(x, dict):
        if isinstance(x, (int, float)):
            return clamp01(1.0 - float(x))
        return [clamp01(1.0 - c) for c in rgb(x)]
    return {'op': 'mix', 'a': 1.0, 'b': 0.0, 'factor': x}


def fmt_rgb(v):
    if isinstance(v, dict):
        return f"Map({v.get('op', '?')})"
    c = rgb(v)
    return f"({c[0]:.3f}, {c[1]:.3f}, {c[2]:.3f})"


class LegacyShadersV2:
    """Converts Blender / Passport material recipes into class-aware CoronaLegacyMtl & CoronaLayeredMtl."""

    def __init__(self, files, units, class_overrides=None):
        self.files = files
        self.units = units
        self.class_overrides = class_overrides or {}
        self.maps = {}
        self.notes = set()
        self.label = ''
        self.summaries = {}

    def note(self, text):
        self.notes.add(self.label + ' / ' + text)

    def _remap_output(self, src_tex, from_min, from_max, to_min, to_max, clamp, label):
        span = from_max - from_min
        if abs(span) < 1e-8:
            return self.texture(to_min, label)
        slope = (to_max - to_min) / span
        offset = to_min - from_min * slope
        o = rt.Output()
        o.name = label[:120]
        o.map1 = src_tex
        o.output.RGB_Level = float(slope)
        o.output.RGB_Offset = float(offset)
        o.output.clamp = bool(clamp)
        return o

    def texture(self, x, label):
        key = encode(x)
        if key in self.maps:
            return self.maps[key]

        if not isinstance(x, dict):
            t = rt.CoronaColor()
            t.method = 1
            t.colorHdr = rt.Point3(*rgb(x))
        elif x['op'] == 'bitmap':
            t = rt.CoronaBitmap()
            t.filename = str(self.files[x['file']])
            t.uvwChannel = int(x['uv'])
            t.useLegacyGamma = True
            t.gamma = 2.2 if x['space'] == 'srgb' else 1.0
            t.filteringBlur = 0.55
            t.tilingU = t.tilingV = {'CLIP': 0, 'REPEAT': 1, 'MIRROR': 2, 'EXTEND': 3}[x['wrap']]
            if x.get('tile_mm') and len(x['tile_mm']) >= 2:
                t.realWorldScale = True
                t.uvwScale = rt.Point3(float(x['tile_mm'][0]), float(x['tile_mm'][1]), 1.0)
                t.uvwOffset = rt.Point3(0.0, 0.0, 0.0)
            else:
                t.realWorldScale = False
                sx, sy, dx, dy, angle = x['transform']
                check(abs(angle) < 1e-7, 'Expected baked rotated mapping')
                if x['wrap'] == 'MIRROR':
                    sx, sy, dx, dy = sx / 2.0, sy / 2.0, dx / 2.0, dy / 2.0
                check(abs(sx) > 1e-9 and abs(sy) > 1e-9, 'Expected baked zero-scale mapping')
                t.uvwScale = rt.Point3(sx, sy, 1.0)
                t.uvwOffset = rt.Point3((0.5 - 0.5 * sx - dx) / sx, (0.5 - 0.5 * sy - dy) / sy, 0.0)
            label = Path(x['file']).stem + ' | UV ' + str(x['uv'])
        elif x['op'] in ('mix', 'multiply', 'add', 'subtract', 'screen'):
            t = rt.CoronaMix()
            t.mixInSRgb = False
            op_map = {'add': 0, 'subtract': 1, 'multiply': 2, 'mix': 6, 'screen': 6}
            t.mixOperation = op_map[x['op']]
            for prop, side in [('Bottom', 'a'), ('Top', 'b')]:
                val = x[side]
                if isinstance(val, dict) or max(rgb(val)) > 1.0 or min(rgb(val)) < 0.0:
                    setattr(t, 'texmap' + prop, self.texture(val, label + ' / ' + side))
                    setattr(t, 'texmap' + prop + 'On', True)
                else:
                    setattr(t, 'color' + prop, color(val))
            factor = x.get('factor', 1.0)
            if isinstance(factor, dict):
                t.texmapMix = self.texture(factor, label + ' / mask')
                t.texmapMixOn = True
                t.mixAmount = 1.0
            else:
                t.mixAmount = clamp01(scalar(factor))
        elif x['op'] == 'noise':
            t = rt.Noise()
            t.coords.coordType = 1
            t.size = max(0.05, float(x['period_m']) * self.units * 2.5)
            detail = float(x.get('detail', 2.0))
            rough = float(x.get('roughness', 0.5))
            t.type = 1 if (detail >= 6.0 and rough >= 0.65) else 0
            t.levels = max(1.0, min(6.0, detail))
            label += ' / noise'
        elif x['op'] == 'ramp':
            stops = sorted(x['stops'], key=lambda item: item[0])
            fac = x['factor']
            if len(stops) == 2 and isinstance(fac, dict) and fac.get('op') == 'noise':
                (p0, c0), (p1, c1) = stops
                b_lo, b_hi = 0.28, 0.72

                def sample_2stop(u):
                    if u <= p0:
                        return rgb(c0)
                    if u >= p1:
                        return rgb(c1)
                    k = (u - p0) / max(1e-8, p1 - p0)
                    a0, a1 = rgb(c0), rgb(c1)
                    return [a0[i] * (1.0 - k) + a1[i] * k for i in range(3)]

                if p0 < b_lo:
                    c0_eff = sample_2stop(b_lo)
                    thr_lo = 0.0
                else:
                    c0_eff = rgb(c0)
                    thr_lo = clamp01((p0 - b_lo) / (b_hi - b_lo))

                if p1 > b_hi:
                    c1_eff = sample_2stop(b_hi)
                    thr_hi = 1.0
                else:
                    c1_eff = rgb(c1)
                    thr_hi = clamp01((p1 - b_lo) / (b_hi - b_lo))

                t = rt.Noise()
                t.coords.coordType = 1
                t.size = max(0.05, float(fac['period_m']) * self.units * 2.5)
                detail = float(fac.get('detail', 2.0))
                rough = float(fac.get('roughness', 0.5))
                t.type = 1 if (detail >= 6.0 and rough >= 0.65) else 0
                t.levels = max(1.0, min(6.0, detail))
                t.thresholdLow = thr_lo
                t.thresholdHigh = max(thr_lo + 0.001, thr_hi)
                t.color1 = color(c0_eff)
                t.color2 = color(c1_eff)
                label += ' / noise ramp'
            else:
                fac_tex = self.texture(fac, label + ' / ramp_in')
                if len(stops) == 1:
                    t = self.texture(stops[0][1], label + ' / ramp_const')
                else:
                    cur = stops[0][1]
                    for idx in range(len(stops) - 1):
                        p0, _ = stops[idx]
                        p1, c1 = stops[idx + 1]
                        seg_mask = self._remap_output(fac_tex, p0, p1, 0.0, 1.0, True, f'{label} / seg{idx}')
                        cm = rt.CoronaMix()
                        cm.name = f'{label} / ramp{idx}'[:120]
                        cm.mixInSRgb = False
                        cm.mixOperation = 6
                        if isinstance(cur, (list, tuple)) and max(rgb(cur)) <= 1.0 and min(rgb(cur)) >= 0.0:
                            cm.colorBottom = color(cur)
                        else:
                            cm.texmapBottom = cur if not isinstance(cur, (list, tuple)) else self.texture(cur, label + ' / a')
                            cm.texmapBottomOn = True
                        if max(rgb(c1)) <= 1.0 and min(rgb(c1)) >= 0.0:
                            cm.colorTop = color(c1)
                        else:
                            cm.texmapTop = self.texture(c1, label + ' / b')
                            cm.texmapTopOn = True
                        cm.texmapMix = seg_mask
                        cm.texmapMixOn = True
                        cm.mixAmount = 1.0
                        cur = cm
                    t = cur
        elif x['op'] == 'invert':
            inv = expr_invert01(x['input'])
            t = self.texture(expr_mix(x['input'], inv, x.get('factor', 1.0)), label + ' / invert')
        elif x['op'] == 'remap':
            src = self.texture(x['input'], label + ' / remap_in')
            t = self._remap_output(src, x['from_min'], x['from_max'], x['to_min'], x['to_max'], x.get('clamp', True), label + ' / remap')
        elif x['op'] == 'gamma':
            t = rt.CoronaColorCorrect()
            t.inputTexmap = self.texture(x['input'], label + ' / gamma_in')
            t.gamma = max(0.01, float(x['gamma']))
        elif x['op'] == 'bc':
            t = rt.CoronaColorCorrect()
            t.inputTexmap = self.texture(x['input'], label + ' / bc_in')
            t.brightness = float(x['bright'])
            t.contrast = max(0.0, 1.0 + float(x['contrast']))
        elif x['op'] == 'hsv':
            t = rt.CoronaColorCorrect()
            t.inputTexmap = self.texture(x['input'], label + ' / hsv_in')
            t.hue = (float(x['hue']) - 0.5) * 360.0
            t.saturation = float(x['sat']) - 1.0
            t.exposure = math.log2(max(1e-4, float(x['val'])))
        elif x['op'] == 'ao':
            t = rt.CoronaAO()
            t.maxDistance = max(0.1, float(x.get('distance_m', 0.1)) * self.units)
            col = x.get('color', [1.0, 1.0, 1.0])
            if isinstance(col, dict):
                t.texmapUnoccluded = self.texture(col, label + ' / ao_col')
                t.texmapUnoccludedOn = True
            else:
                t.colorUnoccluded = color(col)
            t.colorOccluded = rt.Color(0, 0, 0)
        else:
            raise ValueError('Unknown shader op: ' + str(x))

        t.name = label[:120]
        self.maps[key] = t
        return t

    def make_fabric_falloff(self, base_col, lift):
        """Perpendicular/Parallel Falloff on Diffuse for realistic cloth/boucle/velvet edge sheen."""
        f = rt.Falloff()
        f.name = (self.label + ' / Fabric Sheen Falloff')[:120]
        f.type = 1  # Perpendicular/Parallel
        if isinstance(base_col, dict):
            base_tex = self.texture(base_col, self.label + ' / diffuse')
            grazing = rt.CoronaColorCorrect()
            grazing.name = (self.label + ' / Fabric Grazing Lift')[:120]
            grazing.inputTexmap = base_tex
            grazing.exposure = 0.65 * clamp01(lift)
            grazing.saturation = -0.18 * clamp01(lift)
            f.map1 = base_tex
            f.map1On = True
            f.map2 = grazing
            f.map2On = True
        else:
            c = rgb(base_col)
            boost = [min(1.0, x * (1.0 - 0.25 * lift) + 0.35 * lift) for x in c]
            f.color1 = color(c)
            f.map1On = False
            f.color2 = color(boost)
            f.map2On = False
        return f

    def wrap_clearcoat(self, base_mtl, coat_weight, coat_rough, coat_ior, coat_normal=None):
        """Wrap a base CoronaLegacyMtl in a genuine 2-layer Fresnel Clearcoat CoronaLayeredMtl."""
        base_mtl.name = (self.label + ' [Base]')[:120]

        coat = rt.CoronaLegacyMtl()
        coat.name = (self.label + ' [Clearcoat]')[:120]
        coat.pbrMode = True
        coat.legacyMode = False
        coat.bsdf = 3
        coat.levelDiffuse = 0.0
        coat.colorDiffuse = rt.Color(0, 0, 0)
        coat.levelReflect = 1.0
        coat.colorReflect = rt.Color(255, 255, 255)
        coat.fresnelIor = 999.0  # Fresnel handled cleanly by the CoronaLayeredMtl mask
        coat.reflectGlossiness = clamp01(1.0 - clamp01(scalar(coat_rough)))
        if coat_normal:
            nt, namt = self.bump(coat_normal, 'coat_normal')
            if nt is not None:
                coat.texmapBump = nt
                coat.texmapOnBump = True
                coat.mapamountBump = float(namt)

        mask = rt.Falloff()
        mask.name = (self.label + ' / Clearcoat Fresnel')[:120]
        mask.type = 2  # Fresnel
        mask.mtlIOROverride = False
        mask.ior = max(1.05, float(scalar(coat_ior)))

        lm = rt.CoronaLayeredMtl()
        lm.name = self.label
        lm.baseMtl = base_mtl
        lm.Layers[0] = coat
        lm.mixmaps[0] = mask
        lm.amounts[0] = clamp01(scalar(coat_weight)) * 100.0
        lm.layersOn[0] = True
        lm.masksOn[0] = True
        return lm

    def dielectric_ior(self, eta, spec, transmissive):
        if spec == 0.5:
            return eta
        if (isinstance(transmissive, dict) or scalar(transmissive) > 1e-4) or isinstance(eta, dict):
            return eta

        def at(level):
            if isinstance(level, dict):
                if level.get('op') == 'mix':
                    return expr_mix(at(level['a']), at(level['b']), level['factor'])
                return expr_mix(1.0, at(1.0), level)
            root = min(0.99, abs((eta - 1.0) / (eta + 1.0)) * math.sqrt(max(0.0, 2.0 * scalar(level))))
            return (1.0 + root) / (1.0 - root)

        return at(spec)

    def assign_color_slot(self, mat, val, col_prop, tex_prop, on_prop, label):
        if isinstance(val, dict):
            setattr(mat, tex_prop, self.texture(val, self.label + ' / ' + label))
            setattr(mat, on_prop, True)
        else:
            setattr(mat, col_prop, color(val))
            setattr(mat, on_prop, False)

    def assign_scalar_slot(self, mat, val, num_prop, tex_prop, on_prop, label, clamp_unit=False):
        if isinstance(val, dict):
            setattr(mat, tex_prop, self.texture(val, self.label + ' / ' + label))
            setattr(mat, on_prop, True)
        else:
            v = clamp01(scalar(val)) if clamp_unit else float(scalar(val))
            setattr(mat, num_prop, v)
            setattr(mat, on_prop, False)

    def bump(self, expr, label):
        if not expr:
            return None, 0.0
        if expr['op'] == 'tangent':
            t = rt.CoronaNormal()
            t.name = (self.label + ' / ' + label)[:120]
            t.normalMap = self.texture(expr['map'], label + ' / normal RGB')
            t.multiplier = float(expr['strength'])
            t.addGamma = False
            t.flipgreen = True
            return t, 1.0
        check(expr['op'] == 'height', 'Unknown normal expression: ' + str(expr))
        h_expr = expr['map']
        surface = self.texture(h_expr, self.label + ' / height')
        raw_mm = 1000.0 * float(expr['distance_m']) * float(expr['strength'])
        amount = raw_mm * (0.03 if (isinstance(h_expr, dict) and h_expr.get('op') == 'noise') else 0.25)
        if expr.get('invert'):
            amount = -amount
        if expr.get('under'):
            base, strength = self.bump(expr['under'], label + ' / under')
            if base is not None and rt.classOf(base) == rt.CoronaNormal and base.additionalBump is None:
                base.additionalBump = surface
                base.additionalBumpOn = True
                base.additionalBumpStrength = amount
                return base, strength
        return surface, amount

    def material(self, mid, record):
        m = rt.CoronaLegacyMtl()
        self.label = m.name = record['name']
        p = record['pbr']
        mcls = str(self.class_overrides.get(record['name'], record.get('class', 'DIELECTRIC'))).upper()
        msrc = record.get('source', 'AUTO')
        if record['name'] in self.class_overrides:
            msrc = 'OVERRIDE'

        m.pbrMode = True
        m.legacyMode = False
        m.bsdf = 3  # GGX

        base_col = p.get('color', [0.6, 0.6, 0.6])
        rough = p.get('roughness', 0.5)
        metal = p.get('metal', 0.0)
        ior_raw = p.get('ior', 1.5)
        spec = p.get('specular', 0.5)
        trans = p.get('transmission', 0.0)
        alpha = p.get('alpha', 1.0)
        thin = bool(p.get('thin', mcls == 'FOLIAGE'))
        opacity_cutout = bool(p.get('opacity_cutout', mcls == 'FOLIAGE'))

        # Apply smart class-aware defaults when overridden manually
        if mcls == 'METAL' and not isinstance(metal, dict) and scalar(metal) < 0.7:
            metal = 0.95
        elif mcls == 'GLASS' and not isinstance(trans, dict) and scalar(trans) < 0.5:
            trans = 1.0
        elif mcls == 'FOLIAGE':
            thin = True
            if isinstance(alpha, dict):
                opacity_cutout = True
            if not isinstance(ior_raw, dict) and abs(scalar(ior_raw) - 1.5) < 1e-3:
                ior_raw = 1.48
        elif mcls == 'LEATHER' and not isinstance(ior_raw, dict):
            ior_raw = 1.52
        elif mcls == 'RUBBER_MATTE' and not isinstance(ior_raw, dict):
            ior_raw = 1.45

        eta_diel = self.dielectric_ior(ior_raw, spec, trans)
        gloss = expr_invert01(rough)
        self.assign_scalar_slot(m, gloss, 'reflectGlossiness', 'texmapReflectGlossiness', 'texmapOnReflectGlossiness', 'reflectGlossiness', clamp_unit=True)

        metal_is_map = isinstance(metal, dict)
        trans_is_map = isinstance(trans, dict)

        if not metal_is_map and not trans_is_map:
            met = clamp01(scalar(metal))
            tr = clamp01(scalar(trans))

            diff_level = (1.0 - met) * (1.0 - tr)
            m.levelDiffuse = diff_level
            if diff_level > 1e-4:
                if mcls == 'FABRIC':
                    lift = float(p.get('sheen_lift', max(0.28, scalar(p.get('sheen', 0.4)) * 0.65)))
                    if lift > 0.05:
                        m.texmapDiffuse = self.make_fabric_falloff(base_col, lift)
                        m.texmapOnDiffuse = True
                    else:
                        self.assign_color_slot(m, base_col, 'colorDiffuse', 'texmapDiffuse', 'texmapOnDiffuse', 'diffuse')
                else:
                    self.assign_color_slot(m, base_col, 'colorDiffuse', 'texmapDiffuse', 'texmapOnDiffuse', 'diffuse')
            else:
                m.levelDiffuse = 0.0
                m.colorDiffuse = rt.Color(0, 0, 0)
                m.texmapOnDiffuse = False

            if not isinstance(spec, dict) and scalar(spec) <= 1e-5 and met <= 1e-4 and tr <= 1e-4:
                m.levelReflect = 0.0
                m.colorReflect = rt.Color(0, 0, 0)
                m.fresnelIor = 1.5
            else:
                if mcls == 'FABRIC':
                    m.levelReflect = 0.35
                    m.colorReflect = rt.Color(255, 255, 255)
                    m.texmapOnReflect = False
                    m.fresnelIor = 1.35
                elif mcls == 'RUBBER_MATTE':
                    m.levelReflect = 0.70
                    m.colorReflect = rt.Color(255, 255, 255)
                    m.texmapOnReflect = False
                    self.assign_scalar_slot(m, eta_diel, 'fresnelIor', 'texmapFresnelIor', 'texmapOnFresnelIor', 'fresnelIor')
                else:
                    m.levelReflect = 1.0
                    if met <= 1e-4:
                        m.colorReflect = rt.Color(255, 255, 255)
                        m.texmapOnReflect = False
                        self.assign_scalar_slot(m, eta_diel, 'fresnelIor', 'texmapFresnelIor', 'texmapOnFresnelIor', 'fresnelIor')
                    elif met >= 0.999:
                        self.assign_color_slot(m, base_col, 'colorReflect', 'texmapReflect', 'texmapOnReflect', 'reflect')
                        m.fresnelIor = 999.0
                        m.texmapOnFresnelIor = False
                    else:
                        eta_val = scalar(eta_diel) if not isinstance(eta_diel, dict) else 1.5
                        f0_diel = ((eta_val - 1.0) / max(1e-4, eta_val + 1.0)) ** 2
                        f_eff = (1.0 - met) * f0_diel + met
                        tint_weight = met / max(1e-6, f_eff)
                        refl_col = base_col if tint_weight >= 0.99 else expr_mix([1.0, 1.0, 1.0], base_col, tint_weight)
                        self.assign_color_slot(m, refl_col, 'colorReflect', 'texmapReflect', 'texmapOnReflect', 'reflect')
                        if f_eff >= 0.99:
                            m.fresnelIor = 999.0
                        else:
                            rt_f = math.sqrt(f_eff)
                            m.fresnelIor = min(999.0, (1.0 + rt_f) / max(1e-4, 1.0 - rt_f))
                        m.texmapOnFresnelIor = False
        else:
            inv_m = expr_invert01(metal)
            inv_t = expr_invert01(trans)
            m.levelDiffuse = 1.0
            self.assign_color_slot(m, expr_mul(base_col, expr_mul(inv_m, inv_t)), 'colorDiffuse', 'texmapDiffuse', 'texmapOnDiffuse', 'diffuse')
            m.levelReflect = 1.0
            self.assign_color_slot(m, expr_mix([1.0, 1.0, 1.0], base_col, metal), 'colorReflect', 'texmapReflect', 'texmapOnReflect', 'reflect')
            self.assign_scalar_slot(m, expr_mix(eta_diel, 40.0, metal), 'fresnelIor', 'texmapFresnelIor', 'texmapOnFresnelIor', 'fresnelIor')

        # Refraction
        m.thin = thin
        if trans_is_map or scalar(trans) > 1e-4:
            if trans_is_map:
                m.levelRefract = 1.0
                self.assign_color_slot(m, expr_mul(base_col, trans), 'colorRefract', 'texmapRefract', 'texmapOnRefract', 'refract')
            else:
                m.levelRefract = clamp01(scalar(trans))
                self.assign_color_slot(m, base_col, 'colorRefract', 'texmapRefract', 'texmapOnRefract', 'refract')
            self.assign_scalar_slot(m, gloss, 'refractGlossiness', 'texmapRefractGlossiness', 'texmapOnRefractGlossiness', 'refractGlossiness', clamp_unit=True)
            self.assign_scalar_slot(m, ior_raw, 'ior', 'texmapIor', 'texmapOnIor', 'ior')
        else:
            m.levelRefract = 0.0

        # Translucency (FOLIAGE & thin FABRIC)
        transl = p.get('translucency', 0.35 if mcls == 'FOLIAGE' else 0.0)
        if isinstance(transl, dict) or scalar(transl) > 1e-4:
            if isinstance(transl, dict):
                m.levelTranslucency = 1.0
                m.texmapTranslucencyFraction = self.texture(transl, self.label + ' / translucency_fac')
                m.texmapOnTranslucencyFraction = True
            else:
                m.levelTranslucency = clamp01(scalar(transl))
                m.texmapOnTranslucencyFraction = False
            tcol = p.get('translucency_color', base_col)
            self.assign_color_slot(m, tcol, 'colorTranslucency', 'texmapTranslucency', 'texmapOnTranslucency', 'translucency')

        # Opacity / Cutout (FOLIAGE leaf cards, decals, lace)
        m.opacityCutout = opacity_cutout
        if isinstance(alpha, dict) or scalar(alpha) < 0.9999:
            if isinstance(alpha, dict):
                m.levelOpacity = 1.0
                m.texmapOpacity = self.texture(alpha, self.label + ' / opacity')
                m.texmapOnOpacity = True
            else:
                m.levelOpacity = clamp01(scalar(alpha))
                m.texmapOnOpacity = False

        # Anisotropy
        aniso = p.get('anisotropy', 0.0)
        if isinstance(aniso, dict) or abs(scalar(aniso)) > 1e-4:
            self.assign_scalar_slot(m, aniso, 'anisotropy', 'texmapReflectAnisotropy', 'texmapOnAnisotropy', 'anisotropy')
        aniso_rot = p.get('anisotropy_rotation', 0.0)
        if isinstance(aniso_rot, dict) or abs(scalar(aniso_rot)) > 1e-4:
            self.assign_scalar_slot(m, aniso_rot, 'anisotropyRotation', 'texmapReflectAnisotropyRotation', 'texmapOnAnisotropyRotation', 'anisotropyRotation')

        # SSS
        sss = p.get('sss', 0.0)
        if isinstance(sss, dict) or scalar(sss) > 1e-4:
            self.assign_scalar_slot(m, sss, 'levelSss', 'texmapSssAmount', 'texmapOnSssAmount', 'sss', clamp_unit=True)
            if p.get('sss_scale'):
                rad = p.get('sss_radius', [1.0, 0.2, 0.1])
                if not isinstance(rad, dict):
                    m.sssRadius = max(0.001, sum(rgb(rad)) / 3.0 * float(p['sss_scale']) * self.units)
            self.assign_color_slot(m, base_col, 'sssScatterColor', 'texmapSssScatterColor', 'texmapOnSssScatterColor', 'sssColor')

        # Self-Illumination
        emission = p.get('emission', 0.0)
        strength = p.get('emission_strength', 0.0)
        if isinstance(strength, dict):
            m.levelSelfIllum = 1.0
            self.assign_color_slot(m, expr_mul(emission, strength), 'colorSelfIllum', 'texmapSelfIllum', 'texmapOnSelfIllum', 'selfIllum')
        elif scalar(strength) > 1e-5:
            m.levelSelfIllum = float(scalar(strength))
            self.assign_color_slot(m, emission, 'colorSelfIllum', 'texmapSelfIllum', 'texmapOnSelfIllum', 'selfIllum')
        else:
            m.levelSelfIllum = 0.0

        # Normal / Bump
        bump_desc = '—'
        if p.get('normal'):
            t, amount = self.bump(p['normal'], 'normal')
            if t is not None:
                m.texmapBump = t
                m.texmapOnBump = True
                m.mapamountBump = float(amount)
                bump_desc = f"{rt.classOf(t)} ({amount:.4g})"

        # Genuine 2-layer Clearcoat via CoronaLayeredMtl for CARPAINT_COAT or varnished WOOD/CERAMIC
        coat_w = scalar(p.get('coat', 1.0 if mcls == 'CARPAINT_COAT' else 0.0)) if not isinstance(p.get('coat', 0.0), dict) else 1.0
        use_clearcoat = (mcls == 'CARPAINT_COAT') or (coat_w >= 0.05)
        final_mtl = m
        mtl_class_name = 'CoronaLegacyMtl'
        if use_clearcoat:
            coat_rough = p.get('coat_roughness', 0.03 if mcls == 'CARPAINT_COAT' else 0.10)
            coat_ior = p.get('coat_ior', 1.54 if mcls == 'CARPAINT_COAT' else 1.50)
            final_mtl = self.wrap_clearcoat(m, max(0.05, coat_w), coat_rough, coat_ior, p.get('coat_normal'))
            mtl_class_name = f"CoronaLayeredMtl (Coat {int(round(clamp01(coat_w)*100))}%)"

        # Show basecolor texture in 3ds Max shaded viewport (works for both CoronaLegacyMtl & CoronaLayeredMtl)
        if isinstance(base_col, dict) and base_col.get('op') == 'bitmap':
            try:
                vp_tex = self.texture(base_col, self.label + ' / diffuse')
                rt.showTextureMap(m, vp_tex, True)
                if final_mtl is not m:
                    rt.showTextureMap(final_mtl, vp_tex, True)
            except Exception:
                pass

        self.summaries[mid] = {
            'name': record['name'],
            'class': mcls,
            'source': msrc,
            'mtl_class': mtl_class_name,
            'levelDiffuse': round(float(m.levelDiffuse), 4),
            'diffuse': f"Map({rt.classOf(m.texmapDiffuse)})" if m.texmapOnDiffuse and m.texmapDiffuse else fmt_rgb([m.colorDiffuse.r / 255.0, m.colorDiffuse.g / 255.0, m.colorDiffuse.b / 255.0]),
            'levelReflect': round(float(m.levelReflect), 4),
            'reflect': f"Map({rt.classOf(m.texmapReflect)})" if m.texmapOnReflect and m.texmapReflect else fmt_rgb([m.colorReflect.r / 255.0, m.colorReflect.g / 255.0, m.colorReflect.b / 255.0]),
            'reflectGlossiness': f"Map({rt.classOf(m.texmapReflectGlossiness)})" if m.texmapOnReflectGlossiness and m.texmapReflectGlossiness else round(float(m.reflectGlossiness), 4),
            'fresnelIor': f"Map({rt.classOf(m.texmapFresnelIor)})" if m.texmapOnFresnelIor and m.texmapFresnelIor else round(float(m.fresnelIor), 3),
            'levelRefract': round(float(m.levelRefract), 4),
            'ior': round(float(m.ior), 3),
            'levelTranslucency': round(float(m.levelTranslucency), 4),
            'levelSelfIllum': round(float(m.levelSelfIllum), 4),
            'opacityCutout': bool(m.opacityCutout),
            'bump': bump_desc,
        }
        return final_mtl


def source_matrix(rows, units):
    return rt.Matrix3(*[rt.Point3(*[rows[i][j] * (units if j == 3 else 1.0) for i in range(3)]) for j in range(4)])


def replace_light(anchor, spec, units):
    p = spec['light']
    t = source_matrix(spec['world_matrix_m'], units)
    x, y, z = t.row1, t.row2, t.row3
    light = rt.CoronaLight()
    light.name = 'BCB emitter'
    light.parent = anchor.parent
    light.transform = rt.Matrix3(rt.normalize(x), rt.normalize(y), rt.normalize(z), t.row4)
    if p['kind'] == 'POINT':
        radius = max(0.0001, p['radius_m'])
        light.shape = 0
        light.width = radius * units
        area = 4.0 * math.pi * radius * radius
        light.visibleDirectly = False
        light.visibleRefl = False
        light.visibleRefr = False
        light.occludeOtherLights = False
    else:
        w = max(0.0001, p['width_m'] * rt.length(x))
        h = max(0.0001, (p['height_m'] if p['shape'] in ('RECTANGLE', 'ELLIPSE') else p['width_m']) * rt.length(y))
        if p['shape'] in ('DISK', 'ELLIPSE'):
            light.shape = 2
            light.width = math.sqrt(w * h) / 2.0 * units
            area = w * h * math.pi / 4.0
        else:
            light.shape = 1
            light.width, light.height = w * units, h * units
            area = w * h
        light.visibleDirectly = False
    light.intensityUnits = 0
    light.intensity = max(0.0, p['power']) / (area * math.pi)
    light.color = color(p['color'])
    light.iesOn = False
    rt.setUserProp(light, 'BCB_Source_W', str(p['power']))
    for child in list(anchor.children):
        tm = child.transform
        child.parent, child.transform = light, tm
    rt.delete(anchor)
    return light


MEASURE = '''(fn bcbMeshStats m channels = (
 local hist=#(), uvs=#()
 for i=1 to m.numfaces do (local k=getFaceMatID m i; if hist[k]==undefined do hist[k]=0; hist[k]+=1)
 for ch=1 to channels do (
   local a=[1e30,1e30,0], b=[-1e30,-1e30,0]
   if not (meshop.getMapSupport m ch) or (meshop.getNumMapVerts m ch)==0 then append uvs undefined else (
     for v=1 to (meshop.getNumMapVerts m ch) do (local p=meshop.getMapVert m ch v;
       if p.x<a.x do a.x=p.x; if p.y<a.y do a.y=p.y; if p.x>b.x do b.x=p.x; if p.y>b.y do b.y=p.y)
     append uvs #(a,b)))
 #(m.numfaces,hist,uvs)))'''


def assignments(old, g, shaders, cache, ids):
    def key(material):
        m = re.search(r'BCM_[0-9A-F]{12}', str(material.name) if material is not None else '')
        check(m and m[0] in shaders, 'FBX material key not found: ' + str(material))
        return m[0]

    if not rt.isProperty(old, 'materialIDList'):
        mid = key(old)
        check(mid in g['slots'], 'Unexpected single material: ' + mid)
        return shaders[mid], {k: mid for k in ids}
    pairs = tuple((int(k), key(m)) for k, m in zip(old.materialIDList, old.materialList) if m is not None)
    check(all(mid in g['slots'] for _, mid in pairs), 'Unexpected FBX multi/sub key')
    if pairs not in cache:
        multi = rt.MultiMaterial(numsubs=len(pairs))
        multi.name = 'CoronaLegacy | ' + ' + '.join(str(shaders[mid].name) for _, mid in pairs)[:135]
        for i, (k, mid) in enumerate(pairs):
            multi.materialIDList[i] = k
            multi.materialList[i] = shaders[mid]
            multi.names[i] = str(shaders[mid].name)
        cache[pairs] = multi
    return cache[pairs], dict(pairs)


def populate_material_editor(materials, multi_cache, primary_mtl=None):
    ordered = []
    if primary_mtl is not None:
        ordered.append(primary_mtl)
    for m in sorted(materials.values(), key=lambda m: str(m.name).casefold()):
        if m not in ordered:
            ordered.append(m)
    for m in multi_cache.values():
        if m not in ordered:
            ordered.append(m)
    for idx, mtl in enumerate(ordered[:24]):
        try:
            rt.meditMaterials[idx] = mtl
        except Exception:
            pass


REMAP_POLY_IDS = '''(fn bcbRemapPolyMatIDs obj oldToNew = (
    local n = polyop.getNumFaces obj
    for f = 1 to n do (
        local oldId = polyop.getFaceMatID obj f
        local newId = undefined
        for pair in oldToNew do (
            if pair[1] == oldId do (newId = pair[2]; exit)
        )
        if newId != undefined do polyop.setFaceMatID obj f newId
    )
))'''

SET_ALL_POLY_ID = '''(fn bcbSetAllPolyMatID obj newId = (
    local n = polyop.getNumFaces obj
    if n > 0 do polyop.setFaceMatID obj #{1..n} newId
))'''


def collapse_to_single_editable_poly(mesh_nodes, all_new_nodes, asset_name, materials_dict):
    """Convert all imported model meshes to Editable_Poly and attach into ONE single Editable_Poly
    with a unified Multi/Sub-Object material (remapping every face's Material ID accurately),
    clean identity XForm, bottom-center pivot, and single TurboSmooth if all parts used SubD.
    """
    if not mesh_nodes:
        return None, None

    remap_fn = rt.execute(REMAP_POLY_IDS)
    set_all_fn = rt.execute(SET_ALL_POLY_ID)

    # 1. Inspect TurboSmooth across all mesh parts
    ts_levels = []
    for n in mesh_nodes:
        ts_mod = None
        for mod in n.modifiers:
            if rt.classOf(mod) == rt.TurboSmooth:
                ts_mod = mod
                break
        ts_levels.append((int(ts_mod.iterations), int(ts_mod.renderIterations if ts_mod.useRenderIterations else ts_mod.iterations)) if ts_mod else None)

    all_have_ts = all(x is not None for x in ts_levels)
    max_ts_lvl = max((x[0] for x in ts_levels if x is not None), default=0)
    max_ts_rlvl = max((x[1] for x in ts_levels if x is not None), default=0)

    # 2. Collect all unique leaf materials in deterministic name order -> assign unified 1-based slot IDs
    leaf_by_handle = {}
    for n in mesh_nodes:
        mat = n.material
        if mat is None:
            continue
        if rt.isProperty(mat, 'materialIDList'):
            for sub in mat.materialList:
                if sub is not None:
                    leaf_by_handle[hid(sub)] = sub
        else:
            leaf_by_handle[hid(mat)] = mat

    ordered_leaves = sorted(leaf_by_handle.values(), key=lambda m: str(m.name).casefold())
    slot_by_handle = {hid(m): idx + 1 for idx, m in enumerate(ordered_leaves)}

    if len(ordered_leaves) == 1:
        unified_mtl = ordered_leaves[0]
    elif len(ordered_leaves) > 1:
        multi = rt.MultiMaterial(numsubs=len(ordered_leaves))
        multi.name = asset_name
        for i, sub in enumerate(ordered_leaves):
            multi.materialIDList[i] = i + 1
            multi.materialList[i] = sub
            multi.names[i] = str(sub.name)
        unified_mtl = multi
    else:
        unified_mtl = None

    # 3. Prepare each mesh: make unique, detach hierarchy (keep world transform), convert to Editable_Poly, remap MatIDs
    prepared = []
    max_uv_ch = 0
    for n in mesh_nodes:
        orig_mat = n.material
        # Make instance unique so convertToPoly / MatID edit never mutates a sibling
        try:
            rt.InstanceMgr.MakeObjectsUnique(n, rt.Name('individual'))
        except Exception:
            pass
        tm = n.transform
        n.parent = None
        n.transform = tm

        # If ALL parts share SubD, strip per-part TurboSmooth so we keep a light pure-quad cage
        # and re-apply ONE TurboSmooth on the collapsed master Editable_Poly.
        if all_have_ts:
            for idx in range(len(n.modifiers) - 1, -1, -1):
                if rt.classOf(n.modifiers[idx]) == rt.TurboSmooth:
                    rt.deleteModifier(n, idx + 1)

        rt.convertToPoly(n)

        # Track highest supported UV map channel
        for ch in range(1, 5):
            if rt.polyop.getMapSupport(n, ch):
                max_uv_ch = max(max_uv_ch, ch)

        # Remap Material IDs to unified MultiMaterial slots
        if orig_mat is not None:
            if rt.isProperty(orig_mat, 'materialIDList'):
                pairs = rt.Array()
                for old_k, sub in zip(orig_mat.materialIDList, orig_mat.materialList):
                    if sub is not None and hid(sub) in slot_by_handle:
                        rt.append(pairs, rt.Array(int(old_k), int(slot_by_handle[hid(sub)])))
                if len(pairs) > 0:
                    remap_fn(n, pairs)
            elif hid(orig_mat) in slot_by_handle:
                set_all_fn(n, int(slot_by_handle[hid(orig_mat)]))

        prepared.append(n)

    # Ensure every part initializes map channels 1..max_uv_ch before attach so UVs are never dropped
    if max_uv_ch > 0:
        for n in prepared:
            for ch in range(1, max_uv_ch + 1):
                if not rt.polyop.getMapSupport(n, ch):
                    rt.polyop.defaultMapFaces(n, ch)

    # 4. Create a clean empty Editable_Poly at world origin with exact identity transform (Reset XForm clean!)
    master = rt.Box(length=1.0, width=1.0, height=1.0, pos=rt.Point3(0.0, 0.0, 0.0))
    rt.convertToPoly(master)
    nf_box = int(rt.polyop.getNumFaces(master))
    if nf_box > 0:
        rt.polyop.deleteFaces(master, rt.BitArray(*range(1, nf_box + 1)))
    if max_uv_ch > 0:
        for ch in range(1, max_uv_ch + 1):
            if not rt.polyop.getMapSupport(master, ch):
                rt.polyop.setMapSupport(master, ch, True)

    # Attach every mesh cleanly into master (transforms into master's world-aligned identity space)
    # Clear n.material before attach so 3ds Max never auto-remaps our unified Material IDs!
    for n in prepared:
        n.material = None
        rt.polyop.attach(master, n)

    master.name = asset_name
    if unified_mtl is not None:
        master.material = unified_mtl

    # Place pivot cleanly at bottom-center (standard 3DDD / marketplace placement)
    lo, hi = rt.nodeGetBoundingBox(master, rt.Matrix3(1))
    master.pivot = rt.Point3(0.5 * (float(lo[0]) + float(hi[0])), 0.5 * (float(lo[1]) + float(hi[1])), float(lo[2]))

    # Re-apply ONE non-destructive TurboSmooth modifier if all merged parts were SubD cages
    if all_have_ts and (max_ts_lvl > 0 or max_ts_rlvl > 0):
        ts = rt.TurboSmooth()
        ts.iterations = max(0, max_ts_lvl)
        ts.useRenderIterations = (max_ts_rlvl != max_ts_lvl)
        ts.renderIterations = max(0, max_ts_rlvl)
        ts.isolineDisplay = True
        rt.addModifier(master, ts)

    # Re-parent imported CoronaLights to master and clean up orphaned empty helpers
    for obj in list(all_new_nodes):
        if not rt.isValidNode(obj) or hid(obj) == hid(master):
            continue
        sc = rt.superClassOf(obj)
        if sc == rt.light:
            tm = obj.transform
            obj.parent = master
            obj.transform = tm
        elif sc == rt.helper and len(obj.children) == 0:
            rt.delete(obj)

    return master, unified_mtl


def resolve_hdri():
    env_val = os.environ.get('BCB_HDRI', '').strip()
    if env_val:
        p = Path(env_val)
        if p.is_file():
            return p
    for cand in PREFERRED_HDRIS:
        p = Path(cand)
        if p.is_file():
            return p
    hdri_dir = Path(r'D:\HDRI')
    if hdri_dir.is_dir():
        for ext in ('*.exr', '*.hdr'):
            found = sorted(hdri_dir.glob(ext))
            if found:
                return found[0]
    return None


def configure_corona_renderer(passes=16, exposure_ev=0.35, bg_mode='DARK'):
    r = rt.CoronaRenderer()
    r.progressive_passLimit = max(1, int(passes))
    try:
        r.image_prefilter_type = 2  # Tent (required for AI OIDN denoiser)
        r.denoise_filterType = 4    # Intel OIDN
    except Exception:
        r.denoise_filterType = 2
    r.denoise_blendAmount = 0.65

    mode = (bg_mode or 'DARK').strip().upper()
    if mode == 'HDRI':
        r.bg_overrideDirect = False
    elif mode == 'WHITE':
        r.bg_overrideDirect = True
        r.bg_colorDirect = rt.Color(232, 232, 236)
    elif mode == 'LIGHT':
        r.bg_overrideDirect = True
        r.bg_colorDirect = rt.Color(150, 150, 156)
    else:
        r.bg_overrideDirect = True
        r.bg_colorDirect = rt.Color(30, 30, 34)
    r.bg_overrideReflect = False
    r.bg_overrideRefract = False

    r.bloomGlare_enabled = True
    r.bloomGlare_bloomIntensity = 0.30
    r.bloomGlare_glareIntensity = 0.25
    r.bloomGlare_threshold = 2.8

    if abs(exposure_ev) > 1e-4:
        op = getattr(r, 'colorMap_pipeline', None)
        guard = 0
        while op is not None and guard < 25:
            if str(rt.classOf(op)) == 'SimpleExposureOperatorPlugin':
                op.colorMappingOperator_simpleExposure = float(exposure_ev)
                break
            op = getattr(op, 'colorMappingOperator_nextOperator', None)
            guard += 1

    rt.renderers.current = r
    return r


def setup_hdri_studio(mesh_nodes, width=1200, height=1200, passes=16, exposure_ev=0.35, bg_mode='DARK'):
    r = configure_corona_renderer(passes=passes, exposure_ev=exposure_ev, bg_mode=bg_mode)

    hdri_path = resolve_hdri()
    hdri_used = None
    if hdri_path is not None:
        env = rt.CoronaBitmap()
        env.name = 'BCB_Studio_HDRI'
        env.filename = str(hdri_path)
        env.enviroMapping = 0
        env.useLegacyGamma = False
        env.gamma = -1.0
        env.uAngle = float(os.environ.get('BCB_HDRI_ROT', '0.0'))
        env.output.Output_Amount = float(os.environ.get('BCB_HDRI_MULT', '1.4'))
        rt.environmentMap = env
        rt.useEnvironmentMap = True
        hdri_used = str(hdri_path)
    else:
        rt.useEnvironmentMap = False
        rt.backgroundColor = rt.Color(120, 120, 125)

    bmin = [1e30, 1e30, 1e30]
    bmax = [-1e30, -1e30, -1e30]
    for n in mesh_nodes:
        lo, hi = rt.nodeGetBoundingBox(n, rt.Matrix3(1))
        for i in range(3):
            bmin[i] = min(bmin[i], float(lo[i]))
            bmax[i] = max(bmax[i], float(hi[i]))

    cx = 0.5 * (bmin[0] + bmax[0])
    cy = 0.5 * (bmin[1] + bmax[1])
    cz = 0.5 * (bmin[2] + bmax[2])
    dx = max(1.0, bmax[0] - bmin[0])
    dy = max(1.0, bmax[1] - bmin[1])
    dz = max(1.0, bmax[2] - bmin[2])

    az_deg = -22.0
    el_deg = 7.0 if dz > 1.15 * max(dx, dy) else 19.0
    az = math.radians(az_deg)
    el = math.radians(el_deg)

    cam_dir_x = math.sin(az) * math.cos(el)
    cam_dir_y = -math.cos(az) * math.cos(el)
    cam_dir_z = math.sin(el)

    fx, fy, fz = -cam_dir_x, -cam_dir_y, -cam_dir_z
    rx, ry, rz = fy, -fx, 0.0
    rlen = math.hypot(rx, ry) or 1.0
    rx, ry = rx / rlen, ry / rlen
    ux = ry * fz - rz * fy
    uy = rz * fx - rx * fz
    uz = rx * fy - ry * fx

    focal_mm = 55.0
    sensor_w = 36.0
    aspect = float(width) / max(1.0, float(height))
    tan_h = (sensor_w * 0.5) / focal_mm
    tan_v = tan_h / aspect
    fill_ratio = 0.80

    corners = [
        (x - cx, y - cy, z - cz)
        for x in (bmin[0], bmax[0])
        for y in (bmin[1], bmax[1])
        for z in (bmin[2], bmax[2])
    ]
    dist = 0.0
    for px, py, pz in corners:
        proj_r = abs(px * rx + py * ry + pz * rz)
        proj_u = abs(px * ux + py * uy + pz * uz)
        proj_f = px * fx + py * fy + pz * fz
        d_h = proj_r / (tan_h * fill_ratio) - proj_f
        d_v = proj_u / (tan_v * fill_ratio) - proj_f
        dist = max(dist, d_h, d_v)
    dist = max(dist, max(dx, dy, dz) * 1.2)

    cam_pos = rt.Point3(cx + cam_dir_x * dist, cy + cam_dir_y * dist, cz + cam_dir_z * dist)
    tgt_pos = rt.Point3(cx, cy, cz)

    cam = rt.CoronaCam()
    cam.name = 'BCB_Preview_Camera'
    cam.targeted = True
    cam.pos = cam_pos
    cam.target.name = 'BCB_Preview_Camera.Target'
    cam.target.pos = tgt_pos
    cam.focalLength = focal_mm
    cam.sensorWidth = sensor_w

    layer = rt.LayerManager.getLayerFromName('BCB_Studio')
    if layer is None:
        layer = rt.LayerManager.newLayerFromName('BCB_Studio')
    if layer is not None:
        layer.addNode(cam)
        layer.addNode(cam.target)

    rt.renderWidth = int(width)
    rt.renderHeight = int(height)
    try:
        rt.viewport.setCamera(cam)
    except Exception:
        pass

    return {
        'camera': cam,
        'renderer': r,
        'hdri': hdri_used,
        'bounds_mm': [bmin, bmax],
        'size_mm': [dx, dy, dz],
        'camera_distance_mm': dist,
    }


def append_corona_guide(root, report):
    md_path = Path(root) / 'materials.md'
    if not md_path.is_file():
        return
    marker = '\n## Итоговые материалы Corona (3ds Max v2)'
    text = md_path.read_text('utf8')
    if marker in text:
        text = text.split(marker)[0]

    lines = [
        marker,
        '',
        f"Corona `{report['corona']}` · Паспорт: `{report.get('passport') or 'AUTO'}` · "
        f"HDRI: `{report.get('hdri') or 'не задана'}` · Рендер: `{report.get('preview') or 'не выполнялся'}`",
        '',
        '| Материал | Класс | Тип в Max | Diffuse | Reflect | Gloss | Fresnel IOR | Refract / IOR | Transluc. | Self-Illum | Bump / Normal |',
        '|---|---|---|---|---|---|---|---|---|---|---|',
    ]
    for mid, s in sorted(report.get('corona_materials', {}).items(), key=lambda kv: kv[1]['name'].casefold()):
        lines.append(
            f"| {s['name'].replace('|', ' / ')} "
            f"| **{s.get('class', 'DIELECTRIC')}** "
            f"| `{s.get('mtl_class', 'CoronaLegacyMtl')}` "
            f"| {s['levelDiffuse']} / {s['diffuse']} "
            f"| {s['levelReflect']} / {s['reflect']} "
            f"| {s['reflectGlossiness']} "
            f"| {s['fresnelIor']} "
            f"| {s['levelRefract']} / {s['ior']} "
            f"| {s['levelTranslucency']} "
            f"| {s['levelSelfIllum']} "
            f"| {s['bump']} |"
        )
    if report.get('max_notes'):
        lines.extend(['', '### Замечания импортёра Corona v2'])
        lines.extend('- ' + n for n in report['max_notes'])
    md_path.write_text(text.rstrip() + '\n' + '\n'.join(lines) + '\n', 'utf8')


def import_package(path, setup_studio=False, width=1200, height=1200, passes=16, exposure_ev=0.35, bg_mode='DARK', class_overrides=None, collapse_single=True):
    data, files, root = package(path)
    units = float(rt.units.decodeValue('1m'))
    sh = LegacyShadersV2(files, units, class_overrides=class_overrides)
    materials = {k: sh.material(k, v) for k, v in data['materials'].items()}
    records = {r['id']: r for r in data['objects']}
    check(len(records) == len(data['objects']), 'Duplicate source object IDs')

    before = {hid(o) for o in rt.objects}
    selection = list(rt.selection)
    multi_cache, stat_cache, masters = {}, {}, {}
    mesh_nodes = []

    report = {
        'asset': data['asset'],
        'source': data['source'],
        'passport': data.get('passport'),
        'corona': str(rt.CoronaRenderer.CoronaFp.getCoronaVersion()),
        'material_type': 'CoronaLegacyMtl / CoronaLayeredMtl (v2)',
        'units_per_m': units,
        'materials': len(materials),
        'corona_materials': sh.summaries,
        'files': len(data['files']),
        'objects': [],
        'triangles': 0,
        'unique_meshes': 0,
        'instances': 0,
        'turbosmooth_objects': 0,
        'lights': 0,
        'max_bounds_error_mm': 0.0,
        'notes': list(data['notes']),
        'max_notes': [],
    }

    rt.pluginManager.loadClass(rt.FBXIMP)
    measure = rt.execute(MEASURE)

    def new_nodes():
        return [obj for obj in rt.objects if hid(obj) not in before]

    try:
        check(rt.FBXImporterSetParam('PushSettings'), 'Cannot preserve FBX importer settings')
        try:
            for key, val in [
                ('Mode', 'create'), ('Animation', False), ('FillTimeline', False),
                ('Cameras', False), ('Lights', False), ('ScaleConversion', True),
                ('AxisConversion', True), ('UpAxis', 'Z'),
            ]:
                check(rt.FBXImporterSetParam(key, val), 'FBX option unsupported: ' + key)
            rt.importFile(str(files[data['fbx']]), rt.Name('noPrompt'), using=rt.FBXIMP)
        finally:
            rt.FBXImporterSetParam('PopSettings')

        lookup = {}
        for n in new_nodes():
            m = re.search(r'BCO_[0-9A-F]{12}', str(n.name))
            check(m and m[0] in records and m[0] not in lookup, 'Unexpected FBX object: ' + str(n.name))
            lookup[m[0]] = n
        check(lookup.keys() == records.keys(), 'FBX missing nodes: ' + str(records.keys() - lookup.keys()))

        for oid, r in records.items():
            parent = lookup.get(r['parent'])
            check(lookup[oid].parent == parent, 'FBX hierarchy mismatch: ' + r['name'])

        old_mats = {oid: lookup[oid].material for oid, r in records.items() if r['type'] == 'MESH'}
        for oid, r in records.items():
            if r['type'] == 'LIGHT':
                lookup[oid] = replace_light(lookup[oid], r, units)
                report['lights'] += 1

        used_names = {str(n.name).casefold() for n in rt.objects if hid(n) in before}
        for oid, r in records.items():
            n = lookup[oid]
            name = r['name']
            serial = 2
            while name.casefold() in used_names:
                name = r['name'] + ' [' + str(serial) + ']'
                serial += 1
            n.name = name
            used_names.add(name.casefold())

            node_report = {'id': oid, 'name': str(n.name), 'type': r['type'], 'collection': r.get('collection', '')}
            report['objects'].append(node_report)
            rt.setUserProp(n, 'BCB_ID', oid)
            if r['type'] != 'MESH':
                continue

            mesh_nodes.append(n)
            gid = r['geometry']
            g = data['geometry'][gid]
            if gid not in masters:
                masters[gid] = n
            elif hid(n.baseObject) != hid(masters[gid].baseObject):
                rt.instanceReplace(n, masters[gid])
                check(hid(n.baseObject) == hid(masters[gid].baseObject), 'Cannot restore instance: ' + name)

            bounds = [[float(v) / units for v in p] for p in rt.nodeGetBoundingBox(n, rt.Matrix3(1))]
            err = 1000.0 * max(abs(a - b) for p, q in zip(bounds, r['bounds_m']) for a, b in zip(p, q))
            magnitude = max(abs(v) for p in r['bounds_m'] for v in p)
            check(err < 0.05 + 0.002 * magnitude, f'{name}: отклонение габарита {err:.4f} мм')
            report['max_bounds_error_mm'] = max(err, report['max_bounds_error_mm'])

            if gid not in stat_cache:
                mesh = rt.snapshotAsMesh(n)
                faces, hist, uv = measure(mesh, len(g['uv']))
                face_ids = {i: int(c) for i, c in enumerate(hist, 1) if c}
                check(faces == g['triangles'], f'{name}: {faces} / {g["triangles"]} triangles')
                for i, pair in enumerate(uv):
                    check(pair is not None, f'{name}: UV {i + 1} missing')
                    uv_err = max(abs(float(p[k]) - q[k]) for p, q in zip(pair, g['uv_bounds'][i]) for k in (0, 1))
                    check(uv_err < 2e-4 + 2e-6 * max(abs(v) for q in g['uv_bounds'][i] for v in q), f'{name}: UV {i + 1} differs ({uv_err})')
                stat_cache[gid] = face_ids

            face_ids = stat_cache[gid]
            mat, by_id = assignments(old_mats[oid], g, materials, multi_cache, face_ids)
            by_material = collections.Counter()
            for k, count in face_ids.items():
                by_material[by_id[k]] += count
            check(dict(by_material) == g['triangles_by_material'], f'{name}: Material ID mismatch {dict(by_material)} != {g["triangles_by_material"]}')
            n.material = mat
            rt.setUserProp(n, 'BCB_Geometry', gid)
            # Recreate non-destructive TurboSmooth modifier when Blender exported a clean SubD quad cage
            subd = r.get('subsurf')
            if subd and (int(subd.get('levels', 0)) > 0 or int(subd.get('render_levels', 0)) > 0):
                lvl = int(subd.get('levels', 2))
                rlvl = int(subd.get('render_levels', lvl))
                ts = rt.TurboSmooth()
                ts.iterations = max(0, lvl)
                ts.useRenderIterations = (rlvl != lvl)
                ts.renderIterations = max(0, rlvl)
                ts.isolineDisplay = True
                rt.addModifier(n, ts)
                report['turbosmooth_objects'] += 1
                node_report['turbosmooth'] = {'iterations': lvl, 'render_iterations': rlvl}
            node_report.update(
                triangles=g['triangles'],
                triangles_by_material=dict(by_material),
                uv_channels=len(g['uv']),
                bounds_error_mm=round(err, 4),
            )
            report['triangles'] += g['triangles']

        primary_mtl = None
        if collapse_single and mesh_nodes:
            master_node, unified_mtl = collapse_to_single_editable_poly(
                mesh_nodes, new_nodes(), data['asset'], materials
            )
            if master_node is not None:
                mesh_nodes = [master_node]
                primary_mtl = unified_mtl
                report['collapsed_single_poly'] = True
                report['collapsed_object_name'] = str(master_node.name)
                report['collapsed_base_faces'] = int(master_node.baseObject.GetNumFaces())
                report['collapsed_material'] = str(unified_mtl.name) if unified_mtl is not None else None
        else:
            report['collapsed_single_poly'] = False

        populate_material_editor(materials, multi_cache, primary_mtl=primary_mtl)

        report['unique_meshes'] = len(masters)
        report['instances'] = len(old_mats) - len(masters)
        report['max_notes'] = sorted(sh.notes)
        report['notes'].extend({'kind': 'APPROX', 'message': text} for text in report['max_notes'])

        studio_info = None
        if setup_studio and mesh_nodes:
            studio_info = setup_hdri_studio(
                mesh_nodes, width=width, height=height, passes=passes, exposure_ev=exposure_ev, bg_mode=bg_mode
            )
            report['hdri'] = studio_info['hdri']
            report['bg_mode'] = bg_mode
            report['model_size_mm'] = [round(v, 2) for v in studio_info['size_mm']]
            report['camera'] = str(studio_info['camera'].name)
            report['render_resolution'] = [int(width), int(height)]
            report['render_passes'] = int(passes)

        report['status'] = 'OK'
        return report, studio_info, root
    except Exception:
        for obj in reversed(new_nodes()):
            if rt.isValidNode(obj):
                rt.delete(obj)
        raise
    finally:
        if selection:
            rt.select(selection)
        else:
            rt.clearSelection()


def main():
    path = os.environ.get('BCB_MANIFEST', '').strip()
    interactive = not path
    if interactive:
        path = rt.getOpenFileName(
            caption='Corona Legacy Bridge v2 — открыть materials.json',
            types='Corona Bridge (materials.json)|materials.json|JSON (*.json)|*.json|',
        )
        if not path:
            return

    overwrite = os.environ.get('BCB_OVERWRITE', '0').strip() in ('1', 'true', 'TRUE', 'yes', 'YES')
    no_studio = os.environ.get('BCB_NO_STUDIO', '0').strip() in ('1', 'true', 'TRUE', 'yes', 'YES')
    no_render = os.environ.get('BCB_NO_RENDER', '0').strip() in ('1', 'true', 'TRUE', 'yes', 'YES')
    collapse_single = os.environ.get('BCB_COLLAPSE_SINGLE', '1').strip() not in ('0', 'false', 'FALSE', 'no', 'NO')
    passes = int(os.environ.get('BCB_PASSES', '16'))
    width = int(os.environ.get('BCB_WIDTH', '1200'))
    height = int(os.environ.get('BCB_HEIGHT', '1200'))
    exposure_ev = float(os.environ.get('BCB_EXPOSURE', '0.35'))
    bg_mode = os.environ.get('BCB_BG_MODE', 'DARK').strip().upper()

    class_overrides = {}
    raw_ov = os.environ.get('BCB_CLASS_OVERRIDES', '').strip()
    if raw_ov:
        try:
            class_overrides = json.loads(raw_ov)
        except Exception:
            pass

    out_max = os.environ.get('BCB_SAVE_AS', '').strip() if not interactive else ''
    out_preview = os.environ.get('BCB_PREVIEW', '').strip() if not interactive else ''
    out_report = os.environ.get('BCB_REPORT', '').strip() if not interactive else ''

    if out_max and Path(out_max).exists() and not overwrite:
        raise FileExistsError('Файл .max уже существует (задайте BCB_OVERWRITE=1): ' + out_max)

    try:
        if not interactive:
            rt.resetMaxFile(rt.Name('noPrompt'))
            try:
                rt.units.DisplayType = rt.Name('Metric')
                rt.units.MetricType = rt.Name('Millimeters')
            except Exception:
                pass

        report, studio_info, root = import_package(
            path,
            setup_studio=(not interactive and not no_studio),
            width=width,
            height=height,
            passes=passes,
            exposure_ev=exposure_ev,
            bg_mode=bg_mode,
            class_overrides=class_overrides,
            collapse_single=collapse_single,
        )

        if out_max:
            max_path = Path(out_max).resolve()
            max_path.parent.mkdir(parents=True, exist_ok=True)
            check(rt.saveMaxFile(str(max_path), quiet=True), 'Save failed: ' + str(max_path))
            report['max_file'] = str(max_path)

        if not interactive and not no_render and studio_info is not None:
            if not out_preview:
                base_dir = Path(out_max).resolve().parent if out_max else root
                stem_name = Path(out_max).stem if out_max else report['asset']
                out_preview = str(base_dir / (stem_name + '_preview.png'))
            preview_path = Path(out_preview).resolve()
            preview_path.parent.mkdir(parents=True, exist_ok=True)
            t0 = time.time()
            print(f'RENDERING: {preview_path} ({width}x{height}, {passes} passes)...', flush=True)
            rt.render(
                camera=studio_info['camera'],
                outputwidth=width,
                outputheight=height,
                outputfile=str(preview_path),
                vfb=False,
            )
            dt = round(time.time() - t0, 2)
            check(preview_path.is_file() and preview_path.stat().st_size > 0, 'Render output missing: ' + str(preview_path))
            report['preview'] = str(preview_path)
            report['render_seconds'] = dt
            print(f'RENDERED: {preview_path} in {dt}s', flush=True)

        append_corona_guide(root, report)

        if out_report:
            Path(out_report).write_text(json.dumps(report, ensure_ascii=False, indent=2), 'utf8')

        review = sum(n['kind'] == 'REVIEW' for n in report['notes'])
        log_text = (
            f"SUMMARY: {report['asset']} | passport={report.get('passport') or 'AUTO'} | "
            f"objects={len(report['objects'])} | materials={report['materials']} | maps={report['files']} | "
            f"tris={report['triangles']:,} | lights={report['lights']} | max_bounds_err={report['max_bounds_error_mm']:.4f}mm"
        )
        if report.get('max_file'):
            log_text += f"\nMAX_SCENE: {report['max_file']}"
        if report.get('preview'):
            log_text += f"\nPREVIEW: {report['preview']} ({report.get('render_seconds', 0)}s)"
        if review:
            log_text += f"\nREVIEW_NOTES: {review} (see materials.md)"
        print(log_text, flush=True)
        if interactive:
            rt.messageBox(log_text, title='Corona Legacy Bridge v2')
    except Exception as e:
        if interactive:
            rt.messageBox(str(e), title='Corona Legacy Bridge v2 — ошибка')
        raise


if __name__ == '__main__':
    main()
