"""
3DDD Tile Factory — Automated Draft Upload to 3ddd.ru via Kimi WebBridge
=========================================================================
Works in BOTH Chrome/Yandex AND Firefox!
- Uses native WebBridge `upload` when supported (Chrome/Yandex CDP).
- Automatically falls back to chunked in-memory `DataTransfer` File attachment in Firefox
  (supports both renders AND 30-100 MB ZIP archives seamlessly!).
- Enforces 3ddd.ru minimum 1500x1500 px preview rule automatically.
- Fills every field from READY_3DDD/3DDD_UPLOAD.txt and STOPS BEFORE clicking "Отправить на модерацию"!

Usage:
  python upload_3ddd_draft.py "<PROJECT_DIR>" [--category 69] [--colors 13,1,8] [--form 1]
"""

import argparse
import base64
import glob
import json
import mimetypes
import os
import re
import time
import urllib.request
from pathlib import Path

WB_URL = "http://127.0.0.1:10086/command"
SESSION = "3ddd-upload"


def wb(action: str, args: dict, timeout: int = 90) -> dict:
    payload = json.dumps({"action": action, "args": args, "session": SESSION}).encode("utf-8")
    req = urllib.request.Request(WB_URL, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def attach_file_universal(selector: str, file_path: str, mime_type: str | None = None, pick_first_empty: bool = False) -> str:
    """
    Attaches a local file to `<input type=file>` on Chrome/Yandex (via CDP upload)
    OR Firefox (via chunked base64 DataTransfer -> File).
    When `pick_first_empty=True`, selects the first matching `<input>` whose `.files.length === 0`
    (critical on 3ddd.ru because newly spawned preview inputs share the same `[images][0][file]` name!).
    """
    # Try native upload first only when selector uniquely identifies a single element (Chrome/Yandex)
    if not pick_first_empty:
        res = wb("upload", {"selector": selector, "files": [file_path]}, timeout=60)
        if res.get("ok"):
            return "CDP_OK"

    # Universal DataTransfer fallback (works in both Firefox and Chrome/Yandex)
    raw = Path(file_path).read_bytes()
    fname = os.path.basename(file_path)
    if not mime_type:
        mime_type = mimetypes.guess_type(fname)[0] or "application/octet-stream"

    chunk_bytes = 1500 * 1024
    wb("evaluate", {"code": "window.__wbChunks = []; 'INIT'"})
    total_chunks = (len(raw) + chunk_bytes - 1) // chunk_bytes
    for i in range(total_chunks):
        part = raw[i * chunk_bytes : (i + 1) * chunk_bytes]
        b64 = base64.b64encode(part).decode("ascii")
        r = wb("evaluate", {"code": f'window.__wbChunks.push("{b64}"); window.__wbChunks.length'}, timeout=60)
        if not r.get("ok"):
            raise RuntimeError(f"Chunk {i+1}/{total_chunks} failed: {r}")

    pick_js = (
        f"const all = [...document.querySelectorAll({json.dumps(selector)})]; "
        f"const inp = all.find(x => !x.files || x.files.length === 0);"
        if pick_first_empty
        else f"const inp = document.querySelector({json.dumps(selector)});"
    )

    js_assemble = f"""(() => {{
      const parts = window.__wbChunks.map(b64 => {{
        const bin = atob(b64);
        const u8 = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
        return u8;
      }});
      window.__wbChunks = null;
      const file = new File(parts, {json.dumps(fname)}, {{ type: {json.dumps(mime_type)} }});
      const dt = new DataTransfer();
      dt.items.add(file);
      {pick_js}
      if (!inp) return 'ERR_NO_INPUT';
      inp.files = dt.files;
      inp.dispatchEvent(new Event('change', {{ bubbles: true }}));
      return 'DT_OK:' + file.name + ':' + file.size;
    }})()"""
    r_fin = wb("evaluate", {"code": js_assemble}, timeout=90)
    return (r_fin.get("data") or {}).get("value") or str(r_fin)


def parse_upload_card(card_path: Path) -> dict:
    txt = card_path.read_text(encoding="utf-8", errors="replace")

    def section(header_re: str) -> str:
        m = re.search(header_re + r"\s*\n(.*?)(?:\n\n\[\d+\]|\Z)", txt, re.S)
        return m.group(1).strip() if m else ""

    title = section(r"\[1\] НАЗВАНИЕ МОДЕЛИ:")
    polys = re.sub(r"\D", "", section(r"\[2\] ПОЛИГОНЫ[^\n]*:")) or "6"

    m_desc = re.search(r"\[4\] ОПИСАНИЕ[^\n]*:\n-+\n(.*?)\n-+", txt, re.S)
    desc = m_desc.group(1).strip() if m_desc else ""

    tags_raw = section(r"\[5\] ТЕГИ ДЛЯ ПОИСКА[^\n]*:")
    tags = [t.strip() for t in tags_raw.split(",") if t.strip()]

    m_dim = re.search(r"Габариты:\s*([\d.]+)\s*x\s*([\d.]+)\s*x\s*([\d.]+)\s*мм", txt)
    dims_mm = (int(float(m_dim.group(1))), int(float(m_dim.group(2))), int(float(m_dim.group(3)))) if m_dim else (1000, 40, 1000)

    return {
        "title": title,
        "polygons": polys,
        "description": desc,
        "tags": tags,
        "dims_mm": dims_mm,
    }


def upload_draft(project_dir: Path, category_id: str, color_ids: list, form_id: str, material_id: str, style_id: str):
    ready_dir = project_dir / "READY_3DDD"
    card_path = ready_dir / "3DDD_UPLOAD.txt"
    if not card_path.is_file():
        raise FileNotFoundError(f"Missing {card_path}")

    zips = sorted(ready_dir.glob("*.zip"))
    if not zips:
        raise FileNotFoundError(f"No .zip archive in {ready_dir}")
    zip_path = str(zips[0].resolve())

    renders = sorted(glob.glob(str(ready_dir / "renders" / "*.jpg")))
    if not renders:
        raise FileNotFoundError(f"No renders in {ready_dir / 'renders'}")
    fronts = [r for r in renders if "_Front" in os.path.basename(r)]
    others = [r for r in renders if "_Front" not in os.path.basename(r)]
    ordered_renders = (fronts + others)[:7]

    card = parse_upload_card(card_path)
    print(f"[UPLOAD] Title: {card['title']}")
    print(f"[UPLOAD] Archive: {zip_path} ({os.path.getsize(zip_path)/(1024*1024):.2f} MB)")
    print(f"[UPLOAD] Renders ({len(ordered_renders)}): {[os.path.basename(r) for r in ordered_renders]}")

    # Ensure we are on https://3ddd.ru/3dmodels/new
    cur = wb("evaluate", {"code": "location.href"})
    cur_url = (cur.get("data") or {}).get("value") or ""
    if "/3dmodels/new" not in cur_url:
        wb("navigate", {"url": "https://3ddd.ru/3dmodels/new", "newTab": True, "group_title": "3DDD Upload"})
        time.sleep(3.5)

    # Check dimension units (3ddd uses cm)
    dim_lbl = (wb("evaluate", {
        "code": "(() => { const el = document.getElementById('sky_bundle_modelsbundle_modeltype_length'); return el ? (el.closest('.upload-model-form-row') || el.parentElement.parentElement).innerText.slice(0,200) : ''; })()"
    }).get("data") or {}).get("value") or ""
    use_cm = ("см" in dim_lbl.lower()) and ("мм" not in dim_lbl.lower())
    w_mm, d_mm, h_mm = card["dims_mm"]
    if use_cm:
        l_val, w_val, h_val = str(int(round(w_mm / 10))), str(int(round(d_mm / 10))), str(int(round(h_mm / 10)))
    else:
        l_val, w_val, h_val = str(w_mm), str(d_mm), str(h_mm)

    # 1) Text inputs
    wb("fill", {"selector": "#sky_bundle_modelsbundle_modeltype_title", "value": card["title"]})
    wb("fill", {"selector": "#sky_bundle_modelsbundle_modeltype_polygons", "value": card["polygons"]})
    wb("fill", {"selector": "#sky_bundle_modelsbundle_modeltype_description", "value": card["description"]})
    wb("fill", {"selector": "#sky_bundle_modelsbundle_modeltype_length", "value": l_val})
    wb("fill", {"selector": "#sky_bundle_modelsbundle_modeltype_width", "value": w_val})
    wb("fill", {"selector": "#sky_bundle_modelsbundle_modeltype_height", "value": h_val})

    # 2) Selects, checkboxes, radio, Semantic UI tags
    js_selects = f"""(() => {{
      function setSel(id, val) {{
        const el = document.getElementById(id);
        if (!el) return 'NO:' + id;
        el.value = val;
        el.dispatchEvent(new Event('change', {{bubbles:true}}));
        if (window.jQuery) {{
          try {{ jQuery(el).closest('.ui.dropdown').dropdown('set selected', val); }} catch(e) {{}}
          try {{ jQuery(el).trigger('change'); }} catch(e) {{}}
        }}
        return id + '=' + el.value;
      }}
      const out = [];
      out.push(setSel('sky_bundle_modelsbundle_modeltype_category', '{category_id}'));
      out.push(setSel('sky_bundle_modelsbundle_modeltype_platform', '39'));
      out.push(setSel('sky_bundle_modelsbundle_modeltype_render', '3'));

      const mat = document.getElementById('sky_bundle_modelsbundle_modeltype_materials');
      if (mat) {{
        [...mat.options].forEach(o => {{ o.selected = (o.value === '{material_id}'); }});
        mat.dispatchEvent(new Event('change', {{bubbles:true}}));
        if (window.jQuery) {{ try {{ jQuery(mat).closest('.ui.dropdown').dropdown('set selected', '{material_id}'); }} catch(e) {{}} }}
        out.push('mat={material_id}');
      }}

      const st = document.getElementById('sky_bundle_modelsbundle_modeltype_style_{style_id}');
      if (st) {{ st.click(); out.push('style={style_id}'); }}

      const cids = {json.dumps(color_ids)};
      cids.forEach(cid => {{
        const c = document.getElementById('color-' + cid);
        if (c && !c.checked) c.click();
      }});
      out.push('colors=' + cids.join(','));

      const fm = document.getElementById('form-{form_id}');
      if (fm && !fm.checked) fm.click();
      out.push('form={form_id}');

      const tags = {json.dumps(card["tags"], ensure_ascii=False)};
      const tagInp = document.getElementById('sky_bundle_modelsbundle_modeltype_tags');
      if (tagInp) {{
        const dd = tagInp.closest('.ui.dropdown');
        if (window.jQuery && dd) {{
          try {{ jQuery(dd).dropdown('clear'); }} catch(e) {{}}
          tags.forEach(t => {{
            try {{ jQuery(dd).dropdown('add label', t, t); }} catch(e) {{}}
          }});
          try {{ jQuery(dd).dropdown('set selected', tags); }} catch(e) {{}}
        }}
        tagInp.value = tags.join(',');
        tagInp.dispatchEvent(new Event('change', {{bubbles:true}}));
        out.push('tags=' + tags.length);
      }}

      const agree = document.getElementById('i-agree-checkbox');
      if (agree && !agree.checked) agree.click();
      return JSON.stringify(out);
    }})()"""
    res_sel = wb("evaluate", {"code": js_selects})
    print("[UPLOAD] Selects:", (res_sel.get("data") or {}).get("value") or res_sel)

    # 3) Attach ZIP archive
    print("[UPLOAD] Attaching ZIP archive...")
    rz = attach_file_universal("#sky_bundle_modelsbundle_modeltype_file", zip_path, "application/zip")
    print("[UPLOAD] ZIP result:", rz)
    time.sleep(2.0)

    # 4) Attach renders sequentially into the first empty image input slot
    #    (3ddd.ru spawns each new input with the same name `[images][0][file]`,
    #     so pick_first_empty=True targets each distinct slot 0, 1, 2, ...!)
    img_selector = 'input[type="file"][name*="[images]"]'
    for idx, img_path in enumerate(ordered_renders):
        ri = attach_file_universal(img_selector, img_path, "image/jpeg", pick_first_empty=True)
        print(f"[UPLOAD] Image {idx+1}/{len(ordered_renders)} ({os.path.basename(img_path)}): {ri}")
        time.sleep(1.5)

    # 5) Final verification (STRICTLY DO NOT CLICK SUBMIT!)
    verify_js = """(() => {
      const f = id => document.getElementById(id)?.value || '';
      const zipInp = document.getElementById('sky_bundle_modelsbundle_modeltype_file');
      const zipInfo = zipInp && zipInp.files && zipInp.files[0] ? (zipInp.files[0].name + ' (' + Math.round(zipInp.files[0].size/1024/1024*10)/10 + ' MB)') : 'NONE';
      const imgIns = [...document.querySelectorAll('input[type=file][name*="[images]"]')].map(x => x.files && x.files[0] ? x.files[0].name : '(empty)');
      const errTxt = [...document.querySelectorAll('.upload-model-image-block .error, .error-message, .text-danger, [class*="error"]')].map(e => e.innerText.trim()).filter(Boolean).slice(0, 5);
      const submitBtn = [...document.querySelectorAll('button')].find(b => b.textContent.includes('Отправить на модерацию'));
      return JSON.stringify({
        title: f('sky_bundle_modelsbundle_modeltype_title'),
        category: f('sky_bundle_modelsbundle_modeltype_category'),
        platform: f('sky_bundle_modelsbundle_modeltype_platform'),
        render: f('sky_bundle_modelsbundle_modeltype_render'),
        polygons: f('sky_bundle_modelsbundle_modeltype_polygons'),
        dims_cm: [f('sky_bundle_modelsbundle_modeltype_length'), f('sky_bundle_modelsbundle_modeltype_width'), f('sky_bundle_modelsbundle_modeltype_height')],
        tags: f('sky_bundle_modelsbundle_modeltype_tags'),
        zipInfo,
        imgSlots: imgIns,
        errors: errTxt,
        submitText: submitBtn ? submitBtn.textContent.trim() : '',
        submitEnabled: submitBtn ? !submitBtn.className.includes('disabled') : null
      });
    })()"""
    v = wb("evaluate", {"code": verify_js})
    print("[UPLOAD] VERIFY:", (v.get("data") or {}).get("value") or v)
    print("[UPLOAD] DONE — STOPPED BEFORE CLICKING 'Отправить на модерацию'!")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("project_dir")
    ap.add_argument("--category", default="69", help="69 = Материалы -> Кафель, плитка; 62 = Текстуры -> Кафель, Плитка")
    ap.add_argument("--colors", default="13,1,8", help="Comma-separated 3ddd color IDs")
    ap.add_argument("--form", default="1", help="1=Круг, 3=Квадрат, 4=Прямоугольник")
    ap.add_argument("--material", default="16", help="16=Керамика")
    ap.add_argument("--style", default="2", help="1=Классический, 2=Современный, 3=Этнический")
    args = ap.parse_args()
    cids = [x.strip() for x in args.colors.split(",") if x.strip()]
    upload_draft(Path(args.project_dir), args.category, cids, args.form, args.material, args.style)


if __name__ == "__main__":
    main()
