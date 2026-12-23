# 3ddd-tile-pipeline

Скилл для ИИ-агента: полный автоматический конвейер подготовки бесшовных PBR-плиток для 3ddd.ru — от 2 референсов и размера до готового архива `READY_3DDD`, карточки `3DDD_UPLOAD.txt`, рендеров и (по запросу) черновика на сайте.

В репозиторий выложены **сам скилл** и **все скрипты, которые он вызывает напрямую или по цепочке** (точные копии без модификаций).

## Установка скилла

Скопируйте `SKILL.md` и папку `scripts/` в:

```
C:\Users\<ИМЯ_ПОЛЬЗОВАТЕЛЯ>\.agents\skills\3ddd-tile-pipeline\
```

Либо укажите агенту путь к этой папке и скажите «Используй этот скилл».

## Карта вызовов (кто кого вызывает)

```
SKILL.md
├── scripts/sbs_tile_lib.py          → sbscooker.exe, sbsrender.exe (Adobe Substance 3D Designer)
├── scripts/tile_corona_factory.py
│   ├── 3dsmaxbatch.exe              → генерируемый MAXScript (встроен в код)
│   └── vendor/full-automat/pipeline.py  (--steps pack,card)
│       ├── vendor/full-automat/build_upload_card.py     (импорт, шаг card)
│       ├── vendor/packmodel/PackModel 3DDD Model.ms     (шаг pack, через pm3_worker.ms)
│       ├── vendor/full-automat/setup_cameras.py         (шаг cameras)
│       ├── vendor/blend2corona-v2/blend_to_corona_v2.cmd (шаг blend2corona)
│       │   ├── vendor/blend2corona-v2/blender_export.py
│       │   └── vendor/blend2corona-v2/max_import.py
│       └── vendor/stream-render/RenderFolder.bat        (шаг render)
│           └── vendor/stream-render/AutoRender.ms
├── scripts/upload_3ddd_draft.py     → Kimi WebBridge (черновик на 3ddd.ru/3dmodels/new: Chrome/Яндекс + Firefox)
└── vendor/full-automat/meta.template.json  (схема work/meta.json)
```

Шаг 5 (выгрузка черновика на 3ddd.ru) использует `scripts/upload_3ddd_draft.py` поверх локального демона `kimi-webbridge` (работает и в Chrome/Яндекс, и в Firefox; останавливается перед кнопкой «Отправить на модерацию»).

## Состав `vendor/`

| Папка | Оригинал на рабочем ПК | Назначение |
| --- | --- | --- |
| `full-automat/` | `D:\3DDD\###FULL-AUTOMAT\` | Оркестратор `pipeline.py`, генератор карточки, камеры, шаблон метаданных |
| `packmodel/` | `D:\3DDD\###УПАКОВЩИК\PackModel 3DDD Model.ms` | Упаковка в `READY_3DDD\<AssetName>.zip` (Max + FBX + OBJ + карты + matlib) |
| `blend2corona-v2/` | `D:\3DDD\###BLEND-to-CORONA-MAX-v2\` | Мост Blender → 3ds Max Corona (шаг `blend2corona` полного конвейера) |
| `stream-render/` | `D:\3DDD\###ПОТОЧНЫЙРЕНТЕР\` | Поточный рендер папки `.max` (шаг `render` полного конвейера) |

## Что нужно на машине

- Adobe Substance 3D Designer (`sbscooker.exe`, `sbsrender.exe`)
- Autodesk 3ds Max 2024 + Corona Renderer 13 (`CoronaLegacyMtl`), `3dsmaxbatch.exe`
- Python 3.10+ с `opencv-python`, `numpy`
- WinRAR (`WinRAR.exe`) — используется `PackModel 3DDD Model.ms`
- Папка интерьерных HDRI: `D:\HDRI\` (по умолчанию `wooden_studio_02_4k.exr`)

## Перенос на другой компьютер

Скрипты — **точные копии** рабочей версии, поэтому пути в них прописаны жёстко (`D:\3DDD\...`, `C:\Program Files\...`). Есть два варианта:

1. **Раскатать по тем же путям** (`D:\3DDD\###FULL-AUTOMAT\`, `D:\3DDD\###УПАКОВЩИК\`, `D:\3DDD\###BLEND-to-CORONA-MAX-v2\`, `D:\3DDD\###ПОТОЧНЫЙРЕНТЕР\`) — тогда ничего править не нужно.
2. **Перенаправить через переменные окружения** (поддерживаются оригиналами):
   - `FA_PACKMODEL_MS` — путь к `PackModel 3DDD Model.ms`
   - `FA_BLEND2CORONA_CMD` — путь к `blend_to_corona_v2.cmd`
   - `FA_RENDER_BAT` — путь к `RenderFolder.bat`
   - `MAXBATCH_EXE` — путь к `3dsmaxbatch.exe`
   - `BCB_SCRIPTS_DIR` — папка со скриптами Blend2Corona
   - `AR_SCENE_DIR` / параметры в `RenderFolder.bat` (`MASTER_MS`, `MAX_BATCH`)

   либо поправить константы вверху `scripts/sbs_tile_lib.py`, `scripts/tile_corona_factory.py` и `vendor/stream-render/RenderFolder.bat`.

Подробная шпаргалка по переносу скилла — в `README_ПЕРЕНОС.txt`, полное описание конвейера — в `SKILL.md`.
