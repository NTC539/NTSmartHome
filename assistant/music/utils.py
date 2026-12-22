import re
import socket
import subprocess

def port_open(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
        return True
    except OSError:
        return False

def chrome_using_profile(profile_path: str) -> bool:
    """Грубая проверка: есть ли процесс chrome.exe с данным --user-data-dir."""
    try:
        ps = (
            "Get-CimInstance Win32_Process -Filter \"name='chrome.exe'\" "
            "| Select-Object -ExpandProperty CommandLine"
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=5,
            encoding="utf-8", errors="replace"
        )
        return profile_path.lower() in (result.stdout or "").lower()
    except Exception:
        return False

def dismiss_dialogs(page) -> None:
    for txt in ("Продолжить прослушивание", "Продолжить"):
        try:
            btn = page.get_by_role("button", name=re.compile(txt, re.I)).first
            if btn.count() and btn.is_visible():
                btn.click(timeout=1500)
        except Exception:
            pass

def now_playing() -> str | None:
    """Текущий трек через Windows Media Session (PowerShell + SMTC)."""
    ps_script = r'''
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
    Function Await($WinRtTask, $ResultType) {
        $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
        $netTask = $asTask.Invoke($null, @($WinRtTask))
        $netTask.Wait(-1) | Out-Null
        $netTask.Result
    }
    [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime] | Out-Null
    [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties,Windows.Media.Control,ContentType=WindowsRuntime] | Out-Null
    $manager = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
    $session = $manager.GetCurrentSession()
    if ($session) {
        $props = Await ($session.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
        "$($props.Title)`t$($props.Artist)"
    }
    '''
    try:
        result = subprocess.run(
            ['powershell', '-NoProfile', '-NonInteractive', '-Command', ps_script],
            capture_output=True, text=True, timeout=5, encoding='utf-8', errors='replace'
        )
        if result.returncode == 0 and result.stdout.strip():
            parts = result.stdout.strip().split('\t')
            if len(parts) >= 2 and parts[0]:
                return f"{parts[0]} — {parts[1]}".strip(" —")
            elif parts[0]:
                return parts[0]
    except Exception:
        pass
    return None