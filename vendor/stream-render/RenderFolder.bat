@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
rem === Configuration: full paths; by default, render next to this .bat ===
set "MAX_BATCH=C:\Program Files\Autodesk\3ds Max 2024\3dsmaxbatch.exe"
set "MASTER_MS=D:\3DDD\###ПОТОЧНЫЙРЕНТЕР\AutoRender.ms"
set "SCENE_DIR=%~dp0."
if not "%~1"=="" set "SCENE_DIR=%~f1"
set "OUTPUT_DIR=%SCENE_DIR%\renders"
if not "%~2"=="" set "OUTPUT_DIR=%~f2"
set "BACKUP_DIR=%SCENE_DIR%\backup_max"
set "AR_GRACE_SECONDS=300"
rem ================================================================
set "AR_BAT=%~f0"
powershell.exe -NoProfile -NoLogo -Command "$t=[IO.File]::ReadAllText($env:AR_BAT); $m='#AUTORENDER'+'-POWERSHELL'; & ([ScriptBlock]::Create($t.Substring($t.IndexOf($m)+$m.Length)))"
exit /b %errorlevel%
#AUTORENDER-POWERSHELL
$ErrorActionPreference = 'Stop'
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$clock = [Diagnostics.Stopwatch]::StartNew()
$mutex = $null; $owned = $false; $code = 2; $log = $null
function Log([string]$message) {
    $line = '{0:yyyy-MM-dd HH:mm:ss}  {1}' -f (Get-Date), $message
    Write-Host $line
    if ($log) { [IO.File]::AppendAllText($log, $line + [Environment]::NewLine, $utf8) }
}
try {
    $src = [IO.Path]::GetFullPath($env:SCENE_DIR)
    $out = [IO.Directory]::CreateDirectory($env:OUTPUT_DIR).FullName
    $env:AR_OUTPUT = $out
    $env:AR_LOG = $log = Join-Path $out 'render_log.txt'
    $near = Join-Path ([IO.Path]::GetDirectoryName($env:AR_BAT)) 'AutoRender.ms'
    $worker = if ([IO.File]::Exists($near)) { $near } else { $env:MASTER_MS }
    if (![IO.File]::Exists($env:MAX_BATCH)) { throw "Не найден 3dsmaxbatch.exe: $env:MAX_BATCH" }
    if (![IO.File]::Exists($worker)) { throw "Не найден AutoRender.ms: $worker (см. MASTER_MS в BAT)" }
    $grace = [int]$env:AR_GRACE_SECONDS
    if ($grace -lt 30 -or $grace -gt 86400) { throw 'AR_GRACE_SECONDS: 30..86400' }
    [string[]]$files = @([IO.Directory]::GetFiles($src) | Where-Object { [IO.Path]::GetExtension($_) -eq '.max' })
    [Array]::Sort($files, [StringComparer]::OrdinalIgnoreCase)
    if (!$files.Length) { Log "SKIP: в $src нет файлов .max"; exit 0 }

    # Independent launches (even from different folders) wait their turn.
    $mutex = [Threading.Mutex]::new($false, 'Local\3DDD.AutoRender.CoronaCPU.v1')
    Write-Host 'Ожидание свободной очереди Corona...'
    try { $owned = $mutex.WaitOne() } catch [Threading.AbandonedMutexException] { $owned = $true }
    $run = (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0,8)
    $logs = [IO.Directory]::CreateDirectory((Join-Path $out "logs\$run")).FullName
    $backup = [IO.Directory]::CreateDirectory((Join-Path $env:BACKUP_DIR $run)).FullName
    Log "QUEUE $run | $src | scenes=$($files.Count) | worker=$worker"

    # One Windows Job per scene. Start suspended so even Max's first child belongs to
    # the job. Closing the console or timing out closes only OUR process tree.
    Add-Type -TypeDefinition @'
using System;
using System.Text;
using System.Diagnostics;
using System.ComponentModel;
using System.Runtime.InteropServices;
public sealed class ARSceneJob : IDisposable {
    [StructLayout(LayoutKind.Sequential)] struct Basic { public long a,b; public uint flags; public UIntPtr lo,hi; public uint n; public UIntPtr affinity; public uint pri,sch; }
    [StructLayout(LayoutKind.Sequential)] struct IO { public ulong a,b,c,d,e,f; }
    [StructLayout(LayoutKind.Sequential)] struct Ext { public Basic basic; public IO io; public UIntPtr a,b,c,d; }
    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)] struct Startup { public int cb; public string res,desk,title; public uint x,y,w,h,xch,ych,fill,flags; public short show,res2; public IntPtr ptr,stdin,stdout,stderr; }
    [StructLayout(LayoutKind.Sequential)] struct PI { public IntPtr process,thread; public int pid,tid; }
    [DllImport("kernel32", CharSet=CharSet.Unicode, SetLastError=true)] static extern IntPtr CreateJobObject(IntPtr attr, string name);
    [DllImport("kernel32", SetLastError=true)] static extern bool SetInformationJobObject(IntPtr j, int type, ref Ext info, uint size);
    [DllImport("kernel32", CharSet=CharSet.Unicode, SetLastError=true)] static extern bool CreateProcess(string app, StringBuilder cmd, IntPtr pa, IntPtr ta, bool inherit, uint flags, IntPtr env, string cwd, ref Startup s, out PI pi);
    [DllImport("kernel32", SetLastError=true)] static extern bool AssignProcessToJobObject(IntPtr j, IntPtr p);
    [DllImport("kernel32", SetLastError=true)] static extern uint ResumeThread(IntPtr t);
    [DllImport("kernel32")] static extern bool TerminateProcess(IntPtr p, uint code);
    [DllImport("kernel32")] static extern bool CloseHandle(IntPtr h);
    IntPtr job; public Process Runner { get; private set; }
    public ARSceneJob(string app, string args, string cwd) {
        var pi = new PI();
        try {
            job = CreateJobObject(IntPtr.Zero,null); if(job==IntPtr.Zero) throw new Win32Exception();
            var e = new Ext(); e.basic.flags = 0x2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if(!SetInformationJobObject(job,9,ref e,(uint)Marshal.SizeOf(e))) throw new Win32Exception();
            var si = new Startup(); si.cb = Marshal.SizeOf(si);
            if(!CreateProcess(app,new StringBuilder("\""+app+"\" "+args),IntPtr.Zero,IntPtr.Zero,false,0x08000004,IntPtr.Zero,cwd,ref si,out pi)) throw new Win32Exception();
            if(!AssignProcessToJobObject(job,pi.process)) throw new Win32Exception();
            Runner=Process.GetProcessById(pi.pid); var handle=Runner.Handle;
            if(ResumeThread(pi.thread)==0xffffffff) throw new Win32Exception();
        } catch { if(pi.process!=IntPtr.Zero) TerminateProcess(pi.process,2); Dispose(); throw; }
        finally { if(pi.thread!=IntPtr.Zero) CloseHandle(pi.thread); if(pi.process!=IntPtr.Zero) CloseHandle(pi.process); }
    }
    public void Dispose() { if(job!=IntPtr.Zero){CloseHandle(job);job=IntPtr.Zero;} if(Runner!=null){Runner.Dispose();Runner=null;} }
}
'@
    $good = 0; $failed = 0; $skipped = 0; $index = 0
    foreach ($file in $files) {
        $index++; $child = $null
        try {
            if (Get-Process -Name '3dsmax','3dsmaxbatch' -ErrorAction SilentlyContinue) {
                Log 'WAIT: уже запущен 3ds Max; очередь продолжится, когда он закроется.'
                while (Get-Process -Name '3dsmax','3dsmaxbatch' -ErrorAction SilentlyContinue) { Start-Sleep -Seconds 3 }
            }
            $jobDir = [IO.Directory]::CreateDirectory((Join-Path $logs ('{0:D3}' -f $index))).FullName
            $env:AR_INPUT = $file; $env:AR_JOB = $jobDir
            $env:AR_BACKUP = Join-Path $backup ([IO.Path]::GetFileName($file))
            $argsMax = '"{0}" -listenerlog "{1}\listener.log" -log "{1}\max.log" -dm on -v 2' -f $worker,$jobDir
            Log "START [$index/$($files.Length)] $file | logs=$jobDir"
            $until = [DateTime]::UtcNow.AddSeconds($grace)
            $pulse = Join-Path $jobDir 'budget.txt'
            $child = [ARSceneJob]::new($env:MAX_BATCH,$argsMax,$src)
            while (!$child.Runner.WaitForExit(1000)) {
                if ([IO.File]::Exists($pulse)) {
                    try {
                        $stamp = [IO.File]::GetLastWriteTimeUtc($pulse)
                        $budget = [int]::Parse([IO.File]::ReadAllText($pulse))
                        $until = $stamp.AddSeconds($grace + $budget)
                    } catch [IO.IOException] {} catch [FormatException] {}
                }
                if ([DateTime]::UtcNow -gt $until) { throw 'TIMEOUT: Max не завершил текущий этап в срок.' }
            }
            $rc = $child.Runner.ExitCode
            $marker = Join-Path $jobDir 'result.txt'
            if (![IO.File]::Exists($marker)) { throw "Нет подтверждения от MAXScript (exit=$rc); см. $jobDir" }
            $status = [IO.File]::ReadAllText($marker).Trim()
            if ($rc -ne 0) { throw "3ds Max exit=$rc | $status" }
            switch ($status) {
                'OK'         { $good++ }
                'NO_CAMERAS' { $skipped++ }
                default      { throw "MAXScript: $status" }
            }
            Log "END [$index] $status | $file"
        } catch {
            $failed++; Log "ERROR [$index] $file | $($_.Exception.Message)"
        } finally {
            if ($child) { $child.Dispose() }
        }
    }
    Log ('TOTAL OK={0} SKIP={1} ERROR={2} | {3:hh\:mm\:ss} | {4}' -f $good,$skipped,$failed,$clock.Elapsed,$out)
    $code = if ($failed) { 1 } else { 0 }
} catch {
    if ($log) { Log "FATAL $($_.Exception.Message)" } else { Write-Host "ERROR $($_.Exception.Message)" }
} finally {
    if ($owned) { $mutex.ReleaseMutex() }
    if ($mutex) { $mutex.Dispose() }
}
exit $code
