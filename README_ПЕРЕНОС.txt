ПЕРЕНОС СКИЛЛА 3ddd-tile-pipeline НА ДРУГОЙ КОМПЬЮТЕР
======================================================

1. Скопируй папку `3ddd-tile-pipeline` в:
   C:\Users\<ИМЯ_ПОЛЬЗОВАТЕЛЯ>\.agents\skills\3ddd-tile-pipeline\
   (или просто укажи ИИ путь к этой папке и скажи: «Используй этот скилл»).

2. Что должно быть на новом ПК (или поправь пути в верхушке scripts\sbs_tile_lib.py и scripts\tile_corona_factory.py):
   - Adobe Substance 3D Designer (sbscooker.exe, sbsrender.exe)
   - Autodesk 3ds Max 2024 + Corona Renderer (3dsmaxbatch.exe)
   - D:\3DDD\###FULL-AUTOMAT\pipeline.py и D:\3DDD\###УПАКОВЩИК\PackModel 3DDD Model.ms
   - Папка с интерьерными HDRI: D:\HDRI\ (по умолчанию wooden_studio_02_4k.exr)
   - Python 3.10+ (библиотеки opencv-python, numpy)
