/*  AutoRender | 3ds Max 2024 / Corona 13. Launch with RenderFolder.bat.
    All edits happen in a disposable batch session. No save after the backup. */
struct ARQuality (noisePct, seconds, passes, directOnly)
struct ARConfig (
    hdriFolder = @"D:\HDRI",
    hdriName = "monochrome_studio_04_4k.exr",
    size = 1600,                    -- square; Max pixel aspect = 1.0
    qualityModel = (ARQuality noisePct:4.0 seconds:180 passes:0 directOnly:false),
    qualityMesh  = (ARQuality noisePct:0.0  seconds:60  passes:1 directOnly:true),
    qualityUV    = (ARQuality noisePct:0.0  seconds:60  passes:1 directOnly:true),
    wirePixels = 0.8,               -- polygon edges, not hidden triangulation
    checkerTiling = 8.0,            -- U and V; standard Checker, channel 1
    boxIfNoUV = true,               -- only if channel 1 is absent/collapsed; see log
    wholeObjectCameras = #("Camera_Product"), -- optional name patterns for full catalog views
    fitCoverage = 0.90,             -- 5% minimum border on each side of a full view
    jpegBackground = #(235,235,235), -- normal JPEG; the extra _Black.jpg always uses RGB 0,0,0
    jpegQuality = 94
)

-- Ordinal, case-insensitive natural sort, without a 32-bit numeric suffix limit.
-- Exact spelling and the persistent node handle break ties, even for duplicate names.
fn ARCompareCameras a b = (
    local rx=dotNetClass "System.Text.RegularExpressions.Regex", sc=dotNetClass "System.StringComparer"
    local x=rx.Matches a.name "[0-9]+|[^0-9]+", y=rx.Matches b.name "[0-9]+|[^0-9]+"
    local cmp=0
    for i=0 to (amin x.Count y.Count)-1 while cmp==0 do (
        local u=(x.Item[i]).Value, v=(y.Item[i]).Value
        if (rx.IsMatch u "^[0-9]") and (rx.IsMatch v "^[0-9]") then (
            u=trimLeft u "0"; v=trimLeft v "0"
            cmp=u.count-v.count
            if cmp==0 do cmp=sc.Ordinal.Compare u v
        ) else cmp=sc.OrdinalIgnoreCase.Compare u v
    )
    if cmp==0 do cmp=x.Count-y.Count
    if cmp==0 do cmp=sc.Ordinal.Compare a.name b.name
    if cmp==0 do cmp=if a.handle<b.handle then -1 else if a.handle>b.handle then 1 else 0
    cmp
)

struct ARWorker (
    cfg, src, outDir, jobDir, backup, logFile, r,
    io=(dotNetClass "System.IO.File"), fs=(dotNetClass "System.IO.Path"),
    env=(dotNetClass "System.Environment"),
    framesSaved=0, errors=0, dirty=false, sceneAR=1.0, xLights=#(),

    fn logLine msg = (
        local stamp=(dotNetClass "System.DateTime").Now.ToString "yyyy-MM-dd HH:mm:ss"
        local line=stamp+"  ["+(filenameFromPath src)+"] "+msg
        io.AppendAllText logFile (line+"\r\n"); format "%\n" line
    ),
    fn pulse seconds = io.WriteAllText (fs.Combine jobDir "budget.txt") (seconds as string),
    fn noteError label msg = (errors+=1; logLine ("ERROR "+label+" | "+msg)),

    -- Every write has an undo record. Three scopes: scene, camera, single pass.
    fn put book obj prop val optional:false = (
        if isProperty obj prop then (
            local old=getProperty obj prop
            if old!=val do (append book #(obj,prop,old); setProperty obj prop val)
        ) else if not optional do throw ("Missing property "+(prop as string)+" on "+((classOf obj) as string))
    ),
    fn unwind book = (
        for i=book.count to 1 by -1 do (
            local a=book[i]
            try (setProperty a[1] a[2] a[3]) catch (dirty=true; noteError ("RESTORE "+(a[2] as string)) (getCurrentException()))
        )
    ),
    fn validConfig = (
        if cfg.size<16 or cfg.size>16384 do throw "size: 16..16384"
        for q in #(cfg.qualityModel,cfg.qualityMesh,cfg.qualityUV) do (
            if q.seconds<1 or q.seconds>86400 or q.passes<0 or q.noisePct<0 or q.noisePct>100 do throw "Invalid render limit (seconds / passes / noisePct)."
        )
        if cfg.qualityModel.noisePct<=0 or cfg.qualityModel.directOnly do throw "Beauty needs a positive noise limit and GI."
        for q in #(cfg.qualityMesh,cfg.qualityUV) where not q.directOnly or q.passes!=1 do throw "Diagnostics require GI off and one pass."
        if cfg.wirePixels<=0 or cfg.checkerTiling<=0 or cfg.jpegQuality<1 or cfg.jpegQuality>100 or cfg.fitCoverage<=0 or cfg.fitCoverage>1 do throw "Invalid wire, UV, fit or JPEG setting."
    ),
    fn safeName s = (
        local rx=dotNetClass "System.Text.RegularExpressions.Regex"
        s=trimRight (rx.Replace s "[\\x00-\\x1f\\x22<>:/\\\\|?*]" "_") " ."
        if s=="" do s="_"
        if rx.IsMatch s @"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)" do s="_"+s
        s
    ),
    fn framePaths stem = #((stem+".png"),(stem+".jpg"),(stem+"_Black.jpg")),
    fn outputPaths cam tag = (
        local nameA=safeName (getFilenameFile src), nameB=safeName cam.name
        -- Keep room for the suffix/extension on Max installations with MAX_PATH.
        local room=amin 224 (239-outDir.count-tag.count) -- includes room for _01_Black.jpg
        if room<12 do throw ("Output directory path is too long: "+outDir)
        if nameA.count+nameB.count>room do (
            nameA=substring nameA 1 (amin nameA.count (amax (room/2) (room-nameB.count)))
            nameB=substring nameB 1 (room-nameA.count)
        )
        local base=fs.Combine outDir (nameA+"_"+nameB+"_"+tag), i=0
        local paths=framePaths base
        while (for f in paths where io.Exists f collect f).count>0 do (
            i+=1; paths=framePaths (base+"_"+(formattedPrint i format:"02d"))
        )
        paths
    ),

    -- Scene XRefs have a separate tree (their cameras are not in `cameras`).
    fn scanXTree n = (
        for c in n.children do (
            if superClassOf c==camera do logLine ("SKIP XRef camera: "+c.name)
            if superClassOf c==light do appendIfUnique xLights c
            scanXTree c
        )
    ),
    fn scanXFiles root seen = (
        local count=if root==undefined then xrefs.getXRefFileCount() else xrefs.getXRefFileCount root:root
        for i=1 to count do (
            local f=if root==undefined then xrefs.getXRefFile i else xrefs.getXRefFile i root:root
            if f!=undefined do (
                local tree=try(f.tree)catch(undefined)
                if tree==undefined then logLine ("SKIP unloaded XRef: "+(f.filename as string))
                else if (findItem seen tree)==0 do (
                    append seen tree; logLine ("XRef scene (cameras excluded): "+(f.filename as string))
                    scanXTree tree; scanXFiles f seen
                )
            )
        )
    ),
    fn collectCams = (
        local cams=#()
        scanXFiles undefined #()
        for n in objects do (
            if (superClassOf n==camera) or (isKindOf n.baseObject XRefObject) do (
                if (objXRefMgr.IsNodeXRefed n)!=undefined or isKindOf n.baseObject XRefObject then logLine ("SKIP XRef object: "+n.name)
                else if superClassOf n==camera do (
                    local parentNode=n.parent, grouped=true
                    while parentNode!=undefined and parentNode!=rootNode and grouped do (
                        grouped=isGroupHead parentNode; parentNode=parentNode.parent
                    )
                    if grouped then append cams n else logLine ("SKIP camera parent is not a group: "+n.name)
                )
            )
        )
        qsort cams ARCompareCameras
        cams
    ),
    fn disableLights book = (
        local ls=for l in lights where superClassOf l==light collect l
        for l in xLights do appendIfUnique ls l
        for l in ls do (
            local p=if isProperty l #on then #on else if isProperty l #enabled then #enabled else #isHidden
            put book l p (p==#isHidden)
        )
        logLine ("LIGHTS disabled="+(ls.count as string)+"; illumination=HDRI; product materials retained")
    ),
    fn prepareScene book = (
        local path=fs.Combine cfg.hdriFolder cfg.hdriName
        if not io.Exists path do throw ("HDRI not found: "+path)
        local hdri=CoronaBitmap filename:path enviroMapping:0 -- spherical; EXR auto linear
        put book r #bg_source 1              -- Corona single environment map
        put book r #bg_texmap hdri; put book r #bg_texmapUseMain true
        put book r #bg_overrideDirect true; put book r #bg_texmapDirect undefined
        put book r #bg_texmapUseDirect false; put book r #bg_colorDirect black
        put book r #bg_overrideReflect false; put book r #bg_overrideRefract false
        put book r #bg_includeMode false; put book r #bg_exclude #()
        put book r #alphaAlwaysSolid false; put book r #lights_renderHidden false
        put book r #mtlOverride_enabled false
        put book r #renderSelected_mode 0; put book r #system_vfbRegions_enabled false
        put book r #shading_onlyElements false; put book r #renderstamp_use false
        put book r #gi_giCache_save false; put book r #gi_giCache_precalcMode 0
        put book r #dr_enable false; put book r #shading_renderEngine 1
        put book r #system_numThreads env.ProcessorCount -- hardware logical CPU count
        put book r #denoise_filterType 0     -- no OptiX/GPU or lengthy post-denoise
        put book r #upscaling_mode 0 optional:true
        put book r #vfb_autosave_enable false; put book r #system_vfbHistoryAutosave false
        put book r #vfb_autosave_countEnd 0
        disableLights book
        logLine ("Corona "+(CoronaRenderer.CoronaFp.getVersionString())+" | CPU threads="+(r.system_numThreads as string)+" | HDRI="+path+" | direct=black / alpha")
    ),
    fn setHorizontalFov book cam angle = (
        if isProperty cam #specify_fov do put book cam #specify_fov true
        if isProperty cam #fovSource do put book cam #fovSource 0
        put book cam #fov angle
    ),
    fn fitProduct book cam = (
        -- Opt-in camera names only. Expand the lens about its original axis; close-ups
        -- are intentionally allowed to cut through a product. Bounds are in camera space.
        local match=false
        for pat in cfg.wholeObjectCameras where matchPattern cam.name pattern:pat do match=true
        if not match or not (isProperty cam #fov) do return false
        if (isProperty cam #orthoProjection and cam.orthoProjection) or (isProperty cam #projection and cam.projection!=0) do return false
        local slope=0.0
        for n in geometry where n.renderable and not n.isHidden and (classOf n.baseObject)!=TargetObject do (
            local b=nodeGetBoundingBox n cam.transform, z= -b[2].z
            if z>0.0001 do (
                local extent=amax (amax (abs b[1].x) (abs b[2].x)) (amax (abs b[1].y) (abs b[2].y))
                slope=amax slope (extent/z)
            )
        )
        local wanted=2*atan (slope/cfg.fitCoverage)
        if wanted>cam.fov and wanted<179 do (
            logLine ("FIT "+cam.name+" | horizontal FOV "+(cam.fov as string)+" -> "+(wanted as string))
            setHorizontalFov book cam wanted
        )
        true
    ),
    fn configureCamera book cam = (
        -- Max/Corona cameras use the render gate. Disable per-camera environment
        -- overrides so that a camera cannot reintroduce its own background.
        for p in #(#directOverride,#enviroOverride,#reflectOverride,#refractOverride) do put book cam p false optional:true
        put book cam #aspectRatio 1.0 optional:true
        if sceneAR<0.99999 do (
            -- Expand the horizontal gate for portrait sources: retain their full height.
            if isProperty cam #orthoViewSize and (getProperty cam #projection)==1 then put book cam #orthoViewSize (cam.orthoViewSize/sceneAR)
            else if isProperty cam #fov then (
                local a=2*atan ((tan (cam.fov/2.0))/sceneAR)
                setHorizontalFov book cam a
            ) else throw ("Cannot preserve portrait framing for "+((classOf cam) as string))
        )
        renderWidth=cfg.size; renderHeight=cfg.size; renderPixelAspect=1.0
        fitProduct book cam
    ),
    fn applyQuality book q = (
        put book r #shading_primarySolver (if q.directOnly then 0 else 1)
        put book r #shading_secondarySolver (if q.directOnly then 0 else 1)
        put book r #adaptivity_enable true
        put book r #progressive_passLimit q.passes
        put book r #progressive_timeLimit (q.seconds*1000)   -- Corona 13: milliseconds
        put book r #adaptivity_targetError q.noisePct        -- UI percent, not fraction
        if r.progressive_timeLimit!=q.seconds*1000 or r.progressive_passLimit!=q.passes or (abs (r.adaptivity_targetError-q.noisePct))>0.001 do throw "Corona did not accept the quality limits."
        if q.directOnly and (r.shading_primarySolver!=0 or r.shading_secondarySolver!=0) do throw "GI was not disabled."
    ),
    fn serviceMtl tag = (
        local tex
        if tag=="Wire" then (
            tex=CoronaWire(); tex.widthMode=0; tex.edgeWidthPixels=cfg.wirePixels
            tex.edgesOn=true; tex.verticesOn=false; tex.allEdges=false
            tex.baseColor=(color 180 192 205); tex.edgeColor=(color 16 24 34)
        ) else (
            tex=Checker(); tex.color1=(color 43 69 87); tex.color2=(color 220 230 234)
            tex.coords.mappingType=0; tex.coords.mapChannel=1; tex.coords.realWorldScale=false
            tex.coords.U_Tiling=cfg.checkerTiling; tex.coords.V_Tiling=cfg.checkerTiling
        )
        -- Unlit diagnostics: unchanged by disabled GI; do not act as light sources.
        CoronaLightMtl name:("AR_"+tag) texmap:tex texmapOn:true color:white intensity:1.0 emitLight:false affectAlpha:true
    ),
    fn usableUV m = (
        if not (meshop.getMapSupport m 1) or (meshop.getNumMapVerts m 1)<3 then return false
        for i=1 to (meshop.getNumMapFaces m 1) do (
            local f=meshop.getMapFace m 1 i, a=meshop.getMapVert m 1 (f.x as integer)
            local b=(meshop.getMapVert m 1 (f.y as integer))-a, c=(meshop.getMapVert m 1 (f.z as integer))-a
            if abs (b.x*c.y-b.y*c.x)>0.0000000001 do return true
        )
        false
    ),
    fn prepareUV mods = (
        for n in geometry where n.renderable and not n.isHidden and (canConvertTo n Editable_Mesh) do (
            local m=snapshotAsMesh n, has=undefined
            try(has=usableUV m)catch(free m; throw())
            free m
            if not has do (
                if cfg.boxIfNoUV and (objXRefMgr.IsNodeXRefed n)==undefined then (
                    local boxUV=UVWMap mapType:4 mapChannel:1 realWorldMapSize:false
                    local bb=nodeGetBoundingBox n n.transform, d=bb[2]-bb[1]
                    local side=amax 0.001 ((amax d.x (amax d.y d.z))*0.25)
                    addModifier n boxUV; append mods #(n,boxUV)
                    boxUV.length=side; boxUV.width=side; boxUV.height=side
                    logLine ("UV_FALLBACK "+n.name+": no usable UV1; temporary box projection")
                ) else logLine ("WARN UV1 absent/collapsed: "+n.name)
            )
        )
    ),
    fn overrideMaterial book mat = (
        put book r #mtlOverride_enabled false; put book r #mtlOverride_includeMode false
        put book r #overrideMtl_exclude #()
        for p in #(#mtlOverride_preserveGlassMtl,#mtlOverride_preserveLightMtl,#mtlOverride_preserveUnsupportedMtl,#mtlOverride_preserveSlicerMtl,#mtlOverride_preserveBumpMtl,#mtlOverride_preserveOpacityMtl,#mtlOverride_preserveDisplacement) do put book r p false
        put book r #mtlOverride mat; put book r #mtlOverride_enabled true
    ),
    fn saveJPEGs png lightPath blackPath = (
        local srcBmp, dstBmp, g, prm, ep, err
        try (
            dotNet.loadAssembly "System.Drawing"
            srcBmp=dotNetObject "System.Drawing.Bitmap" png
            if srcBmp.Width!=cfg.size or srcBmp.Height!=cfg.size or not ((dotNetClass "System.Drawing.Image").IsAlphaPixelFormat srcBmp.PixelFormat) do throw "PNG is not the requested square RGBA image."
            local fmt=(dotNetClass "System.Drawing.Imaging.PixelFormat").Format24bppRgb
            dstBmp=dotNetObject "System.Drawing.Bitmap" srcBmp.Width srcBmp.Height fmt
            local bg=cfg.jpegBackground
            local colors=dotNetClass "System.Drawing.Color"
            local backgrounds=#((colors.FromArgb bg[1] bg[2] bg[3]),colors.Black), targets=#(lightPath,blackPath)
            local codec=for c in (dotNetClass "System.Drawing.Imaging.ImageCodecInfo").GetImageEncoders() where c.MimeType=="image/jpeg" collect c
            prm=dotNetObject "System.Drawing.Imaging.EncoderParameters" 1
            ep=dotNetObject "System.Drawing.Imaging.EncoderParameter" (dotNetClass "System.Drawing.Imaging.Encoder").Quality (cfg.jpegQuality as integer64)
            prm.Param=#(ep)
            -- Composite both mattes from the same RGBA pixels, never from the first JPEG.
            for i=1 to targets.count do (
                g=(dotNetClass "System.Drawing.Graphics").FromImage dstBmp
                g.Clear backgrounds[i]; g.DrawImageUnscaled srcBmp 0 0
                g.Dispose(); g=undefined
                dstBmp.Save targets[i] codec[1] prm
            )
        ) catch(err=getCurrentException())
        if g!=undefined do g.Dispose()
        if prm!=undefined do prm.Dispose()
        if dstBmp!=undefined do dstBmp.Dispose()
        if srcBmp!=undefined do srcBmp.Dispose()
        if err!=undefined do throw err
    ),
    fn publishFrame staged dest = (
        local moved=#(), err
        try (
            for i=1 to staged.count do (io.Move staged[i] dest[i]; append moved dest[i])
        ) catch(err=getCurrentException())
        if err!=undefined do (
            -- Only roll back files moved by this call. File.Move refuses to overwrite.
            for path in moved do try(io.Delete path)catch(noteError "remove incomplete frame" (getCurrentException()))
            throw err
        )
    ),
    fn runPass cam tag q = (
        local book=#(), mods=#(), bm, err, canceled=false
        local prevMat=r.mtlOverride, prevOn=r.mtlOverride_enabled
        local staged=framePaths (fs.Combine jobDir "working")
        try (
            pulse q.seconds; applyQuality book q
            if tag!="Beauty" do (
                if tag=="UV" do prepareUV mods
                overrideMaterial book (serviceMtl tag)
                put book r #bloomGlare_enabled false
            )
            logLine ("PASS "+cam.name+" / "+tag+" | GI="+(r.shading_primarySolver as string)+"/"+(r.shading_secondarySolver as string)+" noise%="+(r.adaptivity_targetError as string)+" passes="+(r.progressive_passLimit as string)+" time_s="+(q.seconds as string))
            local t=timeStamp()
            bm=render camera:cam frame:sliderTime renderType:#normal outputwidth:cfg.size outputheight:cfg.size pixelaspect:1.0 vfb:false progressBar:false cancelled:&canceled
            if bm==undefined or canceled do throw "Render failed or was cancelled."
            bm.filename=staged[1]; save bm; close bm; bm=undefined
            if not io.Exists staged[1] do throw "PNG was not written."
            saveJPEGs staged[1] staged[2] staged[3]
            local dest=outputPaths cam tag
            publishFrame staged dest
            framesSaved+=1; logLine ("SAVED "+dest[1]+" | "+(filenameFromPath dest[2])+" | "+(filenameFromPath dest[3])+" | seconds="+(((timeStamp()-t)/1000.0) as string))
        ) catch(err=getCurrentException())
        if bm!=undefined do try(close bm)catch()
        for i=mods.count to 1 by -1 do try(deleteModifier mods[i][1] mods[i][2])catch(dirty=true; noteError "restore UV modifier" (getCurrentException()))
        unwind book
        if r.mtlOverride!=prevMat or r.mtlOverride_enabled!=prevOn do (dirty=true; noteError "RESTORE" "Material Override differs; stopping this scene.")
        for path in staged where io.Exists path do try(io.Delete path)catch(noteError "remove temporary file" (getCurrentException()))
        pulse 0
        if err!=undefined do noteError (cam.name+" / "+tag) err
    ),
    fn runCamera cam first = (
        local book=#(), err
        local oldW=renderWidth, oldH=renderHeight, oldPA=renderPixelAspect
        try (
            configureCamera book cam
            runPass cam "Beauty" cfg.qualityModel
            if first and not dirty do runPass cam "Wire" cfg.qualityMesh
            if first and not dirty do runPass cam "UV" cfg.qualityUV
        ) catch(err=getCurrentException())
        unwind book
        renderWidth=oldW; renderHeight=oldH; renderPixelAspect=oldPA
        if err!=undefined do noteError cam.name err
    ),
    fn renderScene cams = (
        local sceneBook=#(), oldRenderer=renderers.current, changedRenderer=false, err
        local oldW=renderWidth, oldH=renderHeight, oldPA=renderPixelAspect
        local oldSave=rendSaveFile, oldFile=rendOutputFilename
        local oldAlpha=pngio.getAlpha(), oldType=pngio.getType()
        local mgr=maxOps.GetCurRenderElementMgr(), elementsOn=mgr.GetElementsActive()
        sceneAR=oldW*oldPA/oldH
        try (
            if not (isKindOf oldRenderer CoronaRenderer) do (renderers.current=CoronaRenderer(); changedRenderer=true)
            r=renderers.current; prepareScene sceneBook
            mgr.SetElementsActive false; rendSaveFile=false; rendOutputFilename=""
            pngio.setType #true24; pngio.setAlpha true
            for i=1 to cams.count while not dirty do runCamera cams[i] (i==1)
        ) catch(err=getCurrentException())
        unwind sceneBook
        if changedRenderer do renderers.current=oldRenderer
        renderWidth=oldW; renderHeight=oldH; renderPixelAspect=oldPA
        rendOutputFilename=oldFile; rendSaveFile=oldSave; mgr.SetElementsActive elementsOn
        pngio.setType oldType; pngio.setAlpha oldAlpha
        if err!=undefined do throw err
    ),
    fn run = (
        src=env.GetEnvironmentVariable "AR_INPUT"; outDir=env.GetEnvironmentVariable "AR_OUTPUT"
        jobDir=env.GetEnvironmentVariable "AR_JOB"; backup=env.GetEnvironmentVariable "AR_BACKUP"; logFile=env.GetEnvironmentVariable "AR_LOG"
        if src==undefined or jobDir==undefined do throw "Use RenderFolder.bat."
        local status="FAILED"
        try (
            validConfig(); pulse 0
            if not (loadMaxFile src quiet:true useFileUnits:true allowPrompts:false) do throw "Cannot load .max file."
            -- useNewFile:false retains the SOURCE asset-resolution context. Only the
            -- unique backup is saved, BEFORE any renderer/geometry/material changes.
            if (toLower (fs.GetFullPath src))==(toLower (fs.GetFullPath backup)) or io.Exists backup do throw "Unsafe or occupied backup path."
            if not (saveMaxFile backup quiet:true useNewFile:false clearNeedSaveFlag:false) do throw "Save As backup failed."
            logLine ("BACKUP "+backup); pulse 0
            local cams=collectCams()
            if cams.count==0 then (logLine "SKIP: no local root/group cameras"; status="NO_CAMERAS")
            else (
                for i=1 to cams.count do logLine ("CAMERA "+(i as string)+" "+cams[i].name)
                with animate off (with undo off (renderScene cams))
                status=if errors==0 and framesSaved==(cams.count+2) then "OK" else "PARTIAL"
            )
        ) catch(noteError "SCENE" (getCurrentException()))
        pulse 0
        -- Discard the session after restoring the per-pass settings. Never save it.
        try(resetMaxFile #noPrompt)catch(status="FAILED"; noteError "RESET" (getCurrentException()))
        logLine (status+" | frames="+(framesSaved as string)+" files="+((3*framesSaved) as string)+" errors="+(errors as string))
        io.WriteAllText (fs.Combine jobDir "result.txt") status
    )
)
(ARWorker cfg:(ARConfig())).run()
