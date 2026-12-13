@echo off
REM DWARP one-click installer. Everything lands inside this folder; nothing touches
REM your system Python. Safe to re-run: finished steps are skipped.
setlocal EnableExtensions
cd /d "%~dp0"

REM ---- pinned downloads (verified by SHA-256) -------------------------------------
set "UV_VER=0.12.18"
set "UV_URL=https://github.com/astral-sh/uv/releases/download/%UV_VER%/uv-x86_64-pc-windows-msvc.zip"
set "UV_SHA=cae6a3bc25239f83dffb467a4b180508d9da23986c04639ebfa44e43e6a84bff"
set "FF_URL=https://github.com/GyanD/codexffmpeg/releases/download/7.1/ffmpeg-7.1-essentials_build.zip"
set "FF_SHA=fa7d4d7e795db0e2503f49f105f46ed5852386f0cfdd819899be3b65ebde24fc"
set "RIFE_URL=https://github.com/Fannovel16/ComfyUI-Frame-Interpolation/releases/download/models/rife49.pth"
set "RIFE_SHA=e55fd00f3cc184e3c65961f4bb827a9da022e78eed36b055242c0ac30000d533"
REM MediaPipe Tasks Vision (Apache-2.0), for Motion Capture. Bundled rather than fetched from a CDN
REM so the page keeps working with no network, the way the font and anime.js already are.
set "MP_VER=1.3.0"
set "MP_URL=https://registry.npmjs.org/@mediapipe/tasks-vision/-/tasks-vision-%MP_VER%.tgz"
set "MP_SHA=3cd0ef3e0e24d772580eb79c021c971d6efa0f8406bd72ae0c5b46acc9209e7a"
set "POSE_URL=https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/1/pose_landmarker_full.task"
set "POSE_SHA=5134a3aad27a58b93da0088d431f366da362b44e3ccfbe3462b3827a839011b1"
REM The face mesh, for the face switch in Capture: 478 points, tracked live, not detected after.
set "FACE_URL=https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task"
set "FACE_SHA=64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"
REM Both hands, 21 points each, for the hands switch.
set "HAND_URL=https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task"
set "HAND_SHA=fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1"
REM PyTorch CUDA build. cu128 needs an NVIDIA driver from 2025 or newer.
set "TORCH_INDEX=https://download.pytorch.org/whl/cu128"
REM -------------------------------------------------------------------------------

set "FETCH=powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\fetch.ps1""
set "PY=%~dp0.venv\Scripts\python.exe"
REM keep uv's own Python install inside this folder too
set "UV_PYTHON_INSTALL_DIR=%~dp0tools\python"

echo.
echo  DWARP installer
echo  ---------------
where nvidia-smi >nul 2>nul
if errorlevel 1 echo  WARNING: no NVIDIA driver found. DWARP needs an NVIDIA GPU with CUDA.

echo.
echo [1/6] uv (Python package manager)
if not exist "tools\uv\uv.exe" (
    %FETCH% -Url "%UV_URL%" -Sha256 %UV_SHA% -Dest "tools\uv.zip" || goto :fail
    powershell -NoProfile -Command "Expand-Archive -LiteralPath 'tools\uv.zip' -DestinationPath 'tools\uv' -Force" || goto :fail
    del "tools\uv.zip"
) else (
    echo   already have uv
)
set "UV=%~dp0tools\uv\uv.exe"

echo.
echo [2/6] Python 3.12 environment
if not exist "%PY%" (
    "%UV%" venv --python 3.12 .venv || goto :fail
) else (
    echo   already have .venv
)

echo.
echo [3/6] PyTorch with CUDA (about 3 GB the first time)
"%PY%" -c "import torch, sys; sys.exit(0 if torch.__version__.startswith('2.11') and torch.version.cuda else 1)" >nul 2>nul
if errorlevel 1 (
    "%UV%" pip install --python "%PY%" torch==2.11.0 torchvision==0.26.0 --index-url %TORCH_INDEX% || goto :fail
) else (
    echo   already have torch
)

echo.
echo [4/6] DWARP packages
"%UV%" pip install --python "%PY%" -r requirements.txt || goto :fail

echo.
echo [5/6] ffmpeg, RIFE weights, the depth model and the Capture models
where ffmpeg >nul 2>nul
if errorlevel 1 (
    if not exist "tools\ffmpeg\bin\ffmpeg.exe" (
        %FETCH% -Url "%FF_URL%" -Sha256 %FF_SHA% -Dest "tools\ffmpeg.zip" || goto :fail
        powershell -NoProfile -Command "Expand-Archive -LiteralPath 'tools\ffmpeg.zip' -DestinationPath 'tools' -Force" || goto :fail
        move /y "tools\ffmpeg-7.1-essentials_build" "tools\ffmpeg" >nul || goto :fail
        del "tools\ffmpeg.zip"
    ) else (
        echo   already have ffmpeg
    )
) else (
    echo   ffmpeg found on PATH
)
%FETCH% -Url "%RIFE_URL%" -Sha256 %RIFE_SHA% -Dest "models\rife\rife49.pth" || goto :fail
REM Capture: the MediaPipe landmarker and its models, unpacked into vendor\mediapipe.
echo   Capture (MediaPipe): the landmarker, and the pose, face and hand models
if not exist "vendor\mediapipe\vision_bundle.mjs" (
    %FETCH% -Url "%MP_URL%" -Sha256 %MP_SHA% -Dest "tools\tasks-vision.tgz" || goto :fail
    if not exist "vendor\mediapipe\wasm" mkdir "vendor\mediapipe\wasm"
    tar -xzf "tools\tasks-vision.tgz" -C "vendor\mediapipe" --strip-components=1 ^
        package/vision_bundle.mjs package/wasm/vision_wasm_internal.js ^
        package/wasm/vision_wasm_internal.wasm package/LICENSE package/NOTICE || goto :fail
    del "tools\tasks-vision.tgz"
) else (
    echo   already have mediapipe
)
%FETCH% -Url "%POSE_URL%" -Sha256 %POSE_SHA% -Dest "vendor\mediapipe\pose_landmarker_full.task" || goto :fail
%FETCH% -Url "%FACE_URL%" -Sha256 %FACE_SHA% -Dest "vendor\mediapipe\face_landmarker.task" || goto :fail
%FETCH% -Url "%HAND_URL%" -Sha256 %HAND_SHA% -Dest "vendor\mediapipe\hand_landmarker.task" || goto :fail
REM Depth for DepthDiff (and the depth ControlNet hints). Other models, like the SD 2.1 ControlNets,
REM download on first use.
"%PY%" "%~dp0scripts\fetch_depth.py" || goto :fail

echo.
echo [6/6] models folder
"%PY%" "%~dp0scripts\setup_config.py" || goto :fail

echo.
echo  Done. Start DWARP with run.bat
echo.
pause
exit /b 0

:fail
echo.
echo  Install failed. Scroll up for the error; re-running install.bat resumes where it stopped.
echo.
pause
exit /b 1
