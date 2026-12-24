@echo off
setlocal EnableExtensions

cd /d "%~dp0" || goto :path_error
for %%I in ("%CD%\..") do set "ROOT=%%~fI"
set "PYTHON_EXE="
for /d %%D in ("%ROOT%\*") do (
    if exist "%%~fD\comfyui-integrate-v1.3\comfyui-integrate\python310\python.exe" set "PYTHON_EXE=%%~fD\comfyui-integrate-v1.3\comfyui-integrate\python310\python.exe"
)
if not defined PYTHON_EXE goto :python_not_found

"%PYTHON_EXE%" -c "import ctypes; k=ctypes.windll.kernel32; h=k.GetStdHandle(-10); m=ctypes.c_uint(); k.GetConsoleMode(h, ctypes.byref(m)); k.SetConsoleMode(h, (m.value|0x80)&~0x40)"

"%PYTHON_EXE%" -c "import qiniu" >nul 2>nul
if errorlevel 1 (
    echo Installing the Qiniu SDK required for cloud media storage...
    "%PYTHON_EXE%" -m pip install qiniu==7.16.0
    if errorlevel 1 goto :qiniu_install_error
)

"%PYTHON_EXE%" -c "import watchfiles" >nul 2>nul
if errorlevel 1 (
    echo Installing watchfiles for local backend reload...
    "%PYTHON_EXE%" -m pip install "watchfiles>=0.21,<2"
)

"%PYTHON_EXE%" -c "import pymysql" >nul 2>nul
if errorlevel 1 (
    echo Installing backend dependencies required for MySQL...
    "%PYTHON_EXE%" -m pip install -r "%CD%\backend\requirements.txt"
    if errorlevel 1 goto :requirements_install_error
)

"%PYTHON_EXE%" -c "import importlib.metadata as m; assert m.version('mcp') == '2.3.0' and m.version('starlette') == '0.46.2'" >nul 2>nul
if errorlevel 1 (
    echo Installing the MCP SDK with compatible backend dependencies...
    "%PYTHON_EXE%" -m pip install -r "%CD%\backend\requirements.txt"
    if errorlevel 1 goto :requirements_install_error
)

if not defined ZLY_AI_VIDEO_STUDIO_CREDENTIAL_KEY (
    "%PYTHON_EXE%" "%CD%\backend\app\local_credential_key.py" "%CD%\data\credential.key" >nul
    if errorlevel 1 goto :credential_key_error
    set /p "ZLY_AI_VIDEO_STUDIO_CREDENTIAL_KEY=" < "%CD%\data\credential.key"
)
if not defined ZLY_AI_VIDEO_STUDIO_CREDENTIAL_KEY goto :credential_key_error

set "WEBUI_SCHEME=http"
set "SSL_ARGS="
if defined ZLY_AI_VIDEO_STUDIO_SSL_CERTFILE (
    if not defined ZLY_AI_VIDEO_STUDIO_SSL_KEYFILE goto :ssl_config_error
    set "WEBUI_SCHEME=https"
    set "ZLY_AI_VIDEO_STUDIO_SECURE_COOKIES=true"
    set SSL_ARGS=--ssl-certfile "%ZLY_AI_VIDEO_STUDIO_SSL_CERTFILE%" --ssl-keyfile "%ZLY_AI_VIDEO_STUDIO_SSL_KEYFILE%"
)

where pnpm >nul 2>nul || goto :pnpm_not_found
if /i not "%ZLY_WORKSPACE_ENGINE%"=="legacy" if not exist "backend\workspace_dsh\node_modules\@deepseek-ai\dsh-subagent-spawn-in-process\package.json" (
    echo Installing workspace DeepSeek Harness runtime...
    call npm ci --prefix backend\workspace_dsh --ignore-scripts --omit=dev --no-audit --no-fund
    if errorlevel 1 (
        echo Workspace runtime installation failed. Check npm connectivity or set ZLY_WORKSPACE_ENGINE=legacy.
        pause
        exit /b 1
    )
)

call :ensure_lan_firewall
if errorlevel 1 (
    echo WARNING: Windows Firewall could not be opened for LAN access.
    echo Allow inbound TCP ports 5173 and 7865 on the Private or Domain profile to use the LAN URLs.
)
call :detect_lan_ipv4

set "WEBUI_PID="
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /r /c:":7865 .*LISTENING"') do set "WEBUI_PID=%%P"
if defined WEBUI_PID (
    powershell -NoProfile -Command "$process = Get-CimInstance Win32_Process -Filter 'ProcessId=%WEBUI_PID%'; if ($process.CommandLine -match '(?i)(backend\.app\.main:app|backend\.dev_reloader)') { exit 0 }; exit 1"
    if not errorlevel 1 (
        powershell -NoProfile -Command "try { $response = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 '%WEBUI_SCHEME%://127.0.0.1:7865/api/health'; if ($response.StatusCode -eq 200) { exit 0 } } catch {}; exit 1"
        if not errorlevel 1 (
            powershell -NoProfile -Command "$addresses = Get-NetTCPConnection -LocalPort 7865 -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty LocalAddress; if ($addresses | Where-Object { $_ -eq '0.0.0.0' -or ($_ -match '^\d{1,3}(\.\d{1,3}){3}$' -and $_ -notmatch '^127\.') }) { exit 0 }; exit 1"
            if not errorlevel 1 (
                set "BACKEND_ALREADY_RUNNING=1"
                goto :ensure_vite
            )
            echo Existing workbench API is bound to loopback. Restarting it for LAN access.
            powershell -NoProfile -Command "$targetPid = %WEBUI_PID%; $target = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $targetPid); while ($target -and $target.CommandLine -notmatch '(?i)backend[\\/]dev_reloader\.py' -and [int]$target.ParentProcessId -gt 4) { $target = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $target.ParentProcessId) }; if ($target -and $target.CommandLine -match '(?i)backend[\\/]dev_reloader\.py') { & taskkill.exe /F /T /PID $target.ProcessId | Out-Null } else { & taskkill.exe /F /T /PID $targetPid | Out-Null }"
            timeout /t 1 /nobreak >nul
            set "WEBUI_PID="
            goto :port_cleared
        )
        echo Existing workbench on port 7865 is not responding. Restarting it.
        taskkill /F /T /PID %WEBUI_PID% >nul 2>nul
        timeout /t 1 /nobreak >nul
        set "WEBUI_PID="
        goto :port_cleared
    )
    powershell -NoProfile -Command "$process = Get-CimInstance Win32_Process -Filter 'ProcessId=%WEBUI_PID%'; if ($process.CommandLine -match '(?i)local_video_studio\.py') { Stop-Process -Id %WEBUI_PID% -Force; exit 0 }; exit 1"
    if not errorlevel 1 (
        echo Closed the legacy Gradio service on port 7865.
        timeout /t 1 /nobreak >nul
        set "WEBUI_PID="
    ) else (
        echo Port 7865 is already in use by another application. Close it, then start ZLY AI Video Studio again.
        pause
        exit /b 1
    )
)
:port_cleared

:ensure_vite
powershell -NoProfile -Command "$connections = @(Get-NetTCPConnection -LocalPort 5173 -State Listen -ErrorAction SilentlyContinue); if (-not $connections) { exit 2 }; $conn = $connections | Select-Object -First 1; $process = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $conn.OwningProcess); $frontend = [System.IO.Path]::GetFullPath('%CD%\frontend'); $command = [string]$process.CommandLine; if (-not $process -or $command.IndexOf($frontend, [StringComparison]::OrdinalIgnoreCase) -lt 0 -or $command -notmatch '(?i)vite(?:\.js|[\\/])') { exit 1 }; if (-not ($connections | Where-Object { $_.LocalAddress -eq '0.0.0.0' -or ($_.LocalAddress -match '^\d{1,3}(\.\d{1,3}){3}$' -and $_.LocalAddress -notmatch '^127\.') })) { try { Stop-Process -Id $conn.OwningProcess -Force -ErrorAction Stop; exit 2 } catch { exit 1 } }; exit 0"
if errorlevel 2 goto :start_vite
if errorlevel 1 goto :vite_port_in_use
goto :open_browser

:start_vite
start "ZLY AI Video Studio Vite" /d "%CD%\frontend" cmd.exe /d /k "pnpm dev --host 0.0.0.0 --port 5173 --strictPort"

powershell -NoProfile -Command "$deadline = [DateTime]::UtcNow.AddSeconds(10); do { if (Get-NetTCPConnection -LocalPort 5173 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1) { exit 0 }; Start-Sleep -Milliseconds 250 } while ([DateTime]::UtcNow -lt $deadline); exit 1"
if errorlevel 1 goto :vite_start_failed
for /f %%P in ('powershell -NoProfile -Command "(Get-NetTCPConnection -LocalPort 5173 -State Listen | Select-Object -First 1 -ExpandProperty OwningProcess)"') do set "VITE_LISTENING_PID=%%P"

:open_browser
call :print_listen_urls
start "" "%WEBUI_SCHEME%://127.0.0.1:5173/"
if defined BACKEND_ALREADY_RUNNING (
    echo FastAPI is already running on port 7865. Opened the Vite workbench at 5173.
    exit /b 0
)

:vite_ready
title ZLY AI Video Studio
set "PYTHONUNBUFFERED=1"
"%PYTHON_EXE%" "%CD%\backend\dev_reloader.py" --host 0.0.0.0 --port 7865 %SSL_ARGS%
set "WEBUI_EXIT_CODE=%errorlevel%"
if defined VITE_LISTENING_PID taskkill /pid %VITE_LISTENING_PID% /t /f >nul 2>nul

if not "%WEBUI_EXIT_CODE%"=="0" pause
exit /b %WEBUI_EXIT_CODE%

:ensure_lan_firewall
powershell -NoProfile -Command "$needsElevation = $false; foreach ($port in 5173,7865) { $name = 'ZLY AI Video Studio LAN ' + $port; $rule = Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue; if (-not ($rule | Where-Object { $_.Enabled -eq 'True' -and $_.Direction -eq 'Inbound' -and $_.Action -eq 'Allow' -and ([string]$_.Profile -match 'Private') -and ([string]$_.Profile -match 'Domain') })) { $needsElevation = $true } }; if ($needsElevation) { $payload = 'foreach ($port in 5173,7865) { $name = ''ZLY AI Video Studio LAN '' + $port; $rule = Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue; if ($rule) { $rule | Set-NetFirewallRule -Enabled True -Profile Private,Domain -Direction Inbound -Action Allow -ErrorAction Stop } else { New-NetFirewallRule -DisplayName $name -Direction Inbound -Protocol TCP -LocalPort $port -Action Allow -Profile Private,Domain -ErrorAction Stop | Out-Null } }'; $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($payload)); try { $child = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -ArgumentList ('-NoProfile -ExecutionPolicy Bypass -EncodedCommand ' + $encoded) -Verb RunAs -WindowStyle Hidden -Wait -PassThru; if ($child.ExitCode -ne 0) { exit 1 } } catch { exit 1 } }; foreach ($port in 5173,7865) { $name = 'ZLY AI Video Studio LAN ' + $port; $rule = Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue; if (-not ($rule | Where-Object { $_.Enabled -eq 'True' -and $_.Direction -eq 'Inbound' -and $_.Action -eq 'Allow' -and ([string]$_.Profile -match 'Private') -and ([string]$_.Profile -match 'Domain') })) { exit 1 } }; exit 0"
exit /b %errorlevel%

:detect_lan_ipv4
set "LAN_IPV4="
for /f "usebackq delims=" %%I in (`powershell -NoProfile -Command "$cfg = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -ne $null -and $_.NetAdapter.Status -ne 'Disconnected' } | Select-Object -First 1; if ($cfg) { @($cfg.IPv4Address)[0].IPAddress }"`) do set "LAN_IPV4=%%I"
exit /b 0

:print_listen_urls
echo Local:  %WEBUI_SCHEME%://127.0.0.1:5173
if defined LAN_IPV4 (
    echo LAN:    %WEBUI_SCHEME%://%LAN_IPV4%:5173
    echo API:    %WEBUI_SCHEME%://%LAN_IPV4%:7865
) else (
    echo LAN:    use this computer IPv4 with port 5173
)
exit /b 0

:path_error
echo Cannot open the workspace directory.
pause
exit /b 1

:python_not_found
echo ComfyUI embedded Python was not found.
pause
exit /b 1

:pnpm_not_found
echo pnpm was not found. Install Node.js and pnpm, then run: pnpm --dir frontend install
pause
exit /b 1

:vite_port_in_use
echo Port 5173 is already in use by another application. Close it, then start ZLY AI Video Studio again.
pause
exit /b 1

:vite_start_failed
echo Vite did not start on port 5173. Check the terminal output, then run: pnpm --dir frontend install
pause
exit /b 1

:ssl_config_error
echo ZLY_AI_VIDEO_STUDIO_SSL_CERTFILE is set but ZLY_AI_VIDEO_STUDIO_SSL_KEYFILE is missing.
pause
exit /b 1

:credential_key_error
echo The local credential key could not be loaded or created.
pause
exit /b 1

:qiniu_install_error
echo Qiniu SDK installation failed. Check the network or install qiniu==7.16.0 with the embedded Python, then retry.
pause
exit /b 1

:requirements_install_error
echo Backend dependency installation failed. Check the network or run: pip install -r backend\requirements.txt
pause
exit /b 1
