-- PackModel 3DDD Auto 4.0 | Based on Prepare Model 3DDD by MastaMan
-- Drop into Max. Optional settings: PackModel 3DDD Auto.ms.ini / [SETTINGS]
-- All destructive edits are confined to a private 3dsmaxbatch scene.
(
local scriptPath = getThisScriptFilename()
local job = getFilenamePath scriptPath
local io = dotNetClass "System.IO.File"
local dirs = dotNetClass "System.IO.Directory"
local ini = scriptPath + ".ini"
local worker = (filenameFromPath scriptPath == "pm3_worker.ms" and maxOps.isInNonInteractiveMode() and io.Exists (job+"source.max"))
fn pm3Setting key fallback = (
    local val = getINISetting ini "SETTINGS" key
    if val == "" then fallback else val
)
fn pm3Enabled key fallback:"true" = (toLower (pm3Setting key fallback) == "true")
local rx = dotNetClass "System.Text.RegularExpressions.Regex"
local warnings = #()
fn warnOnce text = (appendIfUnique warnings text)
fn numbered prefix n = (prefix + (formattedPrint n format:"03d"))
fn checkName s = (
    if not (rx.IsMatch s "^[A-Za-z0-9_&-]+$") do throw ("Недопустимое имя: " + s)
)
fn ensureFile path = (
    if not (io.Exists path) or (getFileSize path) < 1 do throw ("Нет файла: " + path)
)
fn pm3Status text = (
    format "[3DDD] %\n" text
    io.WriteAllText (job+"step.txt") text
)
fn startProcess exe args folder = (
    local p = dotNetObject "System.Diagnostics.Process"
    p.StartInfo.FileName = exe
    p.StartInfo.Arguments = args
    p.StartInfo.WorkingDirectory = folder
    p.StartInfo.UseShellExecute = false
    p.StartInfo.CreateNoWindow = true
    if not (p.Start()) do throw ("Не запущен " + exe)
    p
)
fn bounds parts = (
    local lo = parts[1].min, hi = parts[1].max
    for obj in parts do (
        local a = obj.min, b = obj.max
        for k = 1 to 3 do (
            if a[k] < lo[k] do lo[k] = a[k]
            if b[k] > hi[k] do hi[k] = b[k]
        )
    )
    #(lo,hi)
)
fn modelParts = (
    local roots = #(), sets = #(), best = 0, score = -1.0
    for obj in geometry where (classOf obj != Targetobject and canConvertTo obj Editable_Poly) do (
        local root = obj
        while isGroupMember root and root.parent != undefined do root = root.parent
        if isGroupHead root or classof obj.baseObject == Editable_Poly do (
            if appendIfUnique roots root do append sets #()
            append sets[findItem roots root] obj
        )
    )
    for i=1 to roots.count do (
        local bb = bounds sets[i]
        local dim = bb[2]-bb[1]
        local weight = dim.x + dim.y + dim.z
        if isGroupHead roots[i] do weight += 10000000.0
        if weight > score do (score = weight; best = i)
    )
    if best == 0 do throw "Не найден Editable Poly или группа модели."
    if roots.count > 1 do warnOnce ("Кандидатов на упаковку: "+(roots.count as string)+". Выбран: "+roots[best].name+". Проверьте состав модели.")
    if sets[best].count > 6 do warnOnce "В группе более 6 деталей. Для сета проверьте число самостоятельных моделей."
    sets[best]
)
fn resolveMap path base = (
    local leaf = filenameFromPath path
    local candidates = #(path, base+path, base+leaf, base+"maps\\"+leaf)
    if (dotNetClass "System.IO.Path").IsPathRooted path == false do candidates = #(base+path,base+leaf,base+"maps\\"+leaf,path)
    for f in candidates where io.Exists f do return ((dotNetClass "System.IO.Path").GetFullPath f)
    local f = mapPaths.getFullFilePath leaf
    if f != undefined and io.Exists f then f else ""
)
fn textures parts base = (
    local seen = #(), maps = #(), missing = ""
    for obj in parts where obj.material != undefined do (
        for cls in #(Bitmaptexture,CoronaBitmap) where cls != undefined do (
            for tex in (getClassInstances cls target:obj.material) where appendIfUnique seen tex do (
                local path = tex.filename
                if path != undefined and path != "" do (
                    local src = resolveMap path base
                    if src == "" then missing += obj.material.name + " / " + path + "\n" else append maps #(tex,src)
                )
            )
        )
    )
    if missing != "" do throw ("Текстуры не найдены:\n"+missing)
    maps
)
fn copyMaps maps folder label = (
    local keys = #(), names = #()
    for pair in maps do (
        local src = pair[2], key = toLower src
        if appendIfUnique keys key do (
            local ext = toLower (getFilenameType src)
            if not (rx.IsMatch ext @"^\.[a-z0-9]+$") do throw ("Расширение текстуры: "+src)
            local stem = if pm3Enabled "RENAME_TEXTURES" then numbered (label+"_tex_") keys.count else getFilenameFile src
            checkName stem
            local leaf = stem + ext
            if io.Exists (folder+leaf) do throw ("Совпадают имена текстур: "+leaf)
            io.Copy src (folder+leaf)
            ensureFile (folder+leaf)
            append names leaf
        )
        local tex = pair[1], leaf = names[findItem keys key]
        local refName = if classOf tex == Bitmaptexture then leaf else "maps\\"+leaf
        tex.filename = refName
        if tex.filename != refName do throw ("Не удалось очистить путь: "+tex.filename)
    )
)
-- One identity table per scene: an instanced material keeps its number in every slot.
fn prepareTree m seen counters isTex = (
    if m == undefined or not (appendIfUnique seen m) do return false
    local cls = classOf m
    local key = rx.Replace (toLower (cls as string)) "[^a-z0-9]" ""
    if rx.IsMatch key "^(missing|complexfresnel|bercon|siger|multitexture|colorcorrect(map)?$)" do throw ("Недопустимый или отсутствующий плагин: "+(cls as string)+" / "+m.name)
    local kind = if isTex then 3 else if cls == Multimaterial then 2 else 1
    counters[kind] += 1
    if isTex or pm3Enabled "MATERIAL_NAMES" do m.name = numbered #("mat_","multi_","map_")[kind] counters[kind]
    checkName m.name
    if cls == Multimaterial then (
        for i = 1 to m.materialList.count do (
            local sub = m.materialList[i]
            prepareTree sub seen counters false
            m.names[i] = if sub == undefined then "" else sub.name
        )
    ) else if not isTex do (
        for i = 1 to getNumSubMtls m do prepareTree (getSubMtl m i) seen counters false
    )
    for i = 1 to getNumSubTexmaps m do prepareTree (getSubTexmap m i) seen counters true
    true
)
fn auditMesh obj = (
    local openCount = (polyop.getOpenEdges obj).numberSet, ngons = 0, badFaces = 0
    local increasing = #{}, decreasing = #{}, inconsistent = #{}
    local ids = #{}
    for f = 1 to polyop.getNumFaces obj do (
        ids[polyop.getFaceMatID obj f] = true
        local verts = polyop.getFaceVerts obj f, edges = polyop.getFaceEdges obj f
        if verts.count > 4 do ngons += 1
        if (polyop.getFaceArea obj f) <= 0 do badFaces += 1
        -- Adjacent faces should traverse their shared edge in opposite directions.
        for k = 1 to verts.count do (
            local nextK = if k == verts.count then 1 else k+1
            local direction = if verts[k] < verts[nextK] then increasing else decreasing
            if direction[edges[k]] do inconsistent[edges[k]] = true
            direction[edges[k]] = true
        )
    )
    local prefix = obj.name+": "
    if openCount > 0 do warnOnce (prefix+"открытых рёбер: "+(openCount as string)+". Проверьте границы поверхностей.")
    if ngons > 0 do warnOnce (prefix+"полигонов с 5 и более сторонами: "+(ngons as string))
    if badFaces > 0 do warnOnce (prefix+"граней нулевой площади: "+(badFaces as string))
    if inconsistent.numberSet > 0 do warnOnce (prefix+"проверьте ориентацию нормалей на рёбрах: "+(inconsistent.numberSet as string))
    if not (polyop.getMapSupport obj 1) or (polyop.getNumMapVerts obj 1) == 0 do warnOnce (prefix+"отсутствует UV-канал 1")
    ids
)
fn firstProp m props = (
    for p in props where isProperty m p do (
        local val = getProperty m p
        if val != undefined do return val
    )
    undefined
)
fn baseBitmap tex seen = (
    if tex == undefined or not (appendIfUnique seen tex) do return undefined
    if classOf tex == Bitmaptexture or classOf tex == CoronaBitmap do return tex
    for i = 1 to getNumSubTexmaps tex do (
        local b = baseBitmap (getSubTexmap tex i) seen
        if b != undefined do return b
    )
    undefined
)
-- Only called after the original shaded MAX and material library have been saved.
fn exportMaterial m sources simple mapRoot = (
    if m == undefined do return undefined
    local idx = findItem sources m
    if idx > 0 do return simple[idx]
    local outMat = if classOf m == Multimaterial then m else standardMaterial name:m.name
    append sources m
    append simple outMat
    if classOf m == Multimaterial then (
        -- Retain materialIDList, including non-contiguous and reordered IDs.
        for i = 1 to m.materialList.count where m.materialList[i] != undefined do (
            m.materialList[i] = exportMaterial m.materialList[i] sources simple mapRoot
        )
    ) else (
        local base = m, seen = #()
        while getNumSubMtls base > 0 and appendIfUnique seen base do (
            local child = getSubMtl base 1
            if child == undefined do exit
            base = child
        )
        local c = firstProp base #(#base_color,#baseColor,#colorDiffuse,#diffuse,#diffuseColor,#color)
        if classOf c == Color then outMat.diffuse = c else warnOnce (m.name+": проверьте базовый цвет в экспорте")
        local tex = firstProp base #(#base_color_map,#baseColorMap,#texmapBase,#texmapBaseColor,#texmapDiffuse,#diffuseMap)
        local active = firstProp base #(#base_color_map_on,#texmapBaseOn,#texmapDiffuseOn,#diffuseMapEnable)
        if tex != undefined and active != false do (
            local b = baseBitmap tex #()
            if b != undefined and b.filename != "" then (
                local leaf = filenameFromPath b.filename
                local exportBitmap = Bitmaptexture filename:(mapRoot+leaf)
                outMat.diffuseMap = exportBitmap
                outMat.diffuseMapEnable = true
            ) else warnOnce (m.name+": процедурную карту нужно проверить в экспорте")
        )
    )
    outMat
)
fn prepareExport parts mapRoot = (
    local sources = #(), simple = #(), expected = #()
    for obj in parts do (
        local ids = auditMesh obj
        local m = exportMaterial obj.material sources simple mapRoot
        obj.material = m
        if m == undefined then warnOnce (obj.name+": нет материала") else (
            for id in ids do (
                local sub = m
                if classOf m == Multimaterial do (
                    local slot = findItem m.materialIDList id
                    sub = if slot == 0 then undefined else m.materialList[slot]
                )
                if sub == undefined then warnOnce (obj.name+": пустой Material ID "+(id as string)) else appendIfUnique expected sub.name
            )
        )
    )
    expected
)
fn checkFBX path = (
    local stream = fopen path "rb"
    local header = readString stream
    fseek stream 23 #seek_set
    local version = readLong stream #unsigned
    fclose stream
    if not (matchPattern header pattern:"Kaydara FBX Binary*") or version != 6100 do throw "Экспортёр не записал бинарный FBX 2009 (6100)"
)
fn checkOBJ path expected folder = (
    local mtl = (getFilenamePath path)+(getFilenameFile path)+".mtl"
    ensureFile mtl
    local used = #(), declared = #(), libText = stringStream ""
    local stream = openFile path mode:"rt"
    while not eof stream do (
        local line = readLine stream
        if matchPattern line pattern:"usemtl *" do appendIfUnique used (trimRight (substring line 8 -1))
    )
    close stream
    for line in (io.ReadAllLines mtl) do (
        local entry = trimLeft line
        if matchPattern entry pattern:"newmtl *" do appendIfUnique declared (trimRight (substring entry 8 -1))
        if matchPattern entry pattern:"map_Kd *" do (
            local leaf = filenameFromPath (trimRight (substring entry 8 -1))
            ensureFile (folder+"maps\\"+leaf)
            line = "\tmap_Kd ../maps/"+leaf
        )
        format "%\n" line to:libText
    )
    io.WriteAllText mtl (libText as string)
    for matName in expected where findItem used matName == 0 or findItem declared matName == 0 do throw ("OBJ/MTL: не сохранился материал "+matName)
    format "[3DDD] OBJ/MTL: %\n" used
)
fn boxTrick obj = (
    resetXForm obj
    collapseStack obj
    convertToPoly obj
    local b = convertToPoly (box())
    b.transform = obj.transform
    b.name = obj.name
    b.wireColor = obj.wireColor
    b.material = obj.material
    setUserPropBuffer b (getUserPropBuffer obj)
    polyop.deleteFaces b #{1..6}
    local faces = polyop.getNumFaces obj
    polyop.attach b obj
    if faces == 0 or faces != polyop.getNumFaces b do throw "Box Trick: изменилось число граней"
    setUserProp b "xform" true
    setUserProp b "boxtrick" true
    b
)
fn renderTag rendererName = (
    case of (
        (matchPattern rendererName pattern:"*corona*"): "_corona"
        (matchPattern rendererName pattern:"*v*ray*"): "_vray"
        (matchPattern rendererName pattern:"*scanline*"): "_scanline"
        (matchPattern rendererName pattern:"*mental*ray*"): "_mentalray"
        (matchPattern rendererName pattern:"*iray*"): "_iray"
        default: ""
    )
)
fn pack = (
    local dest = io.ReadAllText (job+"destination.txt")
    local rar = pm3Setting "WINRAR" @"C:\Program Files\WinRAR\WinRAR.exe"
    if not (io.Exists rar) do rar = @"C:\Program Files (x86)\WinRAR\WinRAR.exe"
    ensureFile rar
    local label = io.ReadAllText (job+"name.txt")
    checkName label
    local archive = dest+label+".zip", suffix = 1
    local stem = label
    while io.Exists archive or io.Exists (dest+label+"_check.txt") do (suffix+=1; label=stem+"_"+(suffix as string); archive=dest+label+".zip")
    pm3Status "Проверка модели и карт"
    local parts = modelParts()
    local maps = textures parts (io.ReadAllText (job+"base.txt"))
    local rendererName = (classof renderers.current) as string
    local tag = if pm3Enabled "POSTFIX" then renderTag rendererName else ""
    local year = (maxVersion())[8]-3
    if year >= 2023 do throw "Для 3DDD нужен 3ds Max, способный сохранить файл 2022 или более ранней версии."
    if not (pm3Enabled "FORMAT_FBX" or pm3Enabled "FORMAT_OBJ") do throw "Нужно включить экспорт FBX или OBJ"
    local folder = job+label+"\\"
    dirs.CreateDirectory (folder+"maps")
    dirs.CreateDirectory (folder+"export")
    copyMaps maps (folder+"maps\\") label
    pm3Status "Reset XForm / Box Trick"
    local heads = for h in objects where isGroupHead h and not isGroupMember h collect h
    for h in heads where isValidNode h do explodeGroup h
    for obj in parts do obj.parent = undefined
    parts = for obj in parts collect boxTrick obj
    local lib = materialLibrary(), polys = 0, counters = #(0,0,0), materialSeen = #()
    for obj in parts do (
        if pm3Enabled "RENAME_OBJECTS" do obj.name = uniqueName (label+"_")
        checkName obj.name
        polys += polyop.getNumFaces obj
        if obj.material != undefined and findItem lib obj.material == 0 do (
            append lib obj.material
        )
        prepareTree obj.material materialSeen counters false
    )
    local bb = bounds parts
    local dim = bb[2]-bb[1]
    local centerPt = (bb[2]+bb[1])*0.5
    centerPt.z = bb[1].z
    for obj in parts do move obj (-centerPt)
    local head = group parts name:label
    head.pivot = [0,0,0]
    local nodes = parts + #(head)
    if pm3Enabled "REMOVE_LAYERS" do for obj in nodes do (LayerManager.getLayer 0).addNode obj
    if pm3Enabled "ADD_MATLIB" and lib.count > 0 do (
        dirs.CreateDirectory (folder+"matlib")
        local matPath = folder+"matlib\\"+label+tag+".mat"
        saveTempMaterialLibrary lib matPath
        ensureFile matPath
    )
    pm3Status "3ds Max / очистка сцены"
    local scene = folder+label+"_"+(year as string)+tag+".max"
    local tempScene = job+"model.max"
    saveNodes nodes tempScene quiet:true
    ensureFile tempScene
    local count = nodes.count
    local rendererClass = classof renderers.current
    resetMaxFile #noPrompt
    mergeMAXFile tempScene #select #mergedups #renameMtlDups #noRedraw quiet:true
    if objects.count != count do throw "Неверное число объектов после Merge"
    renderers.current = rendererClass()
    saveMaxFile scene saveAsVersion:year quiet:true
    ensureFile scene
    pm3Status "Проверка сетки и подготовка материалов экспорта"
    for h in (objects as array) where isValidNode h and isGroupHead h do explodeGroup h
    local exportParts = for obj in geometry where classOf obj != Targetobject collect obj
    if exportParts.count != count-1 do throw "Потеря геометрии при разгруппировке"
    local expected = prepareExport exportParts (folder+"maps\\")
    local formats = "3ds Max "+(year as string)
    for ext in #("FBX","OBJ","3DS") where pm3Enabled ("FORMAT_"+ext) fallback:(if ext=="3DS" then "false" else "true") do (
        pm3Status ("Экспорт " + ext)
        local outPath = folder+"export\\"+label+tag+"."+toLower ext
        if ext == "FBX" do (
            pluginManager.loadClass FBXEXP
            FBXExporterSetParam "ASCII" false
            FBXExporterSetParam "EmbedTextures" false
            local result = FBXExporterSetParam "FileVersion" "FBX200900"
            format "[3DDD] FBX200900: % (%)\n" result (classOf result)
            if (toLower (result as string)) != "ok" do throw "Экспортёр не поддерживает FBX 2009"
        )
        select exportParts
        if not (exportFile outPath #noPrompt selectedOnly:true) do throw ("Не выполнен экспорт "+ext)
        ensureFile outPath
        if ext == "FBX" do checkFBX outPath
        if ext == "OBJ" do checkOBJ outPath expected folder
        formats += ", "+(if ext == "FBX" then "FBX 2009" else ext)
    )
    local info = stringStream ""
    format "Name: %\nVersion: %\nUnits: %\nDimension: % x % x %\nPolys: %\nXForm: Yes\nBox Trick: Yes\nModel Parts: %\nRender: %\nFormats: %\n" label year (trimLeft (units.SystemType as string) "#") dim.x dim.y dim.z polys (count-1) rendererName formats to:info
    io.WriteAllText (folder+"info.txt") (info as string)
    local description = info as string
    case (renderTag rendererName) of (
        "_corona": description += "\nДля Corona render, рекомендуется поставить версию не ниже 1.5, так как glossiness материалов настроена с учетом PBR."
        "_vray": description += "\nКто работает в V-Ray версии ниже, чем 3.1 будьте внимательны, в материалах в разделе BRDF стоит Microfaset GTR (GGX). Если ваша версия старше, чем 3.1, поле BRDF будет пустым. Выберите Blinn, Phong или Ward – что для вас предпочтительней."
    )
    io.WriteAllText (job+"info.txt") description
    pm3Status "WinRAR / проверка архива"
    local proc = startProcess rar ("a -afzip -r -ibck -inul -t -m5 result.zip "+label) job
    proc.WaitForExit()
    if proc.ExitCode != 0 do throw ("WinRAR: код "+(proc.ExitCode as string))
    ensureFile (job+"result.zip")
    if (dotNetObject "System.IO.FileInfo" (job+"result.zip")).Length > 200000000 do throw "Архив превышает 200 МБ"
    dirs.CreateDirectory dest
    if warnings.count > 0 do (
        local report = stringStream ""
        for msg in warnings do format "%\n" msg to:report
        io.WriteAllText (job+"warnings.txt") (report as string)
        io.Copy (job+"warnings.txt") (dest+label+"_check.txt")
    )
    io.Move (job+"result.zip") archive
    io.WriteAllText (job+"ok.txt") archive
    format "[3DDD] OK %\n" archive
)
fn launch = (
    if maxFilePath == "" or maxFileName == "" do throw "Перед упаковкой сохраните сцену в файл .max."
    local exe = (getDir #maxroot)+"3dsmaxbatch.exe"
    ensureFile exe
    local parts = modelParts()
    textures parts maxFilePath
    local now = (dotNetClass "System.DateTime").Now
    local label = "Model" + (now.ToString "HHmm" (dotNetClass "System.Globalization.CultureInfo").InvariantCulture)
    job = (dotNetClass "System.IO.Path").GetTempPath()+"pm3_"+((dotNetClass "System.Guid").NewGuid()).ToString()+"\\"
    dirs.CreateDirectory job
    local runner = job+"pm3_worker.ms"
    io.Copy scriptPath runner
    if io.Exists ini do io.Copy ini (runner+".ini")
    io.WriteAllText (job+"name.txt") label
    io.WriteAllText (job+"destination.txt") (maxFilePath+"3DDD\\")
    io.WriteAllText (job+"base.txt") maxFilePath
    local src = job+"source.max"
    if not (saveMaxFile src quiet:true clearNeedSaveFlag:false useNewFile:false) do throw "Не удалось сохранить копию сцены"
    local args = "\""+runner+"\" -sceneFile \""+src+"\" -listenerLog \""+job+"listener.log\""
    local proc = startProcess exe args job
    if maxOps.isInNonInteractiveMode() do (
        proc.WaitForExit()
        format "[3DDD] Batch %\n" job
        if io.Exists (job+"error.txt") do throw (io.ReadAllText (job+"error.txt"))
        ensureFile (job+"ok.txt")
        return true
    )
    local watcher = dotNetObject "System.Windows.Forms.Timer"
    watcher.Interval = 600
    watcher.Tag = proc
    fn tick sender arg = (
        local data = sender.Tag, dir = data.StartInfo.WorkingDirectory, files = dotNetClass "System.IO.File"
        if data.HasExited then (
            sender.Stop()
            sender.Dispose()
            if files.Exists (dir+"ok.txt") then (
                local archive = files.ReadAllText (dir+"ok.txt")
                local report = files.ReadAllText (dir+"info.txt")
                local note = if files.Exists (dir+"warnings.txt") then files.ReadAllText (dir+"warnings.txt") else ""
                format "%\n%\n" report archive
                try(setClipBoardText report)catch()
                try((dotNetClass "System.IO.Directory").Delete dir true)catch()
                displayTempPrompt ("3DDD: "+archive) 5000
                shellLaunch "explorer.exe" ("/select,\""+archive+"\"")
                if note != "" do messageBox ("ZIP создан. Полный отчёт рядом с архивом.\n\n"+(substring note 1 900)) title:"3DDD Pack — проверьте модель"
            ) else (
                local msg = if files.Exists (dir+"error.txt") then files.ReadAllText (dir+"error.txt") else "Ошибка 3ds Max Batch"
                messageBox (msg+"\n"+dir) title:"3DDD Pack"
            )
        ) else try(displayTempPrompt ("3DDD: "+files.ReadAllText (dir+"step.txt")) 1000)catch()
    )
    dotNet.addEventHandler watcher "Tick" tick
    dotNet.setLifetimeControl watcher #dotnet
    watcher.Start()
    displayTempPrompt "3DDD: запуск 3ds Max Batch..." 15000
)
try (if worker then pack() else launch()) catch (
    local err = getCurrentException()
    format "[3DDD] ERROR %\n%\n" err (getCurrentExceptionStackTrace())
    if worker then io.WriteAllText (job+"error.txt") err else if not maxOps.isInNonInteractiveMode() do messageBox err title:"3DDD Pack"
)
)

