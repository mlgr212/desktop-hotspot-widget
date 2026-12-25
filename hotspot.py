"""Windows 网络连通性检测与移动热点控制模块。"""

from __future__ import annotations

import base64
import ctypes
import socket
import subprocess
import threading
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Literal

HotspotState = Literal["On", "Off", "InTransition", "Unknown"]

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_PS_COMMON = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Networking.Connectivity.NetworkInformation, Windows.Networking.Connectivity, ContentType = WindowsRuntime] | Out-Null
[Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager, Windows.Networking.NetworkOperators, ContentType = WindowsRuntime] | Out-Null

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and
    $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await-WinRT($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

function Get-TargetProfile {
    $p = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
    if ($null -eq $p) {
        $profiles = [Windows.Networking.Connectivity.NetworkInformation]::GetConnectionProfiles()
        if ($profiles -and $profiles.Count -gt 0) {
            $p = $profiles[0]
        }
    }
    return $p
}
"""


@dataclass
class HotspotStatus:
    """热点状态查询或操作结果。"""

    ok: bool
    state: HotspotState
    message: str = ""


def _run_powershell(script: str, timeout: int = 12) -> tuple[int, str, str]:
    """以隐藏窗口方式运行 PowerShell 脚本（UTF-16LE EncodedCommand）。"""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    proc = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-EncodedCommand",
            encoded,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_CREATE_NO_WINDOW,
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _friendly_error(raw: str) -> str:
    """将底层异常信息转换为简洁的中文提示。"""
    lower = raw.lower()
    if "0x80070005" in lower or "access is denied" in lower or "unauthorizedaccess" in lower:
        return "权限受限：无法访问移动热点接口（可尝试以管理员身份运行或检查系统隐私权限）"
    if "disabledbyhardwarelimitation" in lower or "not supported" in lower:
        return "当前电脑硬件不支持移动热点（需具备无线网卡）"
    if "disabledbygroupPolicy".lower() in lower:
        return "移动热点已被系统策略禁用"
    if "no_profile" in lower:
        return "未检测到可用网络配置文件，无法控制热点"
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    return lines[0] if lines else "操作移动热点失败"


class _OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_ulonglong),
        ("InternalHigh", ctypes.c_ulonglong),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


class NetworkChangeListener:
    """基于 IPHLPAPI NotifyAddrChange 的网卡地址变更通知：网络变化时触发回调，平时零 CPU 自旋。"""

    _ERROR_IO_PENDING = 997
    _INFINITE = 0xFFFFFFFF
    _WAIT_OBJECT_0 = 0

    def __init__(self, callback: Callable[[], None]) -> None:
        self._callback = callback
        self._stop_event = None
        self._hev = None
        self._thread: threading.Thread | None = None
        self._ov: _OVERLAPPED | None = None
        self._h_notify: wintypes.HANDLE | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            krnl = ctypes.windll.kernel32
            self._stop_event = krnl.CreateEventW(None, True, False, None)
            self._hev = krnl.CreateEventW(None, True, False, None)
            if not self._stop_event or not self._hev:
                self._close_handles()
                return
            self._thread = threading.Thread(target=self._run, name="NetAddrWatch", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            if self._stop_event:
                ctypes.windll.kernel32.SetEvent(wintypes.HANDLE(self._stop_event))
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def _close_handles(self) -> None:
        krnl = ctypes.windll.kernel32
        for h in (self._hev, self._stop_event):
            if h:
                krnl.CloseHandle(wintypes.HANDLE(h))
        self._hev = None
        self._stop_event = None

    def _run(self) -> None:
        krnl = ctypes.windll.kernel32
        iphlpapi = ctypes.windll.iphlpapi
        ov = _OVERLAPPED()
        h_notify = wintypes.HANDLE()

        def register() -> bool:
            nonlocal ov, h_notify
            krnl.ResetEvent(wintypes.HANDLE(self._hev))
            ov = _OVERLAPPED()
            ov.hEvent = wintypes.HANDLE(self._hev)
            h_notify = wintypes.HANDLE()
            ret = iphlpapi.NotifyAddrChange(ctypes.byref(h_notify), ctypes.byref(ov))
            return ret in (0, self._ERROR_IO_PENDING)

        active = register()
        try:
            while True:
                handles = (wintypes.HANDLE * 2)(self._stop_event, self._hev)
                wait_ret = krnl.WaitForMultipleObjects(2, handles, False, self._INFINITE)
                if wait_ret == self._WAIT_OBJECT_0 or not self._stop_event:
                    break  # stop_event signaled
                if wait_ret == self._WAIT_OBJECT_0 + 1:
                    # 网卡地址变化：先取消旧句柄再回调、重新注册
                    if active:
                        iphlpapi.CancelIPChangeNotify(ctypes.byref(ov))
                        active = False
                    try:
                        self._callback()
                    except Exception:
                        pass
                    active = register()
        finally:
            if active and ov.hEvent:
                iphlpapi.CancelIPChangeNotify(ctypes.byref(ov))
            if h_notify and h_notify.value:
                krnl.CloseHandle(h_notify)
            with self._lock:
                self._close_handles()


def is_internet_connected(timeout: float = 1.5) -> bool:
    """快速检测电脑是否已连接互联网（先查 WinINet 状态，再做轻量 TCP 探测）。"""
    try:
        flags = ctypes.c_ulong()
        connected = ctypes.windll.wininet.InternetGetConnectedState(ctypes.byref(flags), 0)
        if not connected:
            return False
    except Exception:
        pass

    for host, port in (("223.5.5.5", 53), ("119.29.29.29", 53)):
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def get_hotspot_status() -> HotspotStatus:
    """查询当前 Windows 移动热点开关状态。"""
    script = _PS_COMMON + r"""
$p = Get-TargetProfile
if ($null -eq $p) {
    Write-Output 'STATE:NO_PROFILE'
    exit 0
}
$tm = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($p)
Write-Output ('STATE:' + $tm.TetheringOperationalState)
"""
    try:
        code, out, err = _run_powershell(script, timeout=10)
    except subprocess.TimeoutExpired:
        return HotspotStatus(ok=False, state="Unknown", message="查询热点状态超时")
    except Exception as exc:
        return HotspotStatus(ok=False, state="Unknown", message=f"查询热点异常: {exc}")

    if code != 0:
        return HotspotStatus(ok=False, state="Unknown", message=_friendly_error(err or out))

    for line in out.splitlines():
        if line.startswith("STATE:"):
            raw_state = line.split(":", 1)[1].strip()
            if raw_state == "NO_PROFILE":
                return HotspotStatus(ok=False, state="Unknown", message="未检测到可用网络配置文件")
            if raw_state in ("On", "Off", "InTransition"):
                return HotspotStatus(ok=True, state=raw_state)  # type: ignore[arg-type]
            return HotspotStatus(ok=True, state="Unknown", message=f"热点状态: {raw_state}")

    return HotspotStatus(ok=False, state="Unknown", message="未能解析热点状态")


def set_hotspot(enable: bool) -> HotspotStatus:
    """开启或关闭 Windows 移动热点。"""
    action = "StartTetheringAsync" if enable else "StopTetheringAsync"
    target_state: HotspotState = "On" if enable else "Off"
    script = _PS_COMMON + f"""
$p = Get-TargetProfile
if ($null -eq $p) {{
    Write-Output 'RESULT:NO_PROFILE'
    exit 0
}}
$cap = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::GetTetheringCapabilityFromConnectionProfile($p)
if ($cap -ne [Windows.Networking.NetworkOperators.TetheringCapability]::Enabled) {{
    Write-Output ('CAP:' + $cap)
    exit 0
}}
$tm = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($p)
$current = $tm.TetheringOperationalState.ToString()
if ($current -eq '{target_state}') {{
    Write-Output ('STATE:' + $current)
    Write-Output 'OP:Success'
    exit 0
}}
$res = Await-WinRT ($tm.{action}()) ([Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult])
Write-Output ('STATE:' + $tm.TetheringOperationalState)
Write-Output ('OP:' + $res.Status)
if ($res.AdditionalErrorMessage) {{
    Write-Output ('ERR:' + $res.AdditionalErrorMessage)
}}
"""
    try:
        code, out, err = _run_powershell(script, timeout=15)
    except subprocess.TimeoutExpired:
        return HotspotStatus(ok=False, state="Unknown", message="热点操作超时")
    except Exception as exc:
        return HotspotStatus(ok=False, state="Unknown", message=f"热点操作异常: {exc}")

    if code != 0:
        return HotspotStatus(ok=False, state="Unknown", message=_friendly_error(err or out))

    parsed: dict[str, str] = {}
    for line in out.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            parsed[k.strip()] = v.strip()

    if parsed.get("RESULT") == "NO_PROFILE":
        return HotspotStatus(ok=False, state="Unknown", message="未检测到可用网络，无法操作热点")

    if "CAP" in parsed:
        cap = parsed["CAP"]
        return HotspotStatus(ok=False, state="Unknown", message=_friendly_error(cap))

    state_val = parsed.get("STATE", "Unknown")
    state: HotspotState = state_val if state_val in ("On", "Off", "InTransition") else "Unknown"  # type: ignore[assignment]
    op_status = parsed.get("OP", "Unknown")

    if op_status == "Success":
        msg = "移动热点已开启" if enable else "移动热点已关闭"
        return HotspotStatus(ok=True, state=state, message=msg)

    detail = parsed.get("ERR") or op_status
    return HotspotStatus(ok=False, state=state, message=f"热点操作未成功: {detail}")
