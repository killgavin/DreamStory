param()

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $projectRoot
try {
    $venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
        $launcher = Get-Command py -ErrorAction SilentlyContinue
        if (-not $launcher) {
            throw "Python Launcher 'py' and the project .venv are both unavailable. Install Python 3.12 x64 and create .venv first."
        }
        & py -3.12 -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw "Could not create the Python 3.12 virtual environment." }
    }

    $runtime = & $venvPython -c "import platform,struct,sys; print(str(sys.version_info.major)+'.'+str(sys.version_info.minor)+'|'+platform.system()+'|'+str(struct.calcsize('P')*8))"
    if ($LASTEXITCODE -ne 0 -or $runtime.Trim() -ne "3.12|Windows|64") {
        throw "Build requires CPython 3.12 x64 on Windows; detected '$runtime'."
    }

    foreach ($toolName in @("ffmpeg", "ffprobe")) {
        $tool = Get-Command $toolName -ErrorAction SilentlyContinue
        if (-not $tool) { throw "$toolName.exe must be installed and available on PATH. It is not bundled." }
        Write-Host "$toolName`: $($tool.Source)"
    }

    $workspaceTemp = Join-Path $projectRoot ".pytest-tmp"
    New-Item -ItemType Directory -Path $workspaceTemp -Force | Out-Null
    $env:TEMP = $workspaceTemp
    $env:TMP = $workspaceTemp

    Write-Host "Installing pinned dependencies from requirements.lock..."
    & $venvPython -m pip install --requirement requirements.lock
    if ($LASTEXITCODE -ne 0) { throw "Pinned dependency installation failed." }

    Write-Host "Running offline unit, integration, and end-to-end tests..."
    & $venvPython -m pytest -q --basetemp=.pytest-tmp
    if ($LASTEXITCODE -ne 0) { throw "Offline tests failed; the executable was not built." }

    Write-Host "Building the Windows x64 onedir application..."
    & $venvPython -m PyInstaller --noconfirm --clean --windowed --onedir --name DreamStory `
        --paths $projectRoot `
        --add-data "$projectRoot\prompts;prompts" `
        --collect-submodules keyring.backends.Windows `
        --hidden-import app.__main__ `
        --hidden-import app.main `
        app\__main__.py
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }

    $appDir = Join-Path $projectRoot "dist\DreamStory"
    $exe = Join-Path $appDir "DreamStory.exe"
    $internalDir = Join-Path $appDir "_internal"
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw "Packaged executable is missing: $exe" }
    if (-not (Test-Path -LiteralPath $internalDir -PathType Container)) { throw "PyInstaller _internal directory is missing." }
    foreach ($runtimeFile in @("python312.dll", "_tkinter.pyd", "tcl86t.dll", "tk86t.dll", "base_library.zip")) {
        $packagedRuntimeFile = Join-Path $internalDir $runtimeFile
        if (-not (Test-Path -LiteralPath $packagedRuntimeFile -PathType Leaf)) { throw "Packaged runtime file is missing: $runtimeFile" }
    }
    foreach ($promptName in @("story_v1.txt", "story_v2.txt", "story_v3.txt", "review_v1.txt", "polish_v1.txt",
                              "pronunciation_review_v1.txt", "idiom_story_v1.txt", "idiom_story_v2.txt",
                              "idiom_bedtime_story_v1.txt",
                              "idiom_review_v1.txt", "idiom_research_v1.txt",
                              "story_plan_v1.txt", "story_writing_v1.txt",
                              "story_structure_review_v1.txt")) {
        $packagedPrompt = Join-Path $internalDir "prompts\$promptName"
        if (-not (Test-Path -LiteralPath $packagedPrompt -PathType Leaf)) { throw "Packaged resource is missing: $promptName" }
    }

    Write-Host "Checking the packaged application entry point..."
    & $venvPython -c "import subprocess,sys; result=subprocess.run([sys.argv[1],'--self-check'],capture_output=True,text=True,timeout=30); sys.stdout.write(result.stdout); sys.stderr.write(result.stderr); raise SystemExit(result.returncode)" $exe
    if ($LASTEXITCODE -ne 0) { throw "The packaged application self-check failed with exit code $LASTEXITCODE." }

    Write-Host "BUILD_OK: $exe"
    Write-Host "FFmpeg and ffprobe remain external PATH dependencies and are not included in the package."
    Write-Host "A clean Windows VM check is still required before claiming clean-VM acceptance."
}
finally {
    Pop-Location
}
