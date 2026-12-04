"""Gives the app's shortcuts the name Windows uses to recognize it, so pinning to the taskbar lasts.

The window says it's "SharedCanvas.App". Windows only keeps a pin if a shortcut says the same: without one, the pin is tied
to the running window and goes when it closes. Run with no arguments to set up the desktop and Start menu shortcuts.
"""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import POINTER, Structure, Union, byref, c_ushort, c_void_p, c_wchar_p
from ctypes.wintypes import DWORD
from pathlib import Path

APP_ID = "SharedCanvas.App"
ROOT = Path(__file__).resolve().parent
VT_LPWSTR = 31
STGM_READWRITE = 2


def _interfaces():
    import comtypes
    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

    class PROPERTYKEY(Structure):
        _fields_ = [("fmtid", GUID), ("pid", DWORD)]

    class _VALUE(Union):
        _fields_ = [("pwszVal", c_wchar_p), ("padding", ctypes.c_byte * 16)]

    class PROPVARIANT(Structure):
        _fields_ = [("vt", c_ushort), ("r1", c_ushort), ("r2", c_ushort), ("r3", c_ushort), ("value", _VALUE)]

    class IPropertyStore(IUnknown):
        _iid_ = GUID("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")
        _methods_ = [
            COMMETHOD([], HRESULT, "GetCount", (["out"], POINTER(DWORD), "count")),
            COMMETHOD([], HRESULT, "GetAt", (["in"], DWORD, "index"), (["out"], POINTER(PROPERTYKEY), "key")),
            COMMETHOD([], HRESULT, "GetValue", (["in"], POINTER(PROPERTYKEY), "key"), (["in", "out"], POINTER(PROPVARIANT), "value")),
            COMMETHOD([], HRESULT, "SetValue", (["in"], POINTER(PROPERTYKEY), "key"), (["in"], POINTER(PROPVARIANT), "value")),
            COMMETHOD([], HRESULT, "Commit"),
        ]
    key = PROPERTYKEY(GUID("{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}"), 5)  # System.AppUserModel.ID
    return comtypes, IPropertyStore, PROPVARIANT, key


def write(path: Path, target: str, arguments: str, folder: str, icon: str, app_id: str = APP_ID) -> None:
    """Makes or updates a shortcut, with the app's name on it."""
    comtypes, IPropertyStore, PROPVARIANT, key = _interfaces()
    from comtypes.persist import IPersistFile
    from comtypes.shelllink import IShellLinkW, ShellLink
    comtypes.CoInitialize()
    link = comtypes.CoCreateInstance(ShellLink._reg_clsid_, IShellLinkW)
    link.SetPath(target)
    link.SetArguments(arguments)
    link.SetWorkingDirectory(folder)
    link.SetIconLocation(icon, 0)
    link.SetDescription("Shared Canvas")
    value = PROPVARIANT()
    value.vt = VT_LPWSTR
    value.value.pwszVal = app_id
    store = link.QueryInterface(IPropertyStore)
    store.SetValue(byref(key), byref(value))
    store.Commit()
    path.parent.mkdir(parents=True, exist_ok=True)
    link.QueryInterface(IPersistFile).Save(str(path), True)


def read_id(path: Path) -> str:
    comtypes, IPropertyStore, PROPVARIANT, key = _interfaces()
    from comtypes.persist import IPersistFile
    from comtypes.shelllink import IShellLinkW, ShellLink
    comtypes.CoInitialize()
    link = comtypes.CoCreateInstance(ShellLink._reg_clsid_, IShellLinkW)
    link.QueryInterface(IPersistFile).Load(str(path), STGM_READWRITE)
    store = link.QueryInterface(IPropertyStore)
    found = PROPVARIANT()
    store._IPropertyStore__com_GetValue(byref(key), byref(found))
    return found.value.pwszVal or ""


def set_up() -> list[Path]:
    desktop = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, desktop)
    places = [Path(desktop.value) / "Shared Canvas.lnk", Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Shared Canvas.lnk"]
    python = ROOT / "backend" / ".venv" / "Scripts" / "pythonw.exe"
    for place in places:
        write(place, str(python), f'"{ROOT / "app_window.py"}"', str(ROOT), str(ROOT / "app_icon.ico"))
    return places


if __name__ == "__main__":
    for made in set_up():
        print(made, read_id(made))
    sys.exit(0)
