"""
3DDD Tile Factory — Shared Substance 3D Designer (.sbs) Builder Library
=======================================================================
Fast, zero-research procedural builder for Substance Designer (.sbs format 1.1.0.202502)
tailored for 3ds Max 2024 + CoronaLegacyMtl (6 maps @ 2K: BaseColor_Neutral, Glossiness,
Normal_DX, Height 16-bit, Mask_Tile, AO).

Usage from any tile project script:
    from sbs_tile_lib import UidGen, FuncGraph, TileSBSBuilder, compile_and_render_2k
"""

import os
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

SD_DIR = Path(r"C:\Program Files\Adobe\Adobe Substance 3D Designer")
SBSCOOKER = SD_DIR / "sbscooker.exe"
SBSRENDER = SD_DIR / "sbsrender.exe"

# Compatible with older Substance Player / viewers as well as SD 16.1
SBS_FORMAT_VERSION = "1.1.0.202502"


class UidGen:
    def __init__(self, start: int = 1000000100):
        self._cur = start

    def next(self) -> str:
        val = self._cur
        self._cur += 1
        return str(val)


class FuncGraph:
    """Builds Substance Designer dynamicValue / PixelProcessor function XML."""

    def __init__(self, uid_gen: UidGen):
        self.uid = uid_gen
        self.nodes = []
        self._x = 0

    def _add(self, func: str, ftype: int, conns=None, func_data=None) -> str:
        u = self.uid.next()
        self._x += 120
        el = ET.Element("paramNode")
        ET.SubElement(el, "uid", v=u)
        if conns:
            c_el = ET.SubElement(el, "connections")
            for ident, ref in conns.items():
                ce = ET.SubElement(c_el, "connection")
                ET.SubElement(ce, "identifier", v=ident)
                ET.SubElement(ce, "connRef", v=ref)
        gl = ET.SubElement(el, "GUILayout")
        ET.SubElement(gl, "gpos", v=f"{self._x} 0 0")
        ET.SubElement(el, "function", v=func)
        ET.SubElement(el, "type", v=str(ftype))
        if func_data is not None:
            fds = ET.SubElement(el, "funcDatas")
            fd = ET.SubElement(fds, "funcData")
            ET.SubElement(fd, "name", v=func)
            cv = ET.SubElement(fd, "constantValue")
            tag, val = func_data
            ET.SubElement(cv, tag, v=str(val))
        self.nodes.append(el)
        return u

    # Constants
    def f1(self, v: float) -> str:
        return self._add("const_float1", 256, func_data=("constantValueFloat1", f"{v:.6g}"))

    def f2(self, x: float, y: float) -> str:
        return self._add("const_float2", 512, func_data=("constantValueFloat2", f"{x:.6g} {y:.6g}"))

    def f4(self, r: float, g: float, b: float, a: float = 1.0) -> str:
        return self._add("const_float4", 2048, func_data=("constantValueFloat4", f"{r:.6g} {g:.6g} {b:.6g} {a:.6g}"))

    def i1(self, v: int) -> str:
        return self._add("const_int1", 16, func_data=("constantValueInt1", str(v)))

    # Getters
    def get_f1(self, name: str) -> str:
        return self._add("get_float1", 256, func_data=("constantValueString", name))

    def get_f2(self, name: str) -> str:
        return self._add("get_float2", 512, func_data=("constantValueString", name))

    def get_f4(self, name: str) -> str:
        return self._add("get_float4", 2048, func_data=("constantValueString", name))

    def get_i1(self, name: str) -> str:
        return self._add("get_integer1", 16, func_data=("constantValueString", name))

    def get_bool(self, name: str) -> str:
        return self._add("get_bool", 4, func_data=("constantValueString", name))

    def pos(self) -> str:
        return self.get_f2("$pos")

    # Swizzles & vectors
    def swz1(self, vec: str, idx: int = 0) -> str:
        if idx == 0:
            return self._add("swizzle1", 256, {"vector": vec})
        return self._add("swizzle1", 256, {"vector": vec}, func_data=("constantValueInt1", str(idx)))

    def vec2(self, x: str, y: str) -> str:
        return self._add("vector2", 512, {"componentsin": x, "componentslast": y})

    def vec3(self, xy: str, z: str) -> str:
        return self._add("vector3", 1024, {"componentsin": xy, "componentslast": z})

    def vec4_from_f1(self, r: str, g: str, b: str, a: str) -> str:
        rg = self.vec2(r, g)
        rgb = self.vec3(rg, b)
        return self._add("vector4", 2048, {"componentsin": rgb, "componentslast": a})

    # Arithmetic
    def add(self, a: str, b: str, tp: int = 256) -> str:
        return self._add("add", tp, {"a": a, "b": b})

    def sub(self, a: str, b: str, tp: int = 256) -> str:
        return self._add("sub", tp, {"a": a, "b": b})

    def mul(self, a: str, b: str, tp: int = 256) -> str:
        return self._add("mul", tp, {"a": a, "b": b})

    def div(self, a: str, b: str, tp: int = 256) -> str:
        return self._add("div", tp, {"a": a, "b": b})

    def mulscalar(self, vec: str, s: str, tp: int = 2048) -> str:
        return self._add("mulscalar", tp, {"a": vec, "scalar": s})

    def mod(self, a: str, b: str, tp: int = 256) -> str:
        return self._add("mod", tp, {"a": a, "b": b})

    def floor(self, a: str, tp: int = 256) -> str:
        return self._add("floor", tp, {"a": a})

    def abs(self, a: str, tp: int = 256) -> str:
        return self._add("abs", tp, {"a": a})

    def sqrt(self, a: str) -> str:
        return self._add("sqrt", 256, {"a": a})

    def sin(self, a: str) -> str:
        return self._add("sin", 256, {"a": a})

    def cos(self, a: str) -> str:
        return self._add("cos", 256, {"a": a})

    def pow(self, a: str, b: str) -> str:
        return self._add("pow", 256, {"a": a, "b": b})

    def min(self, a: str, b: str) -> str:
        return self._add("min", 256, {"a": a, "b": b})

    def max(self, a: str, b: str) -> str:
        return self._add("max", 256, {"a": a, "b": b})

    def lerp(self, a: str, b: str, x: str, tp: int = 256) -> str:
        return self._add("lerp", tp, {"a": a, "b": b, "x": x})

    def tofloat(self, a: str) -> str:
        return self._add("tofloat", 256, {"value": a})

    # Conditionals
    def eq(self, a: str, b: str) -> str:
        return self._add("eq", 4, {"a": a, "b": b})

    def gt(self, a: str, b: str) -> str:
        return self._add("gt", 4, {"a": a, "b": b})

    def lt(self, a: str, b: str) -> str:
        return self._add("lr", 4, {"a": a, "b": b})

    def ifelse(self, cond: str, if_v: str, else_v: str, tp: int = 256) -> str:
        return self._add("ifelse", tp, {"condition": cond, "ifpath": if_v, "elsepath": else_v})

    # Samplers
    def sample_lum(self, pos: str, inp_idx: int = 0) -> str:
        if inp_idx == 0:
            return self._add("samplelum", 256, {"pos": pos})
        return self._add("samplelum", 256, {"pos": pos}, func_data=("constantValueInt2", f"{inp_idx} 0"))

    def sample_col(self, pos: str, inp_idx: int = 0) -> str:
        if inp_idx == 0:
            return self._add("samplecol", 2048, {"pos": pos})
        return self._add("samplecol", 2048, {"pos": pos}, func_data=("constantValueInt2", f"{inp_idx} 0"))

    # Math helpers
    def clamp01(self, x: str) -> str:
        return self.min(self.max(x, self.f1(0.0)), self.f1(1.0))

    def smoothstep(self, edge0: str, edge1: str, x: str) -> str:
        denom = self.max(self.sub(edge1, edge0), self.f1(1e-5))
        t = self.clamp01(self.div(self.sub(x, edge0), denom))
        t2 = self.mul(t, t)
        return self.mul(t2, self.sub(self.f1(3.0), self.mul(self.f1(2.0), t)))

    def fract(self, x: str) -> str:
        return self.sub(x, self.floor(x))

    def hash21(self, ix: str, iy: str, seed: str) -> str:
        a = self.add(self.mul(ix, self.f1(127.1)), self.mul(iy, self.f1(311.7)))
        b = self.add(a, self.mul(seed, self.f1(74.7)))
        return self.fract(self.mul(self.sin(b), self.f1(43758.5453)))

    def build_dynamic_value(self, root_uid: str) -> ET.Element:
        dv = ET.Element("dynamicValue")
        ET.SubElement(dv, "rootnode", v=root_uid)
        pns = ET.SubElement(dv, "paramNodes")
        for n in self.nodes:
            pns.append(n)
        return dv


def make_param_input(uid_gen: UidGen, ident: str, label: str, ptype: int, default_val, widget: str,
                     options: dict, group: str = "", desc: str = "") -> ET.Element:
    pi = ET.Element("paraminput")
    ET.SubElement(pi, "identifier", v=ident)
    ET.SubElement(pi, "uid", v=uid_gen.next())
    attrs = ET.SubElement(pi, "attributes")
    ET.SubElement(attrs, "label", v=label)
    if desc:
        ET.SubElement(attrs, "description", v=desc)
    if group:
        ET.SubElement(attrs, "group", v=group)
    ET.SubElement(pi, "type", v=str(ptype))
    dv = ET.SubElement(pi, "defaultValue")
    if ptype == 16:
        ET.SubElement(dv, "constantValueInt1", v=str(int(default_val)))
    elif ptype == 256:
        ET.SubElement(dv, "constantValueFloat1", v=f"{float(default_val):.6g}")
    elif ptype == 2048:
        ET.SubElement(dv, "constantValueFloat4", v=" ".join(f"{float(c):.6g}" for c in default_val))
    elif ptype == 4:
        ET.SubElement(dv, "constantValueBool", v="1" if default_val else "0")

    dw = ET.SubElement(pi, "defaultWidget")
    ET.SubElement(dw, "name", v=widget)
    opts = ET.SubElement(dw, "options")
    for k, v in options.items():
        o = ET.SubElement(opts, "option")
        ET.SubElement(o, "name", v=k)
        ET.SubElement(o, "value", v=str(v))
    return pi


def make_pixelprocessor(uid_gen: UidGen, fg: FuncGraph, root_uid: str,
                        is_color: bool, is_16bit: bool, inputs: dict, gpos=(0, 0)):
    node_uid = uid_gen.next()
    out_uid = uid_gen.next()
    cn = ET.Element("compNode")
    ET.SubElement(cn, "uid", v=node_uid)
    if inputs:
        conns = ET.SubElement(cn, "connections")
        for ident, (ref_node, ref_out) in inputs.items():
            c = ET.SubElement(conns, "connection")
            ET.SubElement(c, "identifier", v=ident)
            ET.SubElement(c, "connRef", v=ref_node)
            if ref_out:
                ET.SubElement(c, "connRefOutput", v=ref_out)
    gl = ET.SubElement(cn, "GUILayout")
    ET.SubElement(gl, "gpos", v=f"{gpos[0]} {gpos[1]} 0")
    outs = ET.SubElement(cn, "compOutputs")
    co = ET.SubElement(outs, "compOutput")
    ET.SubElement(co, "uid", v=out_uid)
    ET.SubElement(co, "comptype", v="1" if is_color else "2")

    impl = ET.SubElement(cn, "compImplementation")
    flt = ET.SubElement(impl, "compFilter")
    ET.SubElement(flt, "filter", v="pixelprocessor")
    params = ET.SubElement(flt, "parameters")

    p_cs = ET.SubElement(params, "parameter")
    ET.SubElement(p_cs, "name", v="colorswitch")
    ET.SubElement(p_cs, "relativeTo", v="0")
    ET.SubElement(ET.SubElement(p_cs, "paramValue"), "constantValueBool", v="1" if is_color else "0")

    if is_16bit:
        p_fmt = ET.SubElement(params, "parameter")
        ET.SubElement(p_fmt, "name", v="format")
        ET.SubElement(p_fmt, "relativeTo", v="0")
        ET.SubElement(ET.SubElement(p_fmt, "paramValue"), "constantValueInt32", v="1")

    p_pp = ET.SubElement(params, "parameter")
    ET.SubElement(p_pp, "name", v="perpixel")
    ET.SubElement(p_pp, "relativeTo", v="0")
    ET.SubElement(p_pp, "paramValue").append(fg.build_dynamic_value(root_uid))
    return cn, node_uid, out_uid


def make_comp_instance(uid_gen: UidGen, dep_uid: str, graph_id: str, out_comptype: int,
                       out_identifier: str, inputs: dict, params_dict: dict, gpos=(0, 0)):
    """NOTE: Always writes <outputBridgings> so cooked SBSAR outputs are non-black."""
    node_uid = uid_gen.next()
    out_uid = uid_gen.next()
    cn = ET.Element("compNode")
    ET.SubElement(cn, "uid", v=node_uid)
    if inputs:
        conns = ET.SubElement(cn, "connections")
        for ident, (ref_node, ref_out) in inputs.items():
            c = ET.SubElement(conns, "connection")
            ET.SubElement(c, "identifier", v=ident)
            ET.SubElement(c, "connRef", v=ref_node)
            if ref_out:
                ET.SubElement(c, "connRefOutput", v=ref_out)
    gl = ET.SubElement(cn, "GUILayout")
    ET.SubElement(gl, "gpos", v=f"{gpos[0]} {gpos[1]} 0")
    outs = ET.SubElement(cn, "compOutputs")
    co = ET.SubElement(outs, "compOutput")
    ET.SubElement(co, "uid", v=out_uid)
    ET.SubElement(co, "comptype", v=str(out_comptype))

    impl = ET.SubElement(cn, "compImplementation")
    ci = ET.SubElement(impl, "compInstance")
    ET.SubElement(ci, "path", v=f"pkg:///{graph_id}?dependency={dep_uid}")
    if params_dict:
        params = ET.SubElement(ci, "parameters")
        for pname, (ptype, val) in params_dict.items():
            p = ET.SubElement(params, "parameter")
            ET.SubElement(p, "name", v=pname)
            ET.SubElement(p, "relativeTo", v="0")
            pv = ET.SubElement(p, "paramValue")
            if ptype == "int":
                ET.SubElement(pv, "constantValueInt1", v=str(val))
            elif ptype == "float":
                ET.SubElement(pv, "constantValueFloat1", v=f"{float(val):.6g}")
            elif ptype == "bool":
                ET.SubElement(pv, "constantValueBool", v="1" if val else "0")
            elif ptype == "dynamic":
                pv.append(val)
    obs = ET.SubElement(ci, "outputBridgings")
    ob = ET.SubElement(obs, "outputBridging")
    ET.SubElement(ob, "uid", v=out_uid)
    ET.SubElement(ob, "identifier", v=out_identifier)
    return cn, node_uid, out_uid


def make_normal_node(uid_gen: UidGen, src_node: str, src_out: str,
                     intensity_param: str, is_opengl: bool = False, gpos=(0, 0)):
    node_uid = uid_gen.next()
    out_uid = uid_gen.next()
    cn = ET.Element("compNode")
    ET.SubElement(cn, "uid", v=node_uid)
    conns = ET.SubElement(cn, "connections")
    c = ET.SubElement(conns, "connection")
    ET.SubElement(c, "identifier", v="input1")
    ET.SubElement(c, "connRef", v=src_node)
    ET.SubElement(c, "connRefOutput", v=src_out)
    gl = ET.SubElement(cn, "GUILayout")
    ET.SubElement(gl, "gpos", v=f"{gpos[0]} {gpos[1]} 0")
    outs = ET.SubElement(cn, "compOutputs")
    co = ET.SubElement(outs, "compOutput")
    ET.SubElement(co, "uid", v=out_uid)
    ET.SubElement(co, "comptype", v="1")

    impl = ET.SubElement(cn, "compImplementation")
    flt = ET.SubElement(impl, "compFilter")
    ET.SubElement(flt, "filter", v="normal")
    params = ET.SubElement(flt, "parameters")

    fg = FuncGraph(uid_gen)
    inten = fg.get_f1(intensity_param)
    p_int = ET.SubElement(params, "parameter")
    ET.SubElement(p_int, "name", v="intensity")
    ET.SubElement(p_int, "relativeTo", v="0")
    ET.SubElement(p_int, "paramValue").append(fg.build_dynamic_value(inten))

    p_inv = ET.SubElement(params, "parameter")
    ET.SubElement(p_inv, "name", v="inversedy")
    ET.SubElement(p_inv, "relativeTo", v="0")
    ET.SubElement(ET.SubElement(p_inv, "paramValue"), "constantValueBool", v="0" if is_opengl else "1")

    p_i2a = ET.SubElement(params, "parameter")
    ET.SubElement(p_i2a, "name", v="input2alpha")
    ET.SubElement(p_i2a, "relativeTo", v="0")
    ET.SubElement(ET.SubElement(p_i2a, "paramValue"), "constantValueBool", v="0")
    return cn, node_uid, out_uid


def cook_and_render_corona_maps(
    sbs_path: Path,
    asset_name: str,
    maps_dir: Path,
    size_exp: int = 11,
    extra_values: list | None = None,
) -> Path:
    """
    Cooks .sbs -> .sbsar (1s) and renders the 6 CoronaLegacyMtl maps in ONE sbsrender call
    using --engine d3d11 (avoids Vulkan save bug).
    size_exp: 10 = 1024, 11 = 2048 (default 2K), 12 = 4096.
    """
    sbs_path = Path(sbs_path)
    maps_dir = Path(maps_dir)
    maps_dir.mkdir(parents=True, exist_ok=True)
    sbsar_path = sbs_path.with_suffix(".sbsar")

    subprocess.run(
        [
            str(SBSCOOKER),
            "--inputs", str(sbs_path),
            "--output-path", str(sbs_path.parent),
            "--output-name", sbs_path.stem,
        ],
        check=True,
    )

    cmd = [
        str(SBSRENDER), "render",
        "--engine", "d3d11",
        "--inputs", str(sbsar_path),
        "--output-path", str(maps_dir),
        "--output-name", f"{asset_name}_{{outputNodeName}}",
        "--set-value", f"$outputsize@{size_exp},{size_exp}",
        "--no-report",
    ]
    if extra_values:
        for val in extra_values:
            cmd.extend(["--set-value", val])

    subprocess.run(cmd, check=True)

    # Normalize the 6 standard Corona map filenames and drop any extra outputs
    keep_map = {
        f"{asset_name}_basecolor.png":         f"{asset_name}_BaseColor_Neutral.png",
        f"{asset_name}_glossiness.png":        f"{asset_name}_Glossiness.png",
        f"{asset_name}_normal_dx.png":         f"{asset_name}_Normal_DX.png",
        f"{asset_name}_height.png":            f"{asset_name}_Height.png",
        f"{asset_name}_mask_tile.png":         f"{asset_name}_Mask_Tile.png",
        f"{asset_name}_ambient_occlusion.png": f"{asset_name}_AO.png",
    }
    for src_name, dst_name in keep_map.items():
        src = maps_dir / src_name
        dst = maps_dir / dst_name
        if src.is_file():
            if src_name.lower() == dst_name.lower():
                # Case-only rename on Windows: hop through temporary filename
                tmp = maps_dir / (dst_name + ".tmp_ren")
                src.rename(tmp)
                tmp.rename(dst)
            else:
                if dst.is_file():
                    dst.unlink()
                src.rename(dst)

    keep_set_low = {v.lower() for v in keep_map.values()}
    for p in maps_dir.glob(f"{asset_name}_*.png"):
        if p.name.lower() not in keep_set_low:
            p.unlink()

    return sbsar_path
