"""Windows 开机自启动管理模块（当前用户注册表 Run 项，无需管理员权限）。"""

from __future__ import annotations

import sys
import winreg
from pathlib import Path

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
ENTRY_NAME = "DesktopHotspotShutdownWidget"
APP_PATH = Path(__file__).resolve().parent / "app.py"


def get_launch_command() -> str:
    """生成无黑框后台启动命令。"""
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    runner = pythonw if pythonw.exists() else exe
    return f'"{runner}" "{APP_PATH}"'


def is_autostart_enabled() -> bool:
    """查询当前是否已设置开机自启动。"""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, ENTRY_NAME)
            return bool(str(val).strip())
    except OSError:
        return False


def set_autostart(enable: bool) -> tuple[bool, str]:
    """开启或关闭开机自启动。"""
    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY_PATH,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            if enable:
                winreg.SetValueEx(key, ENTRY_NAME, 0, winreg.REG_SZ, get_launch_command())
                return True, "已开启开机自启动"

            try:
                winreg.DeleteValue(key, ENTRY_NAME)
            except FileNotFoundError:
                pass
            return True, "已关闭开机自启动"
    except PermissionError:
        return False, "权限受限，无法写入开机自启动项"
    except OSError as exc:
        return False, f"设置开机自启动失败: {exc}"
