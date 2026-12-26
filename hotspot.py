"""Windows 网络连通性检测与移动热点控制模块。"""

from __future__ import annotations

import base64
import ctypes
import re
import socket
import subprocess
import threading
from ctypes import wintypes
from dataclasses import dataclass, field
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


_IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")


@dataclass
class HotspotClient:
    """已连接到移动热点的客户端设备信息。"""

    name: str
    ip: str = ""
    mac: str = ""


@dataclass
class HotspotStatus:
    """热点状态查询或操作结果。"""

    ok: bool
    state: HotspotState
    message: str = ""
    clients: int = 0
    clients_detail: list[HotspotClient] = field(default_factory=list)


def parse_hotspot_client(raw: str) -> HotspotClient | None:
    """解析 `mac|host1,host2` 格式的 WinRT 客户端条目。"""
    if "|" in raw:
        mac_part, hosts_part = raw.split("|", 1)
    else:
        mac_part, hosts_part = raw, ""
    mac = mac_part.strip()
    name = ""
    ip = ""
    for token in (part.strip() for part in hosts_part.split(",") if part.strip()):
        if _IPV4_RE.match(token):
            if not ip:
                ip = token
        elif ":" not in token:
            if not name:
                name = token
    if not name and not ip and not mac:
        return None
    return HotspotClient(name=name or ip or mac, ip=ip, mac=mac)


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
    """查询当前 Windows 移动热点开关状态及已连接设备详情。"""
    script = _PS_COMMON + r"""
$p = Get-TargetProfile
if ($null -eq $p) {
    Write-Output 'STATE:NO_PROFILE'
    exit 0
}
$tm = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($p)
$st = $tm.TetheringOperationalState
Write-Output ('STATE:' + $st)
Write-Output ('CLIENTS:' + $tm.ClientCount)
if ($st -eq 'On' -and $tm.ClientCount -gt 0) {
    try {
        foreach ($c in $tm.GetTetheringClients()) {
            $hosts = ($c.HostNames | ForEach-Object { $_.DisplayName }) -join ','
            Write-Output ('CLIENT:' + $c.MacAddress + '|' + $hosts)
        }
    } catch {}
}
"""
    try:
        code, out, err = _run_powershell(script, timeout=10)
    except subprocess.TimeoutExpired:
        return HotspotStatus(ok=False, state="Unknown", message="查询热点状态超时")
    except Exception as exc:
        return HotspotStatus(ok=False, state="Unknown", message=f"查询热点异常: {exc}")

    if code != 0:
        return HotspotStatus(ok=False, state="Unknown", message=_friendly_error(err or out))

    clients = 0
    clients_detail: list[HotspotClient] = []
    raw_state = None
    for line in out.splitlines():
        if line.startswith("CLIENTS:"):
            try:
                clients = max(0, int(line.split(":", 1)[1].strip()))
            except ValueError:
                clients = 0
        elif line.startswith("CLIENT:"):
            parsed = parse_hotspot_client(line.split(":", 1)[1].strip())
            if parsed is not None:
                clients_detail.append(parsed)
        elif line.startswith("STATE:"):
            raw_state = line.split(":", 1)[1].strip()

    if raw_state is not None:
        if raw_state == "NO_PROFILE":
            return HotspotStatus(ok=False, state="Unknown", message="未检测到可用网络配置文件")
        if raw_state in ("On", "Off", "InTransition"):
            return HotspotStatus(
                ok=True,
                state=raw_state,  # type: ignore[arg-type]
                clients=max(clients, len(clients_detail)),
                clients_detail=clients_detail if raw_state == "On" else [],
            )
        return HotspotStatus(ok=True, state="Unknown", message=f"热点状态: {raw_state}", clients=clients)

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


# ============================================================================
# 智能策略底层能力（纯 ctypes 本地调用，单次 <1ms，无子进程）
# ============================================================================


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", wintypes.BYTE),
        ("BatteryFlag", wintypes.BYTE),
        ("BatteryLifePercent", wintypes.BYTE),
        ("SystemStatusFlag", wintypes.BYTE),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


def parse_power_status(ac_status: int, percent: int, _flag: int) -> tuple[bool, int | None]:
    """解析电源状态：返回 (是否接交流电, 电量百分比或None)。"""
    if percent == 255:
        return True, None
    on_ac = ac_status != 0  # 0=电池供电，1/255=交流电/未知按供电处理避免误关
    return on_ac, max(0, min(100, percent))


def get_power_status() -> tuple[bool, int | None]:
    """获取 (是否接通电源, 电量百分比)。台式机或无电池返回 (True, None)。"""
    sps = _SYSTEM_POWER_STATUS()
    try:
        if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(sps)):
            return parse_power_status(sps.ACLineStatus, sps.BatteryLifePercent, sps.BatteryFlag)
    except Exception:
        pass
    return True, None


def is_auto_rule_satisfied(
    mode: str,
    ssids: list[str],
    exclude_prefixes: list[str],
    online: bool,
    ssid: str | None,
    is_ethernet: bool,
) -> bool:
    """判断当前网络是否满足“联网自动开热点”的规则（黑名单优先）。"""
    if not online:
        return False
    cur = (ssid or "").strip()
    cur_lower = cur.lower()
    for prefix in exclude_prefixes:
        p = (prefix or "").strip().lower()
        if p and cur_lower.startswith(p):
            return False
    if mode == "ethernet_only":
        return is_ethernet
    if mode == "ssid_list":
        if not cur:
            return False
        allowed = {s.strip().lower() for s in ssids if (s or "").strip()}
        return cur_lower in allowed
    return True  # all


class _WLAN_SSID(ctypes.Structure):
    _fields_ = [("uSSIDLength", wintypes.ULONG), ("ucSSID", ctypes.c_ubyte * 32)]


def _get_current_ssid() -> str:
    """通过 wlanapi 读取当前连接的 Wi-Fi SSID（纯本地，不访问外网）。"""
    wlan = ctypes.windll.wlanapi
    h = wintypes.HANDLE()
    negotiated = wintypes.DWORD()
    if wlan.WlanOpenHandle(2, None, ctypes.byref(negotiated), ctypes.byref(h)) != 0:
        return ""
    plist = ctypes.c_void_p()
    try:
        wlan.WlanEnumInterfaces.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
        ]
        wlan.WlanEnumInterfaces.restype = wintypes.DWORD
        if wlan.WlanEnumInterfaces(h, None, ctypes.byref(plist)) != 0 or not plist:
            return ""
        count = ctypes.cast(plist, ctypes.POINTER(wintypes.DWORD))[0]
        # WLAN_INTERFACE_INFO: GUID(16) + strInterfaceDescription WCHAR[256](512) + state DWORD(4) = 532
        for i in range(count):
            base = plist.value + 8 + i * 532
            state = ctypes.c_uint32.from_address(base + 528).value
            if state != 1:  # wlan_interface_state_connected
                continue
            size = wintypes.DWORD()
            pdata = ctypes.c_void_p()
            wlan.WlanQueryInterface.argtypes = [
                wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
            ]
            # wlan_intf_opcode_current_connection = 7
            if wlan.WlanQueryInterface(
                h, ctypes.c_void_p(base), 7, None, ctypes.byref(size), ctypes.byref(pdata), None
            ) != 0 or not pdata:
                continue
            try:
                # WLAN_CONNECTION_ATTRIBUTES x64 布局：
                # isState DWORD@0, wlanConnectionMode DWORD@4, profileName WCHAR[256]@8(512),
                # wlanAssociationAttributes@520: dot11Ssid(uSSIDLength ULONG@520, ucSSID[32]@524)
                ssid_len = ctypes.c_uint32.from_address(pdata.value + 520).value
                raw = ctypes.string_at(pdata.value + 524, min(int(ssid_len), 32))
                for enc in ("utf-8", "gbk"):
                    try:
                        return raw.decode(enc).strip()
                    except UnicodeDecodeError:
                        continue
                return raw.decode("utf-8", "ignore").strip()
            finally:
                wlan.WlanFreeMemory(pdata)
    finally:
        if plist:
            wlan.WlanFreeMemory(plist)
        wlan.WlanCloseHandle(h, None)
    return ""


def _has_ethernet_link() -> bool:
    """判断是否有处于 Up 状态的有线以太网连接（IfType=6, OperStatus=1）。"""
    iph = ctypes.windll.iphlpapi
    size = wintypes.ULONG(0)
    iph.GetAdaptersAddresses.argtypes = [
        wintypes.ULONG, wintypes.ULONG, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(wintypes.ULONG)
    ]
    iph.GetAdaptersAddresses(0, 0x0E, None, None, ctypes.byref(size))
    if not size.value:
        return False
    buf = ctypes.create_string_buffer(size.value)
    if iph.GetAdaptersAddresses(0, 0x0E, None, buf, ctypes.byref(size)) != 0:
        return False
    p = ctypes.cast(buf, ctypes.c_void_p).value
    while p:
        # x64 IP_ADAPTER_ADDRESSES: Length@0, IfIndex@4, Next@8, ..., Mtu@96, IfType@100, OperStatus@104
        if_type = ctypes.c_uint32.from_address(p + 100).value
        op_status = ctypes.c_uint32.from_address(p + 104).value
        if if_type == 6 and op_status == 1:
            return True
        p = ctypes.c_void_p.from_address(p + 8).value
    return False


def get_network_profile_info() -> tuple[str, bool]:
    """返回 (当前 Wi-Fi SSID 或空字符串, 是否有有线网络连接)。"""
    try:
        ssid = _get_current_ssid()
    except Exception:
        ssid = ""
    try:
        eth = _has_ethernet_link()
    except Exception:
        eth = False
    return ssid, eth


def _is_fullscreen_foreground() -> bool:
    """判断当前前台窗口是否为独占全屏、演示模式或无边框全屏。"""
    try:
        # SHQueryUserNotificationState: 3=RUNNING_D3D_FULL_SCREEN, 4=PRESENTATION_MODE
        quns = ctypes.c_int(0)
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(quns)) == 0:
            if quns.value in (3, 4):
                return True
    except Exception:
        pass

    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False

    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    if buf.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        return False

    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", wintypes.DWORD)]

    win_rc = RECT()
    # 使用 DWM 可视边界避免窗口阴影与 DPI 缩放导致的误差；失败时回退 GetWindowRect
    got_dwm = False
    try:
        if ctypes.windll.dwmapi.DwmGetWindowAttribute(
            ctypes.c_void_p(hwnd), 9, ctypes.byref(win_rc), ctypes.sizeof(RECT)
        ) == 0:
            got_dwm = True
    except Exception:
        pass
    if not got_dwm and not user32.GetWindowRect(hwnd, ctypes.byref(win_rc)):
        return False

    hmon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        return False
    m = mi.rcMonitor
    covers_screen = (
        abs(win_rc.left - m.left) <= 2
        and abs(win_rc.top - m.top) <= 2
        and abs(win_rc.right - m.right) <= 2
        and abs(win_rc.bottom - m.bottom) <= 2
    )
    # IsZoomed 且非无边框全屏的普通最大化窗口底部不会覆盖任务栏区域（DWM边界在rcWork底端）
    if covers_screen and user32.IsZoomed(hwnd):
        # 最大化窗口若带任务栏，其 rcWork.bottom < rcMonitor.bottom；只有真正顶满全屏才算
        return m.bottom - mi.rcWork.bottom <= 2 and covers_screen
    return covers_screen


_MEETING_PROCESS_NAMES = {
    "wemeetapp.exe",   # 腾讯会议
    "zoom.exe",        # Zoom
    "teams.exe",       # Microsoft Teams
    "ms-teams.exe",    # 新版 Teams
    "dingtalk.exe",    # 钉钉
    "feishu.exe",      # 飞书
    "skype.exe",       # Skype
}


def _is_meeting_process_running() -> str | None:
    """通过 Toolhelp32 快照查找正在运行的会议软件进程名（纯本地，无子进程）。"""
    krnl = ctypes.windll.kernel32

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    krnl.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = krnl.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    INVALID_HANDLE = ctypes.c_void_p(-1).value
    if not snap or snap == INVALID_HANDLE:
        return None
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        krnl.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        krnl.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        ok = krnl.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            if pe.szExeFile.lower() in _MEETING_PROCESS_NAMES:
                return pe.szExeFile
            ok = krnl.Process32NextW(snap, ctypes.byref(pe))
    finally:
        krnl.CloseHandle(snap)
    return None


def should_defer_shutdown(
    check_fullscreen: bool = True,
    check_meeting: bool = False,
    max_defer_count: int = 6,
    current_count: int = 0,
) -> tuple[bool, str]:
    """判断到点时是否暂缓关机。返回 (是否暂缓, 原因)。超过最大顺延次数不再暂缓。"""
    if current_count >= max_defer_count:
        return False, ""
    if check_fullscreen and _is_fullscreen_foreground():
        return True, "检测到全屏应用/游戏"
    if check_meeting:
        name = _is_meeting_process_running()
        if name:
            return True, f"会议软件运行中（{name}）"
    return False, ""
