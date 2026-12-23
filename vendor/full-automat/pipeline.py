"""3DDD Full Automation Orchestrator (Steps 3 -> 6).

Connects existing production tools without modifying them:
  Step 3: Blend2Corona v2     (D:\\3DDD\\###BLEND-to-CORONA-MAX-v2\\blend_to_corona_v2.cmd)
  Step 4: PackModel 3DDD 4.0  (D:\\3DDD\\###УПАКОВЩИК\\PackModel 3DDD Model.ms via pm3_worker.ms)
  Step 5: Upload Card (RU)    (build_upload_card.py -> READY_3DDD\\3DDD_UPLOAD.txt)
  Step 6a: 5 Auto Cameras     (setup_cameras.py -> work\\render_scene\\<Asset>.max)
  Step 6b: Batch Render       (D:\\3DDD\\###ПОТОЧНЫЙРЕНТЕР\\RenderFolder.bat -> READY_3DDD\\renders\\)

Usage examples:
  python pipeline.py "D:\\3DDD\\WORK\\MyChair"
  python pipeline.py "D:\\3DDD\\WORK\\MyChair" --steps blend2corona
  python pipeline.py "D:\\3DDD\\WORK\\MyChair" --steps pack,card,cameras,render
  python pipeline.py "D:\\3DDD\\WORK\\MyChair" --steps card
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import build_upload_card  # noqa: E402

DEFAULT_BLEND2CORONA = Path(r"D:\3DDD\###BLEND-to-CORONA-MAX-v2\blend_to_corona_v2.cmd")
DEFAULT_PACKMODEL_MS = Path(r"D:\3DDD\###УПАКОВЩИК\PackModel 3DDD Model.ms")
DEFAULT_RENDER_BAT = Path(r"D:\3DDD\###ПОТОЧНЫЙРЕНТЕР\RenderFolder.bat")
SETUP_CAMERAS_PY = SCRIPT_DIR / "setup_cameras.py"

ALL_STEPS = ("blend2corona", "pack", "card", "cameras", "render")

TRANSLIT_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def sanitize_asset_name(raw: str) -> str:
    """Convert any string to a PackModel-safe ASCII name matching ^[A-Za-z0-9_&-]+$."""
    out = []
    for ch in (raw or "").strip():
        low = ch.lower()
        if low in TRANSLIT_MAP:
            tr = TRANSLIT_MAP[low]
            out.append(tr.capitalize() if ch.isupper() and tr else tr)
        elif re.match(r"[A-Za-z0-9_&-]", ch):
            out.append(ch)
        else:
            out.append("_")
    cleaned = re.sub(r"_+", "_", "".join(out)).strip("_-")
    if not cleaned:
        cleaned = "Model_" + datetime.now().strftime("%Y%m%d_%H%M")
    return cleaned[:64]


def find_3dsmax_dir() -> Path:
    env_batch = os.environ.get("MAXBATCH_EXE", "").strip()
    if env_batch and Path(env_batch).is_file():
        return Path(env_batch).resolve().parent
    autodesk = Path(r"C:\Program Files\Autodesk")
    if autodesk.is_dir():
        candidates = sorted(
            [p for p in autodesk.glob("3ds Max*") if (p / "3dsmaxbatch.exe").is_file()],
            key=lambda p: p.name,
            reverse=True,
        )
        if candidates:
            return candidates[0]
    raise FileNotFoundError("3dsmaxbatch.exe not found in C:\\Program Files\\Autodesk\\3ds Max*")


class PipelineLogger:
    def __init__(self, log_path: Path):
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def info(self, msg: str):
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{stamp}] {msg}"
        print(line, flush=True)
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


def run_cmd(cmd, cwd: Path, env: dict, logger: PipelineLogger, label: str):
    logger.info(f"RUN [{label}]: {' '.join(str(c) for c in cmd)}")
    t0 = time.time()
    proc = subprocess.Popen(
        [str(c) for c in cmd],
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    tail = []
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.replace("\x00", "").rstrip("\r\n")
        if line:
            tail.append(line)
            if len(tail) > 60:
                tail.pop(0)
            logger.info(f"  | {line}")
    rc = proc.wait()
    dt = round(time.time() - t0, 2)
    logger.info(f"DONE [{label}] exit={rc} in {dt}s")
    if rc != 0:
        raise RuntimeError(
            f"Step '{label}' failed with exit code {rc}.\nLast output:\n" + "\n".join(tail[-20:])
        )
    return dt


def find_meta_path(project_dir: Path) -> Path | None:
    for cand in (project_dir / "work" / "meta.json", project_dir / "meta.json"):
        if cand.is_file():
            return cand
    return None


def find_blend_file(project_dir: Path, meta: dict, explicit_blend: str | None) -> Path | None:
    if explicit_blend:
        p = Path(explicit_blend).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Specified .blend not found: {p}")
        return p

    asset = meta.get("asset_name", "").strip()
    search_dirs = [project_dir / "work", project_dir]
    if asset:
        for d in search_dirs:
            cand = d / f"{asset}.blend"
            if cand.is_file():
                return cand
    for d in search_dirs:
        if d.is_dir():
            blends = sorted(d.glob("*.blend"))
            if blends:
                return blends[0]
    return None


def find_corona_max(project_dir: Path, blend_file: Path | None, asset_name: str, explicit_max: str | None) -> Path | None:
    if explicit_max:
        p = Path(explicit_max).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Specified .max not found: {p}")
        return p

    candidates = []
    if blend_file is not None:
        stem = blend_file.stem
        candidates.append(blend_file.parent / f"{stem}_Corona" / f"{stem}_CoronaLegacy.max")
    candidates.append(project_dir / "work" / f"{asset_name}_Corona" / f"{asset_name}_CoronaLegacy.max")
    candidates.append(project_dir / f"{asset_name}_Corona" / f"{asset_name}_CoronaLegacy.max")

    for c in candidates:
        if c.is_file():
            return c

    # Fallback glob
    for root in (project_dir / "work", project_dir):
        if root.is_dir():
            found = sorted(root.glob("*_Corona/*_CoronaLegacy.max"))
            if found:
                return found[0]
    return None


def write_helper_bats(project_dir: Path, render_scene_max: Path, ready_renders_dir: Path, max_exe: Path, render_bat: Path):
    """Create 2 convenient one-click .bat helpers in the model folder root."""
    open_bat = project_dir / "1_Открыть_сцену_камер.bat"
    rerender_bat = project_dir / "2_Перерендерить_камеры.bat"

    open_content = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        f'start "" "{max_exe}" "{render_scene_max}"\r\n'
    )
    rerender_content = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        f'call "{render_bat}" "{render_scene_max.parent}" "{ready_renders_dir}"\r\n'
        "echo.\r\n"
        "echo Готово! Рендеры сохранены в:\r\n"
        f'echo   {ready_renders_dir}\r\n'
        "pause\r\n"
    )
    open_bat.write_bytes(open_content.encode("utf-8"))
    rerender_bat.write_bytes(rerender_content.encode("utf-8"))
    return open_bat, rerender_bat


def step_blend2corona(blend_file: Path, logger: PipelineLogger, preview_passes: int, preview_size: int, preview_bg: str) -> dict:
    cmd_script = Path(os.environ.get("FA_BLEND2CORONA_CMD", str(DEFAULT_BLEND2CORONA)))
    if not cmd_script.is_file():
        raise FileNotFoundError(f"Blend2Corona v2 script not found: {cmd_script}")

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["BCB_COLLAPSE_SINGLE"] = "1"
    env["BCB_OVERWRITE"] = "1"
    env["BCB_PASSES"] = str(preview_passes)
    env["BCB_WIDTH"] = str(preview_size)
    env["BCB_HEIGHT"] = str(preview_size)
    env["BCB_BG_MODE"] = preview_bg

    dt = run_cmd(["cmd.exe", "/c", str(cmd_script), str(blend_file)], blend_file.parent, env, logger, "blend2corona")

    out_dir = blend_file.parent / f"{blend_file.stem}_Corona"
    max_file = out_dir / f"{blend_file.stem}_CoronaLegacy.max"
    preview_png = out_dir / f"{blend_file.stem}_preview.png"
    import_report = out_dir / "import_report.json"

    if not max_file.is_file():
        raise RuntimeError(f"Blend2Corona did not produce .max file: {max_file}")

    return {
        "status": "OK",
        "seconds": dt,
        "out_dir": str(out_dir),
        "max_file": str(max_file),
        "preview_png": str(preview_png) if preview_png.is_file() else None,
        "import_report": str(import_report) if import_report.is_file() else None,
    }


def step_pack(
    source_max: Path,
    asset_name: str,
    ready_dir: Path,
    work_dir: Path,
    max_batch: Path,
    logger: PipelineLogger,
    keep_old_zips: bool = False,
) -> dict:
    pack_ms = Path(os.environ.get("FA_PACKMODEL_MS", str(DEFAULT_PACKMODEL_MS)))
    if not pack_ms.is_file():
        raise FileNotFoundError(f"PackModel script not found: {pack_ms}")

    ready_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    # Remove previous zip/check with the same name so re-runs don't accumulate _2, _3
    if not keep_old_zips:
        for old in (ready_dir / f"{asset_name}.zip", ready_dir / f"{asset_name}_check.txt"):
            if old.is_file():
                old.unlink()

    # Prepare isolated ASCII job folder using PackModel's native pm3_worker.ms protocol
    job_dir = Path(tempfile.gettempdir()) / f"pm3_auto_{uuid.uuid4().hex[:10]}"
    job_dir.mkdir(parents=True, exist_ok=True)

    try:
        worker_ms = job_dir / "pm3_worker.ms"
        shutil.copy2(pack_ms, worker_ms)
        pack_ini = Path(str(pack_ms) + ".ini")
        if pack_ini.is_file():
            shutil.copy2(pack_ini, job_dir / "pm3_worker.ms.ini")

        src_copy = job_dir / "source.max"
        shutil.copy2(source_max, src_copy)

        # IMPORTANT: No trailing newlines — PackModel uses File.ReadAllText directly!
        (job_dir / "name.txt").write_bytes(asset_name.encode("utf-8"))
        dest_str = str(ready_dir.resolve()).rstrip("\\") + "\\"
        base_str = str(source_max.resolve().parent).rstrip("\\") + "\\"
        (job_dir / "destination.txt").write_bytes(dest_str.encode("utf-8"))
        (job_dir / "base.txt").write_bytes(base_str.encode("utf-8"))

        listener_log = job_dir / "listener.log"
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"

        dt = run_cmd(
            [
                str(max_batch),
                str(worker_ms),
                "-sceneFile",
                str(src_copy),
                "-listenerLog",
                str(listener_log),
            ],
            job_dir,
            env,
            logger,
            "pack",
        )

        # Always archive listener log to work_dir for diagnostics
        if listener_log.is_file():
            shutil.copy2(listener_log, work_dir / "pack_listener.log")

        err_file = job_dir / "error.txt"
        if err_file.is_file():
            err_msg = err_file.read_text(encoding="utf-8-sig", errors="replace").strip()
            raise RuntimeError(f"PackModel error: {err_msg}")

        ok_file = job_dir / "ok.txt"
        if not ok_file.is_file():
            raise RuntimeError("PackModel finished without ok.txt (see work/pack_listener.log)")

        archive_path = Path(ok_file.read_text(encoding="utf-8-sig").strip())
        if not archive_path.is_file():
            raise RuntimeError(f"Packed archive not found: {archive_path}")

        info_dest = work_dir / "pack_info.txt"
        info_src = job_dir / "info.txt"
        if info_src.is_file():
            shutil.copy2(info_src, info_dest)

        warn_dest = work_dir / "pack_warnings.txt"
        warn_src = job_dir / "warnings.txt"
        warnings_list = []
        if warn_src.is_file():
            shutil.copy2(warn_src, warn_dest)
            warnings_list = [
                ln.strip()
                for ln in warn_src.read_text(encoding="utf-8-sig", errors="replace").splitlines()
                if ln.strip()
            ]
        elif warn_dest.is_file():
            warn_dest.unlink()

        parsed = build_upload_card.parse_pack_info(
            info_dest.read_text(encoding="utf-8-sig", errors="replace") if info_dest.is_file() else ""
        )

        return {
            "status": "OK",
            "seconds": dt,
            "archive": str(archive_path),
            "archive_size_mb": round(archive_path.stat().st_size / (1024 * 1024), 2),
            "pack_info": str(info_dest) if info_dest.is_file() else None,
            "polys": parsed.get("polys_int"),
            "dim_mm": parsed.get("dim_mm"),
            "warnings_count": len(warnings_list),
            "warnings": warnings_list,
        }
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)


def step_cameras(
    source_max: Path,
    asset_name: str,
    work_dir: Path,
    ready_dir: Path,
    project_dir: Path,
    max_dir: Path,
    logger: PipelineLogger,
    render_size: int = 1600,
) -> dict:
    if not SETUP_CAMERAS_PY.is_file():
        raise FileNotFoundError(f"setup_cameras.py not found: {SETUP_CAMERAS_PY}")

    render_scene_dir = work_dir / "render_scene"
    render_scene_dir.mkdir(parents=True, exist_ok=True)
    # Clean any stale .max files so RenderFolder.bat renders ONLY this model
    for old_max in render_scene_dir.glob("*.max"):
        old_max.unlink()

    out_max = render_scene_dir / f"{asset_name}.max"
    cam_report = work_dir / "cameras_report.json"
    listener_log = work_dir / "cameras_listener.log"

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["FA_INPUT_MAX"] = str(source_max.resolve())
    env["FA_OUTPUT_MAX"] = str(out_max.resolve())
    env["FA_REPORT_JSON"] = str(cam_report.resolve())
    env["FA_RENDER_SIZE"] = str(render_size)

    dt = run_cmd(
        [
            str(max_dir / "3dsmaxbatch.exe"),
            str(SETUP_CAMERAS_PY),
            "-v",
            "2",
            "-listenerlog",
            str(listener_log),
        ],
        work_dir,
        env,
        logger,
        "cameras",
    )

    if not out_max.is_file():
        raise RuntimeError(f"setup_cameras.py did not save {out_max}")

    render_bat = Path(os.environ.get("FA_RENDER_BAT", str(DEFAULT_RENDER_BAT)))
    open_bat, rerender_bat = write_helper_bats(
        project_dir=project_dir,
        render_scene_max=out_max,
        ready_renders_dir=ready_dir / "renders",
        max_exe=max_dir / "3dsmax.exe",
        render_bat=render_bat,
    )

    cam_names = []
    if cam_report.is_file():
        cdata = json.loads(cam_report.read_text(encoding="utf-8"))
        cam_names = [c["name"] for c in cdata.get("cameras", [])]

    return {
        "status": "OK",
        "seconds": dt,
        "render_scene_max": str(out_max),
        "cameras": cam_names,
        "open_bat": str(open_bat),
        "rerender_bat": str(rerender_bat),
    }


def step_render(work_dir: Path, ready_dir: Path, logger: PipelineLogger) -> dict:
    render_bat = Path(os.environ.get("FA_RENDER_BAT", str(DEFAULT_RENDER_BAT)))
    if not render_bat.is_file():
        raise FileNotFoundError(f"RenderFolder.bat not found: {render_bat}")

    render_scene_dir = work_dir / "render_scene"
    max_files = sorted(render_scene_dir.glob("*.max")) if render_scene_dir.is_dir() else []
    if not max_files:
        raise FileNotFoundError(f"No .max file in {render_scene_dir}; run step 'cameras' first.")

    out_renders = ready_dir / "renders"
    out_renders.mkdir(parents=True, exist_ok=True)

    before = {p.name for p in out_renders.iterdir() if p.is_file()}
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"

    dt = run_cmd(
        ["cmd.exe", "/c", str(render_bat), str(render_scene_dir), str(out_renders)],
        render_scene_dir,
        env,
        logger,
        "render",
    )

    after_files = sorted(
        [p for p in out_renders.iterdir() if p.is_file() and p.suffix.lower() in (".png", ".jpg")],
        key=lambda p: p.name,
    )
    new_files = [p.name for p in after_files if p.name not in before]

    return {
        "status": "OK",
        "seconds": dt,
        "renders_dir": str(out_renders),
        "total_images": len(after_files),
        "new_images": len(new_files),
        "files": [p.name for p in after_files],
    }


def parse_steps(raw: str) -> list[str]:
    if not raw or raw.strip().lower() == "all":
        return list(ALL_STEPS)
    steps = [s.strip().lower() for s in raw.split(",") if s.strip()]
    invalid = [s for s in steps if s not in ALL_STEPS]
    if invalid:
        raise ValueError(f"Unknown steps: {invalid}. Valid: {', '.join(ALL_STEPS)}")
    return steps


def main():
    ap = argparse.ArgumentParser(description="3DDD Full Automation Orchestrator")
    ap.add_argument("project_dir", help="Path to model project folder")
    ap.add_argument(
        "--steps",
        default="all",
        help=f"Comma-separated steps or 'all'. Valid: {','.join(ALL_STEPS)}",
    )
    ap.add_argument("--name", help="Override ASCII asset name (e.g. Flos_IC_S2)")
    ap.add_argument("--blend", help="Explicit path to .blend file")
    ap.add_argument("--max-file", help="Explicit path to source CoronaLegacy .max file")
    ap.add_argument("--preview-passes", type=int, default=int(os.environ.get("FA_PREVIEW_PASSES", "12")))
    ap.add_argument("--preview-size", type=int, default=int(os.environ.get("FA_PREVIEW_SIZE", "1000")))
    ap.add_argument("--preview-bg", default=os.environ.get("FA_PREVIEW_BG", "LIGHT"))
    ap.add_argument("--render-size", type=int, default=int(os.environ.get("FA_RENDER_SIZE", "1600")))
    ap.add_argument("--keep-old-zips", action="store_true", help="Do not overwrite existing <AssetName>.zip")
    args = ap.parse_args()

    project_dir = Path(args.project_dir).expanduser().resolve()
    if not project_dir.is_dir():
        raise FileNotFoundError(f"Project folder not found: {project_dir}")

    steps = parse_steps(args.steps)
    work_dir = project_dir / "work"
    ready_dir = project_dir / "READY_3DDD"
    work_dir.mkdir(parents=True, exist_ok=True)
    ready_dir.mkdir(parents=True, exist_ok=True)

    logger = PipelineLogger(work_dir / "pipeline.log")
    t_total = time.time()

    meta_path = find_meta_path(project_dir)
    meta = {}
    if meta_path:
        meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))

    blend_file = find_blend_file(project_dir, meta, args.blend)
    raw_name = (
        args.name
        or meta.get("asset_name")
        or (blend_file.stem if blend_file else None)
        or project_dir.name
    )
    asset_name = sanitize_asset_name(raw_name)

    logger.info("=" * 64)
    logger.info(f"3DDD FULL-AUTOMAT | project={project_dir}")
    logger.info(f"asset_name={asset_name} | steps={','.join(steps)}")
    logger.info(f"meta={meta_path} | blend={blend_file}")

    report = {
        "project_dir": str(project_dir),
        "asset_name": asset_name,
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "steps_requested": steps,
        "steps": {},
        "status": "RUNNING",
    }

    max_dir = find_3dsmax_dir()
    max_batch = max_dir / "3dsmaxbatch.exe"
    source_max = find_corona_max(project_dir, blend_file, asset_name, args.max_file)
    archive_path = ready_dir / f"{asset_name}.zip"
    if not archive_path.is_file():
        zips = sorted(ready_dir.glob("*.zip"))
        archive_path = zips[-1] if zips else None

    try:
        if "blend2corona" in steps:
            if blend_file is None:
                raise FileNotFoundError(f"No .blend file found in {project_dir} or {work_dir}")
            res = step_blend2corona(
                blend_file, logger, args.preview_passes, args.preview_size, args.preview_bg
            )
            report["steps"]["blend2corona"] = res
            source_max = Path(res["max_file"])

        if "pack" in steps:
            if source_max is None or not source_max.is_file():
                source_max = find_corona_max(project_dir, blend_file, asset_name, args.max_file)
            if source_max is None or not source_max.is_file():
                raise FileNotFoundError("No *_CoronaLegacy.max found for packing. Run 'blend2corona' first.")
            res = step_pack(
                source_max=source_max,
                asset_name=asset_name,
                ready_dir=ready_dir,
                work_dir=work_dir,
                max_batch=max_batch,
                logger=logger,
                keep_old_zips=args.keep_old_zips,
            )
            report["steps"]["pack"] = res
            archive_path = Path(res["archive"])

        if "card" in steps:
            info_p = work_dir / "pack_info.txt"
            warn_p = work_dir / "pack_warnings.txt"
            out_txt = ready_dir / "3DDD_UPLOAD.txt"
            res = build_upload_card.build_card_files(
                project_dir=project_dir,
                meta_path=meta_path,
                pack_info_path=info_p if info_p.is_file() else None,
                out_txt_path=out_txt,
                archive_path=archive_path if (archive_path and archive_path.is_file()) else None,
                warnings_path=warn_p if warn_p.is_file() else None,
            )
            logger.info(f"SAVED upload card: {out_txt}")
            report["steps"]["card"] = res

        if "cameras" in steps:
            if source_max is None or not source_max.is_file():
                source_max = find_corona_max(project_dir, blend_file, asset_name, args.max_file)
            if source_max is None or not source_max.is_file():
                raise FileNotFoundError("No *_CoronaLegacy.max found for cameras. Run 'blend2corona' first.")
            res = step_cameras(
                source_max=source_max,
                asset_name=asset_name,
                work_dir=work_dir,
                ready_dir=ready_dir,
                project_dir=project_dir,
                max_dir=max_dir,
                logger=logger,
                render_size=args.render_size,
            )
            report["steps"]["cameras"] = res

        if "render" in steps:
            res = step_render(work_dir=work_dir, ready_dir=ready_dir, logger=logger)
            report["steps"]["render"] = res

        report["status"] = "OK"
    except Exception as exc:
        report["status"] = "FAILED"
        report["error"] = str(exc)
        logger.info(f"PIPELINE FAILED: {exc}")
        raise
    finally:
        report["total_seconds"] = round(time.time() - t_total, 2)
        report["finished_at"] = datetime.now().isoformat(timespec="seconds")
        report_file = work_dir / "pipeline_report.json"
        report_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.info(f"REPORT: {report_file} | status={report['status']} | total={report['total_seconds']}s")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)
