"""Auto-setup 5 catalog & close-up Corona cameras for 3DDD batch rendering.

Run inside 3dsmaxbatch.exe with environment variables:
  FA_INPUT_MAX   - source .max file (e.g. *_CoronaLegacy.max)
  FA_OUTPUT_MAX  - output .max file with 5 numbered cameras (e.g. work/render_scene/<Asset>.max)
  FA_REPORT_JSON - optional path to save camera setup JSON report
  FA_RENDER_SIZE - square preview size in px (default: 1600)
"""
import json
import math
import os
import sys
from pathlib import Path

from pymxs import runtime as rt


def log(msg):
    print(f"[FA-CAM] {msg}", flush=True)


def collect_model_geometry():
    nodes = []
    for n in rt.geometry:
        if not rt.isValidNode(n):
            continue
        if n.isHidden or not n.renderable:
            continue
        cls_name = str(rt.classOf(n.baseObject))
        if cls_name == "Targetobject":
            continue
        nodes.append(n)
    return nodes


def remove_existing_cameras():
    removed = 0
    to_delete = []
    for obj in list(rt.objects):
        if not rt.isValidNode(obj):
            continue
        if rt.superClassOf(obj) == rt.camera:
            to_delete.append(obj)
            tgt = getattr(obj, "target", None)
            if tgt is not None and rt.isValidNode(tgt):
                to_delete.append(tgt)
    seen = set()
    for obj in to_delete:
        h = int(rt.getHandleByAnim(obj))
        if h in seen:
            continue
        seen.add(h)
        try:
            rt.delete(obj)
            removed += 1
        except Exception:
            pass
    # Also clean up empty BCB_Studio layer if present
    try:
        layer = rt.LayerManager.getLayerFromName("BCB_Studio")
        if layer is not None:
            rt.LayerManager.deleteLayerByName("BCB_Studio")
    except Exception:
        pass
    return removed


def compute_bounds(nodes):
    bmin = [1e30, 1e30, 1e30]
    bmax = [-1e30, -1e30, -1e30]
    for n in nodes:
        lo, hi = rt.nodeGetBoundingBox(n, rt.Matrix3(1))
        for i in range(3):
            bmin[i] = min(bmin[i], float(lo[i]))
            bmax[i] = max(bmax[i], float(hi[i]))
    return bmin, bmax


def camera_basis(az_deg, el_deg):
    """Direction FROM target TO camera (cam_dir) and orthonormal camera axes (right, up, forward)."""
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
    return (cam_dir_x, cam_dir_y, cam_dir_z), (rx, ry, rz), (ux, uy, uz), (fx, fy, fz)


def fit_distance_for_box(bmin, bmax, target, az_deg, el_deg, focal_mm, fill_ratio, sensor_w=36.0):
    """Compute exact camera distance so all 8 corners of [bmin, bmax] fit inside fill_ratio of a square frame."""
    cam_dir, (rx, ry, rz), (ux, uy, uz), (fx, fy, fz) = camera_basis(az_deg, el_deg)
    tx, ty, tz = target
    tan_h = (sensor_w * 0.5) / focal_mm
    tan_v = tan_h  # square frame 1:1

    corners = [
        (x - tx, y - ty, z - tz)
        for x in (bmin[0], bmax[0])
        for y in (bmin[1], bmax[1])
        for z in (bmin[2], bmax[2])
    ]

    dist = 0.0
    front_extent = 0.0
    for px, py, pz in corners:
        proj_r = abs(px * rx + py * ry + pz * rz)
        proj_u = abs(px * ux + py * uy + pz * uz)
        proj_f = px * fx + py * fy + pz * fz
        # Nearest corner to camera has most negative proj_f (along cam_dir)
        front_extent = max(front_extent, -proj_f)
        d_h = proj_r / max(1e-6, tan_h * fill_ratio) - proj_f
        d_v = proj_u / max(1e-6, tan_v * fill_ratio) - proj_f
        dist = max(dist, d_h, d_v)

    diag = math.sqrt(
        (bmax[0] - bmin[0]) ** 2 + (bmax[1] - bmin[1]) ** 2 + (bmax[2] - bmin[2]) ** 2
    )
    # Never place camera inside or too close to bounding box
    min_safe = front_extent + max(diag * 0.25, 50.0)
    return max(dist, min_safe), cam_dir


def create_corona_cam(name, cam_pos, tgt_pos, focal_mm, layer, sensor_w=36.0):
    cam = rt.CoronaCam()
    cam.name = name
    cam.targeted = True
    cam.pos = rt.Point3(float(cam_pos[0]), float(cam_pos[1]), float(cam_pos[2]))
    cam.target.name = name + ".Target"
    cam.target.pos = rt.Point3(float(tgt_pos[0]), float(tgt_pos[1]), float(tgt_pos[2]))
    cam.focalLength = float(focal_mm)
    cam.sensorWidth = float(sensor_w)

    # Ensure clean catalog output: no DOF, no camera env overrides, parallel verticals (2-point perspective)
    for prop, val in (
        ("enableDof", False),
        ("directOverride", False),
        ("enviroOverride", False),
        ("reflectOverride", False),
        ("refractOverride", False),
        ("autoVerticalTilt", True),
    ):
        if rt.isProperty(cam, prop):
            try:
                setattr(cam, prop, val)
            except Exception:
                pass

    if layer is not None:
        layer.addNode(cam)
        layer.addNode(cam.target)
    return cam


def build_five_cameras(bmin, bmax, layer):
    dx = max(1.0, bmax[0] - bmin[0])
    dy = max(1.0, bmax[1] - bmin[1])
    dz = max(1.0, bmax[2] - bmin[2])
    cx = 0.5 * (bmin[0] + bmax[0])
    cy = 0.5 * (bmin[1] + bmax[1])
    cz = 0.5 * (bmin[2] + bmax[2])

    horiz = max(dx, dy)
    height_ratio = dz / horiz

    # Adaptive catalog elevation depending on silhouette proportions
    if height_ratio > 1.35:
        el_main = 10.0  # tall floor lamp, pendant, vase, bookcase
    elif height_ratio < 0.42:
        el_main = 30.0  # low coffee table, tray, rug, flat decor
    else:
        el_main = 17.0  # chairs, armchairs, tables, standard decor

    # Sub-boxes for upper & lower close-up framing (~48% of object size, guaranteed outside bbox)
    def sub_box(center, frac_xy, frac_z):
        hx = 0.5 * dx * frac_xy
        hy = 0.5 * dy * frac_xy
        hz = 0.5 * dz * frac_z
        return (
            [center[0] - hx, center[1] - hy, center[2] - hz],
            [center[0] + hx, center[1] + hy, center[2] + hz],
        )

    upper_tgt = (cx, cy, bmin[2] + dz * (0.68 if height_ratio >= 0.45 else 0.55))
    lower_tgt = (cx, cy, bmin[2] + dz * (0.30 if height_ratio >= 0.45 else 0.42))
    upper_min, upper_max = sub_box(upper_tgt, 0.55, 0.48)
    lower_min, lower_max = sub_box(lower_tgt, 0.55, 0.48)

    specs = [
        {
            "name": "01_Main",
            "role": "general_3q_wire_uv",
            "az": -28.0,
            "el": el_main,
            "focal": 60.0,
            "fill": 0.82,
            "target": (cx, cy, cz),
            "fit_box": (bmin, bmax),
            "is_closeup": False,
        },
        {
            "name": "02_Front_Alt",
            "role": "general_alt_angle",
            "az": 32.0,
            "el": max(8.0, el_main * 0.85),
            "focal": 60.0,
            "fill": 0.82,
            "target": (cx, cy, cz),
            "fit_box": (bmin, bmax),
            "is_closeup": False,
        },
        {
            "name": "03_Back_3Q",
            "role": "general_back_3q",
            "az": 148.0,
            "el": min(38.0, el_main + 4.0),
            "focal": 60.0,
            "fill": 0.82,
            "target": (cx, cy, cz),
            "fit_box": (bmin, bmax),
            "is_closeup": False,
        },
        {
            "name": "04_Detail_Upper",
            "role": "closeup_upper",
            "az": -18.0,
            "el": max(9.0, el_main * 0.78),
            "focal": 85.0,
            "fill": 0.86,
            "target": upper_tgt,
            "fit_box": (upper_min, upper_max),
            "is_closeup": True,
        },
        {
            "name": "05_Detail_Lower",
            "role": "closeup_lower",
            "az": 42.0,
            "el": min(32.0, max(12.0, el_main * 0.95)),
            "focal": 85.0,
            "fill": 0.86,
            "target": lower_tgt,
            "fit_box": (lower_min, lower_max),
            "is_closeup": True,
        },
    ]

    created = []
    first_cam = None
    for sp in specs:
        fmin, fmax = sp["fit_box"]
        tgt = sp["target"]
        dist, cam_dir = fit_distance_for_box(
            fmin, fmax, tgt, sp["az"], sp["el"], sp["focal"], sp["fill"]
        )
        # For close-ups, also enforce safety clearance against the FULL object bbox
        if sp["is_closeup"]:
            _, _, _, (fx, fy, fz) = camera_basis(sp["az"], sp["el"])
            full_corners = [
                (x - tgt[0], y - tgt[1], z - tgt[2])
                for x in (bmin[0], bmax[0])
                for y in (bmin[1], bmax[1])
                for z in (bmin[2], bmax[2])
            ]
            nearest = max(-(px * fx + py * fy + pz * fz) for px, py, pz in full_corners)
            diag = math.sqrt(dx * dx + dy * dy + dz * dz)
            dist = max(dist, nearest + max(diag * 0.35, 80.0))

        pos = (
            tgt[0] + cam_dir[0] * dist,
            tgt[1] + cam_dir[1] * dist,
            tgt[2] + cam_dir[2] * dist,
        )
        cam = create_corona_cam(sp["name"], pos, tgt, sp["focal"], layer)
        if first_cam is None:
            first_cam = cam
        created.append(
            {
                "name": sp["name"],
                "role": sp["role"],
                "azimuth_deg": sp["az"],
                "elevation_deg": round(sp["el"], 2),
                "focal_mm": sp["focal"],
                "distance_mm": round(dist, 2),
                "position_mm": [round(v, 2) for v in pos],
                "target_mm": [round(v, 2) for v in tgt],
            }
        )
        log(f"Created {sp['name']} ({sp['role']}) az={sp['az']} el={sp['el']:.1f} f={sp['focal']} dist={dist:.1f}mm")

    if first_cam is not None:
        try:
            rt.viewport.setCamera(first_cam)
        except Exception:
            pass
    return created


def main():
    in_max = os.environ.get("FA_INPUT_MAX", "").strip()
    out_max = os.environ.get("FA_OUTPUT_MAX", "").strip()
    report_path = os.environ.get("FA_REPORT_JSON", "").strip()
    render_size = int(os.environ.get("FA_RENDER_SIZE", "1600"))

    if not in_max or not Path(in_max).is_file():
        raise RuntimeError(f"FA_INPUT_MAX not found: {in_max}")
    if not out_max:
        raise RuntimeError("FA_OUTPUT_MAX is required")

    log(f"Loading scene: {in_max}")
    ok = rt.loadMaxFile(str(Path(in_max).resolve()), quiet=True, useFileUnits=True, allowPrompts=False)
    if not ok:
        raise RuntimeError(f"Failed to load .max scene: {in_max}")

    removed = remove_existing_cameras()
    log(f"Removed old camera nodes: {removed}")

    geom = collect_model_geometry()
    if not geom:
        raise RuntimeError("No renderable model geometry found in scene")

    bmin, bmax = compute_bounds(geom)
    size_mm = [round(bmax[i] - bmin[i], 2) for i in range(3)]
    log(f"Model geometry count={len(geom)}, size_mm={size_mm}")

    layer = rt.LayerManager.getLayerFromName("Auto_Cameras")
    if layer is None:
        layer = rt.LayerManager.newLayerFromName("Auto_Cameras")

    cameras = build_five_cameras(bmin, bmax, layer)

    rt.renderWidth = render_size
    rt.renderHeight = render_size
    rt.renderPixelAspect = 1.0

    out_path = Path(out_max).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not rt.saveMaxFile(str(out_path), quiet=True):
        raise RuntimeError(f"Failed to save render scene: {out_path}")
    log(f"Saved render scene with 5 cameras: {out_path}")

    report = {
        "status": "OK",
        "input_max": str(Path(in_max).resolve()),
        "output_max": str(out_path),
        "geometry_count": len(geom),
        "bounds_mm": [[round(v, 2) for v in bmin], [round(v, 2) for v in bmax]],
        "size_mm": size_mm,
        "render_size": render_size,
        "cameras": cameras,
    }
    if report_path:
        rp = Path(report_path).resolve()
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log(f"ERROR: {exc}")
        sys.exit(1)
