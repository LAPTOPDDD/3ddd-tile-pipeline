"""Build READY_3DDD/3DDD_UPLOAD.txt (Russian) from AI meta.json + PackModel info.txt."""
import argparse
import json
import re
from pathlib import Path

CORONA_NOTE_RU = (
    "Для Corona render, рекомендуется поставить версию не ниже 1.5, "
    "так как glossiness материалов настроена с учетом PBR."
)


def parse_pack_info(text: str) -> dict:
    """Parse key: value lines written by PackModel 3DDD Model.ms (info.txt)."""
    data = {}
    if not text:
        return data
    for raw in text.splitlines():
        line = raw.strip()
        if not line or ":" not in line:
            continue
        k, v = line.split(":", 1)
        data[k.strip().lower()] = v.strip()

    # Parse Dimension: "X x Y x Z"
    dim_raw = data.get("dimension", "")
    nums = re.findall(r"[-+]?\d+(?:[.,]\d+)?", dim_raw)
    if len(nums) >= 3:
        vals = [float(n.replace(",", ".")) for n in nums[:3]]
        data["dim_mm"] = [round(v) for v in vals]
        data["dim_cm"] = [round(v / 10.0, 1) for v in vals]

    # Parse Polys as integer
    polys_raw = data.get("polys", "")
    digits = re.sub(r"[^\d]", "", polys_raw)
    if digits:
        data["polys_int"] = int(digits)
        data["polys_fmt"] = f"{int(digits):,}".replace(",", " ")

    return data


def detect_url_in_folder(project_dir: Path) -> str:
    """Search root and ref/ for a product URL inside .url or .txt files."""
    url_re = re.compile(r"https?://[^\s<>\"'\]\)]+", re.IGNORECASE)
    candidates = []
    for sub in (project_dir, project_dir / "ref"):
        if not sub.is_dir():
            continue
        for pat in ("*.url", "*url*.txt", "*link*.txt", "*ссылк*.txt", "*.txt"):
            for p in sorted(sub.glob(pat)):
                if p.name.lower().startswith("3ddd_upload") or p.name.lower().endswith("_check.txt"):
                    continue
                if p not in candidates:
                    candidates.append(p)
    for p in candidates:
        try:
            txt = p.read_text(encoding="utf-8-sig", errors="ignore")
        except Exception:
            continue
        m = url_re.search(txt)
        if m:
            return m.group(0).rstrip(".,;)")
    return ""


def normalize_tags(raw_tags) -> list[str]:
    if isinstance(raw_tags, str):
        items = [t.strip() for t in re.split(r"[,;\n]+", raw_tags) if t.strip()]
    elif isinstance(raw_tags, list):
        items = [str(t).strip() for t in raw_tags if str(t).strip()]
    else:
        items = []
    dedup = []
    seen = set()
    for t in items:
        key = t.casefold()
        if key not in seen:
            seen.add(key)
            dedup.append(t)
    return dedup


def render_upload_card(
    meta: dict,
    pack_info: dict,
    archive_path: Path | None = None,
    warnings_text: str = "",
    fallback_url: str = "",
) -> str:
    title = (meta.get("title_ru") or meta.get("asset_name") or pack_info.get("name") or "Без названия").strip()
    desc = (meta.get("description_ru") or "").strip()
    tags = normalize_tags(meta.get("tags_ru"))
    source_url = (meta.get("source_url") or fallback_url or "").strip()

    polys_fmt = pack_info.get("polys_fmt", "—")
    version = pack_info.get("version", "2021")
    units = pack_info.get("units", "Millimeters")
    render_engine = pack_info.get("render", "CoronaRenderer")
    formats = pack_info.get("formats", f"3ds Max {version}, FBX 2009, OBJ")
    parts = pack_info.get("model parts", "1")
    dim_mm = pack_info.get("dim_mm")
    dim_cm = pack_info.get("dim_cm")

    if dim_mm:
        dim_mm_str = f"{dim_mm[0]} x {dim_mm[1]} x {dim_mm[2]} мм"
        dim_cm_str = f"{dim_cm[0]:g} x {dim_cm[1]:g} x {dim_cm[2]:g} см"
    else:
        dim_mm_str = pack_info.get("dimension", "—")
        dim_cm_str = ""

    # Full ready-to-paste description block for 3ddd.ru
    desc_parts = []
    if desc:
        desc_parts.append(desc)
    else:
        desc_parts.append("[ДОБАВИТЬ КОРОТКОЕ ОПИСАНИЕ МОДЕЛИ НА РУССКОМ]")

    tech_lines = []
    if dim_mm:
        tech_lines.append(f"Габариты (Ш x Г x В): {dim_mm_str} ({dim_cm_str})")
    elif dim_mm_str != "—":
        tech_lines.append(f"Габариты: {dim_mm_str}")
    if polys_fmt != "—":
        tech_lines.append(f"Полигоны: {polys_fmt}")
    tech_lines.append(f"Версия: 3ds Max {version} (Corona)")
    tech_lines.append(f"Форматы: {formats}")
    tech_lines.append("Единицы измерения: миллиметры (XForm: Да, Box Trick: Да)")
    desc_parts.append("\n".join(tech_lines))

    # Ensure Corona >= 1.5 note per 3ddd.ru rule #5
    if "corona" in render_engine.lower() or "corona" in formats.lower() or True:
        if CORONA_NOTE_RU not in desc:
            desc_parts.append(CORONA_NOTE_RU)

    full_description = "\n\n".join(desc_parts)

    # Tags status (target 6-8 Russian tags)
    tags_line = ", ".join(tags) if tags else "[ДОБАВИТЬ 6–8 РУССКИХ ТЕГОВ ЧЕРЕЗ ЗАПЯТУЮ]"
    tags_warn = ""
    if tags and not (6 <= len(tags) <= 8):
        tags_warn = f"  [!] Сейчас тегов: {len(tags)}, рекомендуется 6–8"

    archive_info = "—"
    if archive_path and archive_path.is_file():
        mb = archive_path.stat().st_size / (1024 * 1024)
        archive_info = f"{archive_path.name} ({mb:.2f} МБ)"

    ai_flag = meta.get("ai_generated")
    if ai_flag is True:
        ai_hint = "Да — проверь галочку «Создана с помощью ИИ» по правилу 10 3ddd.ru"
    elif ai_flag is False:
        ai_hint = "Нет"
    else:
        ai_hint = "Проверить по правилу 10 3ddd.ru"

    lines = [
        "============================================================",
        "КАРТОЧКА ЗАГРУЗКИ МОДЕЛИ НА 3DDD.RU",
        "============================================================",
        "",
        "[1] НАЗВАНИЕ МОДЕЛИ:",
        title,
        "",
        "[2] ПОЛИГОНЫ (точное значение из упакованного архива):",
        polys_fmt,
        "",
        "[3] ПАРАМЕТРЫ СЦЕНЫ:",
        f"Версия 3ds Max: {version}",
        "Рендер: Corona",
        f"Форматы: {formats}",
        f"Единицы: {units} | Деталей: {parts}",
        f"Габариты: {dim_mm_str}" + (f" ({dim_cm_str})" if dim_cm_str else ""),
        "",
        "[4] ОПИСАНИЕ (скопировать блок целиком на сайт):",
        "------------------------------------------------------------",
        full_description,
        "------------------------------------------------------------",
        "",
        f"[5] ТЕГИ ДЛЯ ПОИСКА ({len(tags)} шт.){tags_warn}:",
        tags_line,
        "",
        "[6] ССЫЛКА НА САЙТ ПРОИЗВОДИТЕЛЯ:",
        source_url if source_url else "[ссылка не указана]",
        "",
        "[7] ПОДСКАЗКИ ПО ПОЛЯМ ФОРМЫ 3DDD.RU:",
        f"Архив: {archive_info}",
        f"Категория: {meta.get('category_ru') or '—'}",
        f"Стиль: {meta.get('style_ru') or '—'}",
        f"Материалы: {meta.get('materials_ru') or '—'}",
        f"Цвета: {meta.get('colors_ru') or '—'}",
        f"Чекбокс «Создана с помощью ИИ»: {ai_hint}",
    ]

    if meta.get("notes_ru"):
        lines.extend(["", f"Заметка: {meta['notes_ru']}"])

    if warnings_text.strip():
        lines.extend(
            [
                "",
                "============================================================",
                "ВНИМАНИЕ — ПРЕДУПРЕЖДЕНИЯ УПАКОВЩИКА (ПРОВЕРИТЬ ДО ЗАГРУЗКИ):",
                "============================================================",
                warnings_text.strip(),
            ]
        )

    lines.append("============================================================")
    return "\n".join(lines) + "\n"


def build_card_files(
    project_dir: Path,
    meta_path: Path | None,
    pack_info_path: Path | None,
    out_txt_path: Path,
    archive_path: Path | None = None,
    warnings_path: Path | None = None,
) -> dict:
    meta = {}
    if meta_path and meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))

    pack_raw = ""
    if pack_info_path and pack_info_path.is_file():
        pack_raw = pack_info_path.read_text(encoding="utf-8-sig", errors="replace")
    pack_info = parse_pack_info(pack_raw)

    warnings_text = ""
    if warnings_path and warnings_path.is_file():
        warnings_text = warnings_path.read_text(encoding="utf-8-sig", errors="replace")

    fallback_url = detect_url_in_folder(project_dir)
    content = render_upload_card(
        meta=meta,
        pack_info=pack_info,
        archive_path=archive_path,
        warnings_text=warnings_text,
        fallback_url=fallback_url,
    )
    out_txt_path.parent.mkdir(parents=True, exist_ok=True)
    out_txt_path.write_text(content, encoding="utf-8")

    return {
        "upload_txt": str(out_txt_path),
        "title_ru": meta.get("title_ru") or meta.get("asset_name") or pack_info.get("name"),
        "tags_count": len(normalize_tags(meta.get("tags_ru"))),
        "polys": pack_info.get("polys_int"),
        "dim_mm": pack_info.get("dim_mm"),
        "has_source_url": bool(meta.get("source_url") or fallback_url),
        "has_warnings": bool(warnings_text.strip()),
    }


def main():
    ap = argparse.ArgumentParser(description="Build READY_3DDD/3DDD_UPLOAD.txt")
    ap.add_argument("project_dir", help="Model project folder")
    ap.add_argument("--meta", help="Path to meta.json")
    ap.add_argument("--pack-info", help="Path to pack_info.txt")
    ap.add_argument("--archive", help="Path to packed .zip")
    ap.add_argument("--warnings", help="Path to pack warnings.txt")
    ap.add_argument("--out", help="Output path for 3DDD_UPLOAD.txt")
    args = ap.parse_args()

    proj = Path(args.project_dir).resolve()
    meta_p = Path(args.meta) if args.meta else (proj / "work" / "meta.json")
    if not meta_p.is_file() and (proj / "meta.json").is_file():
        meta_p = proj / "meta.json"
    info_p = Path(args.pack_info) if args.pack_info else (proj / "work" / "pack_info.txt")
    out_p = Path(args.out) if args.out else (proj / "READY_3DDD" / "3DDD_UPLOAD.txt")
    arch_p = Path(args.archive) if args.archive else None
    warn_p = Path(args.warnings) if args.warnings else None

    res = build_card_files(proj, meta_p, info_p, out_p, arch_p, warn_p)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
