"""Windows 网络连通性检测与移动热点控制模块。"""

from __future__ import annotations

import base64
import ctypes
import socket
import subprocess
from dataclasses import dataclass
from typing import Literal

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
