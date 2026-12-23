---
name: 3ddd-tile-pipeline
description: Полный автоматический конвейер подготовки бесшовных PBR-плиток для 3ddd.ru с минимальным расходом токенов: от 2 референсов (крупный план + интерьер) и размера до готовой папки READY_3DDD (процедурный SBS/SBSAR, 6 карт 2K, сцена 3ds Max 2024 CoronaLegacyMtl с настройкой любого цвета в 1 клик, чистый Box Editable Poly без диагональных рёбер, интерьерная HDRI из D:\HDRI, рендеры фас + клозапы на 3–4 ходовых цветах, архив PackModel и карточка 3DDD_UPLOAD.txt; при запросе — выгрузка черновика на 3ddd.ru до кнопки «Отправить на модерацию»). Использовать для создания плитки на 3ddd.ru, «фабрика плиток», «сделай плитку и упакуй на 3ddd».
---

# 3DDD Tile Factory — конвейер плиток для 3ddd.ru

**Версия навыка: 1** (24.12.2026)

Максимально быстрый и экономичный по токенам конвейер «от 2 фото → до готового архива, карточки, рендеров и черновика на 3ddd.ru».

## Готовые инструменты (переиспользовать, НЕ исследовать заново!)
- Библиотека сборки SBS/SBSAR + рендер 6 карт 2K: `scripts/sbs_tile_lib.py` (в папке этого скилла)
- Оркестратор Max 2024 + Corona + PackModel + Card + Renders: `scripts/tile_corona_factory.py` (в папке этого скилла)
- Существующие инструменты пользователя (не изменять):
  - `C:\Program Files\Adobe\Adobe Substance 3D Designer\sbscooker.exe` и `sbsrender.exe`
  - `C:\Program Files\Autodesk\3ds Max 2024\3dsmaxbatch.exe` + Corona 13 (`CoronaLegacyMtl`)
  - `D:\3DDD\###FULL-AUTOMAT\pipeline.py` (шаги `pack,card` → `PackModel 3DDD Model.ms` + `build_upload_card.py`)
  - Папка интерьерных HDRI: `D:\HDRI\` (по умолчанию `D:\HDRI\wooden_studio_02_4k.exr`)
- Для выгрузки черновика на 3ddd.ru (только если попросил пользователь): скилл `kimi-webbridge`.

---

## Жёсткие правила экономии токенов (соблюдать всегда!)
1. **Максимум 2–3 изображения на вход:** 1 крупный план плитки (рельеф/фактура/край) + 1 фото в интерьере. НЕ скачивать десятки картинок с сайта и НЕ листать весь PDF! Если дали ссылку — вытащить 2 нужных фото + габариты/названия цветов и остановиться.
2. **НЕ исследовать XML-формат Substance Designer:** все проверенные примитивы уже в `scripts/sbs_tile_lib.py`. Просто импортируй его и описывай только геометрию/рельеф/фактуру конкретной плитки.
3. **Формат `.sbs`:** всегда `formatVersion = "1.1.0.202502"` (совместимо и с SD 16.1, и с более старыми просмотрщиками).
4. **Рендер Substance:** всегда **одним вызовом** `sbsrender.exe` с флагом `--engine d3d11` (обходит баг записи Vulkan) и разрешением **2K (`2048×2048`, `$outputsize@11,11`)**, если пользователь не просил 4K.
5. **Строго 6 карт для CoronaLegacyMtl** (без `normal_gl`, `roughness`, `metallic`, `mask_tile_id`):
   1. `<AssetName>_BaseColor_Neutral.png` (sRGB, 8-bit) — светлая нейтральная база с микроразнотоном глазури для умножения на любой `CoronaColor`
   2. `<AssetName>_Glossiness.png` (linear, 8-bit) — сразу в `Reflection Glossiness`
   3. `<AssetName>_Normal_DX.png` (linear, DirectX) — в `CoronaNormal` (Gamma 1.0, `addGamma=false`, `flipgreen=false`)
   4. `<AssetName>_Height.png` (linear, **16-bit**) — в `Displacement`
   5. `<AssetName>_Mask_Tile.png` (linear, 8-bit) — маска плитки (белое) и затирки (чёрное)
   6. `<AssetName>_AO.png` (linear, 8-bit) — мягкий Ambient Occlusion швов и рельефа
6. **Максимум 1 проверочное превью** на 1K до финала; не читать длинные логи целиком (только последние 25 строк при ошибке).

---

## Пошаговый конвейер (выполнять без лишних пауз)

### Шаг 0. Структура папки проекта (`<PROJECT_DIR>`)
Создать:
- `<PROJECT_DIR>\ref\` — только 2–3 входных референса (исходные файлы пользователя не трогать)
- `<PROJECT_DIR>\work\maps\` — ровно 6 финальных 2K-карт
- `<PROJECT_DIR>\work\sbs\` — `<AssetName>.sbs`, `<AssetName>.sbsar`, скрипт генерации `build_<slug>.py`
- `<PROJECT_DIR>\work\meta.json` — по схеме `D:\3DDD\###FULL-AUTOMAT\meta.template.json`
- `<PROJECT_DIR>\work\tile_config.json` — параметры для `tile_corona_factory.py`
- `<PROJECT_DIR>\READY_3DDD\` — итог для 3ddd.ru (`<AssetName>.zip`, `3DDD_UPLOAD.txt`, `renders\`)

### Шаг 1. Анализ плитки + `meta.json` и `tile_config.json`
По 2 референсам и описанию зафиксировать:
- **Физический размер 1 плитки** (например `5×40 см`), **раскладку** (прямая / разбежка / ёлочка / вертикаль / горизонталь) и **реальный размер бесшовного квадрата `wall_size_cm`** (кратно плитке, обычно `100–200 см`, напр. `160×160 см` для 5×40).
- **Рельеф и кромки:** плоская или 3D-рельеф (рёбра, фацет, волны), ширина шва (мм), глубина шва и полная амплитуда `displacement_max_cm` (обычно `0.15–0.25 см` для плоской плитки и `0.40–0.65 см` для рельефной).
- **Поверхность:** глянец (`Glossiness ~ 0.85–0.94`), сатин/шёлковый мат (`0.60–0.68`), грубый мат (`0.35–0.50`), затирка (`0.12–0.18`), `fresnel_ior = 1.52`.
- **3–4 ходовых цвета коллекции** (RGB плитки + RGB затирки) для `work\tile_config.json`:
  ```json
  {
    "asset_name": "Equipe_Hopp_Bro_5x40",
    "wall_size_cm": 160.0,
    "displacement_max_cm": 0.50,
    "hdri_path": "D:\\HDRI\\wooden_studio_02_4k.exr",
    "hdri_u_offset": 0.42,
    "hdri_mult": 1.45,
    "fresnel_ior": 1.52,
    "ao_amount": 0.22,
    "render_size": 1600,
    "pass_limit": 12,
    "colors": [
      {"name": "White", "tile_rgb": [244, 240, 236], "grout_rgb": [224, 220, 215], "closeup": true},
      {"name": "Sand",  "tile_rgb": [210, 200, 182], "grout_rgb": [192, 182, 165], "closeup": false},
      {"name": "Green", "tile_rgb": [121, 149, 134], "grout_rgb": [112, 135, 122], "closeup": true},
      {"name": "Terra", "tile_rgb": [165, 107,  88], "grout_rgb": [145,  95,  80], "closeup": false}
    ]
  }
  ```
- В `work\meta.json` обязательно:
  - `asset_name` строго латиницей (`^[A-Za-z0-9_&-]+$`).
  - `description_ru` на русском: указать размер плитки, рельеф/отделку, реальный размер текстурного квадрата (см) и прямо отметить, что **цвет плитки и цвет затирки легко меняются в 1 клик через `CoronaColor` (`TILE_COLOR_EDIT_ME` / `GROUT_COLOR_EDIT_ME`) в материале `CoronaLegacyMtl`**.
  - `tags_ru`: ровно 6–8 русских тегов (плитка, керамика, бренд, рельеф/фактура, ванная, кухня, фартук, стена).

### Шаг 2. Генерация `.sbs` / `.sbsar` и 6 карт 2K в Substance Designer
1. Написать компактный скрипт `work\sbs\build_<slug>.py`, импортируя `sbs_tile_lib.py` из папки скилла.
2. Помнить технические правила `sbs_tile_lib.py`:
   - Все `compInstance` (шумы `perlin_noise`, `clouds_2`, `bnw_spots_2`) **обязательно** создаются через `make_comp_instance(..., out_identifier="output")` (иначе выход чёрный).
   - AO считать аналитически/мультитапом в `pixelprocessor` из 16-bit Height (быстро и без багов `hbao.sbs`).
   - В `BaseColor_Neutral` **не запекать освещение** (только лёгкий разнотон глазури вокруг `0.98`, чтобы корректно умножался на любой `CoronaColor`).
3. Собрать `.sbs` → вызвать `cook_and_render_corona_maps(..., size_exp=10)` для 1K-проверки → склеить **1 диагностическую картинку** (2×2 тайлинг + крупный план рельефа) и посмотреть через `read`.
4. После подтверждения геометрии и бесшовности вызвать `cook_and_render_corona_maps(..., size_exp=11)` → 6 финальных 2K-карт в `work\maps\`.

### Шаг 3. 3ds Max 2024 + CoronaLegacyMtl + Упаковка + Карточка + Рендеры
1. Проверить, что интерактивный `3dsmax.exe` не открыт (иначе сбой batch).
2. Запустить оркестратор (рендер 6 кадров в Corona занимает ~5–8 минут — ставить таймаут ≥ 600 с или запускать в фоне):
   ```powershell
   python "C:\Users\asrock\.agents\skills\3ddd-tile-pipeline\scripts\tile_corona_factory.py" "<PROJECT_DIR>" --steps max,pack,card,render
   ```
   Что происходит автоматически:
   - **`max`**: создаёт `Box (160×4×160 см)` → `Editable Poly` (**без диагональных рёбер**, чистые квады, `UVW Map` Box в реальный размер), настраивает `CoronaLegacyMtl` с `TILE_COLOR_EDIT_ME` / `GROUT_COLOR_EDIT_ME`, `CoronaNormal` (DirectX, Gamma 1.0), `Glossiness`, `Displacement` (16-bit Height), сохраняет чистую сцену `work\<AssetName>_Corona\<AssetName>_CoronaLegacy.max` (без камер/света — специально для PackModel) и сцену с камерами и цветной интерьерной HDRI (`D:\HDRI\wooden_studio_02_4k.exr`) `work\render_scene\<AssetName>_Render.max`.
   - **`pack`**: вызывает `D:\3DDD\###FULL-AUTOMAT\pipeline.py --steps pack --max-file ...` → `READY_3DDD\<AssetName>.zip` (Max 2021 + FBX 2009 + OBJ + maps + matlib).
   - **`card`**: вызывает `pipeline.py --steps card` → `READY_3DDD\3DDD_UPLOAD.txt`.
   - **`render`**: рендерит 3–4 ходовых цвета:
     - **Фас (по нормали к стене)** — кадр на 100% заполнен плиткой, без серых полей;
     - **Клозапы под углом (~45°)** — живые блики и отражения цветной интерьерной HDRI на рёбрах и глазури.
   - Создаёт ярлыки `1_Открыть_сцену_плитки.bat` и `2_Перерендерить_цвета.bat` в корне проекта.

### Шаг 4. Визуальная приёмка
1. Посмотреть через `read` главный рендер (`01_*_Front.jpg`) и клозап (`01_*_Closeup.jpg`):
   - нет ли полей/фона на фас-рендере;
   - читаются ли рельеф, швы, фаски и игра бликов;
   - нет ли шва повтора текстуры.
2. Проверить наличие и размер `READY_3DDD\<AssetName>.zip` (≤ 200 МБ) и содержимое `READY_3DDD\3DDD_UPLOAD.txt`.

### Шаг 5. Выгрузка черновика на 3ddd.ru (только если просит пользователь)
1. Проверить статус Kimi WebBridge (`~/.kimi-webbridge/bin/kimi-webbridge.exe status`; при необходимости запустить `start`).
2. Вызвать готовый универсальный скрипт (работает и в Chrome/Яндекс, и в Firefox — сам прикрепляет и 30–100 МБ `.zip`, и все рендеры ≥ 1500×1500 px через `DataTransfer`):
   ```powershell
   python "C:\Users\asrock\.agents\skills\3ddd-tile-pipeline\scripts\upload_3ddd_draft.py" "<PROJECT_DIR>" --category 69 --colors "13,1,8" --form 1 --material 16 --style 2
   ```
   - URL формы загрузки на 3ddd.ru: `https://3ddd.ru/3dmodels/new`
   - Категория `69` = *Материалы → Кафель, плитка* (`62` = *Текстуры → Кафель, Плитка*).
   - Рендеры для 3ddd.ru строго **≥ 1500×1500 px** (в `tile_corona_factory.py` по умолчанию `1600×1600`).
   - Скрипт заполняет все поля, прикрепляет архив и рендеры и **ОСТАНАВЛИВАЕТСЯ перед кнопкой «Отправить на модерацию»** (НЕ нажимает её!). Передать управление пользователю.

---

## Диагностика частых проблем
- **`sbsrender` с Vulkan даёт ошибку `Result cannot be saved` (код 303):** всегда передавать `--engine d3d11`.
- **Чёрный выход из noise-ноды в SBS:** забыли `<outputBridgings>` в `compInstance` (используй `make_comp_instance` из `sbs_tile_lib.py`).
- **Ошибка просмотра SBS «Application is too old»:** проверь `formatVersion = "1.1.0.202502"`.
- **Сбой `3dsmaxbatch` за 2–10 с с кодом `-1`:** конфликт со старым процессом `3dsmax.exe`; закрыть процесс и повторить шаг.
- **Серые полосы по краям на Front-рендере:** уменьшить дистанцию `01_Front` (должна быть `~1.03 × wall_size_cm` при `FOV=38°`).
