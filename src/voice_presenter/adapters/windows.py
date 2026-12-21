"""Windows native OS adapter using Win32 API (SendInput, EnumWindows), pycaw, and PowerPoint COM.

Safe to import on Linux/macOS for static checks and unit tests; Win32 bindings
are invoked only when running on Windows (`sys.platform == "win32"`).
"""

from __future__ import annotations

import contextlib
import ctypes
import logging
import os
import sys
import time
from collections.abc import Iterator
from typing import Any

from voice_presenter.adapters.base import OSAdapter
from voice_presenter.models import AudioAction, PptCommand, WindowInfo, WordCommand

logger = logging.getLogger(__name__)

# Windows Virtual-Key codes for canonical key names
VK_CONTROL = 0x11
VK_SHIFT = 0x10
VK_MENU = 0x12  # Alt
VK_LWIN = 0x5B
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF

# Navigation & system keys that require KEYEVENTF_EXTENDEDKEY for reliable delivery
EXTENDED_VKS: frozenset[int] = frozenset(
    {
        0x27,  # VK_RIGHT
        0x25,  # VK_LEFT
        0x26,  # VK_UP
        0x28,  # VK_DOWN
        0x22,  # VK_NEXT (Page Down)
        0x21,  # VK_PRIOR (Page Up)
        0x24,  # VK_HOME
        0x23,  # VK_END
        0x5B,  # VK_LWIN
        0x5C,  # VK_RWIN
        0x2D,  # VK_INSERT
        0x2E,  # VK_DELETE
    }
)

WIN_KEY_MAP: dict[str, tuple[list[int], int]] = {
    "right": ([], 0x27),          # VK_RIGHT
    "left": ([], 0x25),           # VK_LEFT
    "up": ([], 0x26),             # VK_UP
    "down": ([], 0x28),           # VK_DOWN
    "page_down": ([], 0x22),      # VK_NEXT
    "page_up": ([], 0x21),        # VK_PRIOR
    "home": ([], 0x24),           # VK_HOME
    "end": ([], 0x23),            # VK_END
    "f5": ([], 0x74),             # VK_F5
    "f11": ([], 0x7A),            # VK_F11
    "escape": ([], 0x1B),         # VK_ESCAPE
    "space": ([], 0x20),          # VK_SPACE
    "enter": ([], 0x0D),          # VK_RETURN
    "tab": ([], 0x09),            # VK_TAB
    "b": ([], 0x42),              # 'B' (black screen in PowerPoint/Impress)
    "w": ([], 0x57),              # 'W' (white screen in PowerPoint/Impress)
    "ctrl+tab": ([VK_CONTROL], 0x09),
    "ctrl+shift+tab": ([VK_CONTROL, VK_SHIFT], 0x09),
    "ctrl+1": ([VK_CONTROL], 0x31),
    "ctrl+2": ([VK_CONTROL], 0x32),
    "ctrl+3": ([VK_CONTROL], 0x33),
    "ctrl+4": ([VK_CONTROL], 0x34),
    "ctrl+5": ([VK_CONTROL], 0x35),
    "ctrl+6": ([VK_CONTROL], 0x36),
    "ctrl+7": ([VK_CONTROL], 0x37),
    "ctrl+8": ([VK_CONTROL], 0x38),
    "ctrl+9": ([VK_CONTROL], 0x39),
    "ctrl+plus": ([VK_CONTROL], 0xBB),   # VK_OEM_PLUS
    "ctrl+minus": ([VK_CONTROL], 0xBD),  # VK_OEM_MINUS
    "ctrl+0": ([VK_CONTROL], 0x30),
    "ctrl+l": ([VK_CONTROL], 0x4C),
    "ctrl+n": ([VK_CONTROL], 0x4E),
    "ctrl+s": ([VK_CONTROL], 0x53),
    "ctrl+w": ([VK_CONTROL], 0x57),
    "alt+tab": ([VK_MENU], 0x09),
    "super+f": ([VK_LWIN], 0x46),
    "media_play_pause": ([], 0xB3),  # VK_MEDIA_PLAY_PAUSE
}

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
DWMWA_CLOAKED = 14
SHELL_WINDOW_CLASSES: frozenset[str] = frozenset(
    {
        "Progman",
        "WorkerW",
        "Shell_TrayWnd",
        "Shell_SecondaryTrayWnd",
        "Windows.UI.Core.CoreWindow",
    }
)


def _resolve_pycaw_endpoint_volume(audio_device: Any, i_audio_endpoint_volume: Any, clsctx: Any) -> Any:
    """Resolve IAudioEndpointVolume across both pycaw >= 20251023 (.EndpointVolume) and older versions."""
    endpoint = getattr(audio_device, "EndpointVolume", None)
    if endpoint is not None:
        return endpoint
    interface = audio_device.Activate(i_audio_endpoint_volume._iid_, clsctx, None)
    return interface.QueryInterface(i_audio_endpoint_volume)


@contextlib.contextmanager
def _com_apartment() -> Iterator[None]:
    """Initialize COM STA on the current thread (required for GUI worker threads on Windows)."""
    initialized_pythoncom = False
    initialized_comtypes = False
    try:
        try:
            import pythoncom

            pythoncom.CoInitialize()
            initialized_pythoncom = True
        except Exception:  # noqa: BLE001 — fall back to comtypes if pywin32 COM unavailable
            try:
                import comtypes

                comtypes.CoInitialize()
                initialized_comtypes = True
            except Exception as exc:  # noqa: BLE001
                logger.debug("COM init unavailable: %s", exc)
        yield
    finally:
        if initialized_pythoncom:
            try:
                import pythoncom

                pythoncom.CoUninitialize()
            except Exception as exc:  # noqa: BLE001
                logger.debug("pythoncom CoUninitialize failed: %s", exc)
        if initialized_comtypes:
            try:
                import comtypes

                comtypes.CoUninitialize()
            except Exception as exc:  # noqa: BLE001
                logger.debug("comtypes CoUninitialize failed: %s", exc)


def _build_win32_sendinput_types() -> Any:
    """Define Win32 INPUT ctypes structs lazily on Windows."""
    ulong_ptr = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_ushort),
            ("wScan", ctypes.c_ushort),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ulong_ptr),
        ]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", ctypes.c_long),
            ("dy", ctypes.c_long),
            ("mouseData", ctypes.c_ulong),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ulong_ptr),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", ctypes.c_ulong),
            ("wParamL", ctypes.c_ushort),
            ("wParamH", ctypes.c_ushort),
        ]

    class _INPUTunion(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", ctypes.c_ulong), ("ii", _INPUTunion)]

    return INPUT, KEYBDINPUT, _INPUTunion


def _windows_desktop_dir():
    """Resolve the user's real Desktop directory (handles OneDrive-redirected Desktops)."""
    from pathlib import Path

    try:
        from win32com.shell import shell, shellcon  # type: ignore[import-not-found]

        p = shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0)
        if p:
            return Path(p)
    except Exception as exc:  # noqa: BLE001
        logger.debug("SHGetFolderPath desktop lookup failed: %s", exc)
    return Path.home() / "Desktop"


class WindowsOSAdapter(OSAdapter):
    """Native Windows desktop controller using Win32 APIs, pycaw, and optional PowerPoint COM."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("WindowsOSAdapter can only be instantiated on Windows.")
        from ctypes import wintypes

        self._input_cls, self._kb_cls, self._union_cls = _build_win32_sendinput_types()
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        try:
            self._dwmapi: Any = ctypes.WinDLL("dwmapi", use_last_error=True)
            self._dwmapi.DwmGetWindowAttribute.argtypes = [
                wintypes.HWND,
                wintypes.DWORD,
                wintypes.LPVOID,
                wintypes.DWORD,
            ]
            self._dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
        except OSError:
            self._dwmapi = None

        # Explicit 64-bit-safe argtypes/restype to prevent HANDLE/HWND truncation
        self._kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self._kernel32.OpenProcess.restype = wintypes.HANDLE
        self._kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self._kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32.CloseHandle.restype = wintypes.BOOL
        self._kernel32.GetCurrentThreadId.argtypes = []
        self._kernel32.GetCurrentThreadId.restype = wintypes.DWORD

        self._user32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]
        self._user32.SendInput.restype = wintypes.UINT
        self._user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
        self._user32.MapVirtualKeyW.restype = wintypes.UINT
        self._user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self._user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        self._user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        self._user32.AttachThreadInput.restype = wintypes.BOOL

        self._current_desktop = 1

    @property
    def name(self) -> str:
        return "windows-win32"

    def _send_inputs(self, inputs: list[Any]) -> None:
        if not inputs:
            return
        arr = (self._input_cls * len(inputs))(*inputs)
        sent = self._user32.SendInput(
            len(inputs), ctypes.byref(arr), ctypes.sizeof(self._input_cls)
        )
        if sent == 0:
            err = ctypes.get_last_error()
            logger.warning("Win32 SendInput sent 0/%d events (last_error=%d)", len(inputs), err)

    def _vk_event(self, vk: int, key_up: bool = False) -> Any:
        flags = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
        if key_up:
            flags |= KEYEVENTF_KEYUP
        scan = int(self._user32.MapVirtualKeyW(vk, 0))
        ki = self._kb_cls(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
        return self._input_cls(type=INPUT_KEYBOARD, ii=self._union_cls(ki=ki))

    def _unicode_event(self, code_unit: int, key_up: bool = False) -> Any:
        flags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if key_up else 0)
        ki = self._kb_cls(wVk=0, wScan=code_unit, dwFlags=flags, time=0, dwExtraInfo=0)
        return self._input_cls(type=INPUT_KEYBOARD, ii=self._union_cls(ki=ki))

    def _process_name_for_pid(self, pid: int) -> str:
        process_query_limited_info = 0x1000
        handle = self._kernel32.OpenProcess(process_query_limited_info, False, pid)
        if not handle:
            return "unknown"
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = ctypes.c_ulong(len(buf))
            if self._kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                full_path = buf.value
                return full_path.rsplit("\\", 1)[-1].removesuffix(".exe")
            return "unknown"
        finally:
            self._kernel32.CloseHandle(handle)

    def _is_window_cloaked(self, hwnd: int) -> bool:
        if self._dwmapi is None:
            return False
        cloaked = ctypes.c_int(0)
        hr = self._dwmapi.DwmGetWindowAttribute(
            hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
        )
        return hr == 0 and cloaked.value != 0

    def _is_powerpoint_window(self, window_id: str) -> bool:
        try:
            import win32process

            hwnd = int(window_id)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            return self._process_name_for_pid(pid).lower() == "powerpnt"
        except Exception:  # noqa: BLE001
            return False

    def list_windows(self) -> list[WindowInfo]:
        import win32con
        import win32gui
        import win32process

        own_pid = os.getpid()
        fg_hwnd = win32gui.GetForegroundWindow()
        windows: list[WindowInfo] = []

        def _enum_cb(hwnd: int, _: Any) -> bool:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = win32gui.GetWindowText(hwnd).strip()
            if not title:
                return True
            try:
                cls_name = win32gui.GetClassName(hwnd)
                if cls_name in SHELL_WINDOW_CLASSES:
                    return True
                ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
                is_tool = bool(ex_style & win32con.WS_EX_TOOLWINDOW)
                is_app = bool(ex_style & win32con.WS_EX_APPWINDOW)
                if is_tool and not is_app:
                    return True
                if win32gui.GetWindow(hwnd, win32con.GW_OWNER) and not is_app:
                    return True
                if self._is_window_cloaked(hwnd):
                    return True
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid == own_pid:
                    return True
                app_name = self._process_name_for_pid(pid)
            except Exception:  # noqa: BLE001 — skip transient closing windows
                return True

            windows.append(
                WindowInfo(
                    id=str(hwnd),
                    app=app_name,
                    title=title,
                    workspace=None,
                    focused=(hwnd == fg_hwnd),
                    extra={"pid": pid},
                )
            )
            return True

        win32gui.EnumWindows(_enum_cb, None)
        windows.sort(key=lambda w: (not w.focused, w.app.lower(), w.title.lower()))
        return windows

    def focus_window(self, window_id: str) -> None:
        import win32con
        import win32gui

        hwnd = int(window_id)
        if not win32gui.IsWindow(hwnd):
            raise RuntimeError(f"Window handle {window_id} no longer exists.")

        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)

        # Work around Windows 10/11 foreground lock safely
        fg_hwnd = win32gui.GetForegroundWindow()
        cur_tid = int(self._kernel32.GetCurrentThreadId())
        fg_tid = int(self._user32.GetWindowThreadProcessId(fg_hwnd, None)) if fg_hwnd else 0
        attached = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached = bool(self._user32.AttachThreadInput(fg_tid, cur_tid, True))
            win32gui.BringWindowToTop(hwnd)
            try:
                win32gui.SetForegroundWindow(hwnd)
            except Exception:  # noqa: BLE001 — retry after unlocking foreground via Alt tap
                self._send_inputs([self._vk_event(VK_MENU), self._vk_event(VK_MENU, key_up=True)])
                time.sleep(0.03)
                win32gui.SetForegroundWindow(hwnd)
        finally:
            if attached:
                self._user32.AttachThreadInput(fg_tid, cur_tid, False)
        time.sleep(0.05)

    def switch_workspace(self, workspace: int) -> None:
        """Step between Windows Virtual Desktops via Win+Ctrl+Left/Right."""
        delta = workspace - self._current_desktop
        if delta == 0:
            return
        direction_vk = 0x27 if delta > 0 else 0x25  # VK_RIGHT / VK_LEFT
        for _ in range(abs(delta)):
            events = [
                self._vk_event(VK_LWIN),
                self._vk_event(VK_CONTROL),
                self._vk_event(direction_vk),
                self._vk_event(direction_vk, key_up=True),
                self._vk_event(VK_CONTROL, key_up=True),
                self._vk_event(VK_LWIN, key_up=True),
            ]
            self._send_inputs(events)
            time.sleep(0.12)
        self._current_desktop = workspace

    def send_key(
        self,
        key: str,
        target_window_id: str | None = None,
        repeat: int = 1,
    ) -> None:
        canonical = key.strip().lower()
        if canonical not in WIN_KEY_MAP:
            raise ValueError(f"Unsupported key for Windows adapter: {key!r}")

        if target_window_id:
            self.focus_window(target_window_id)

        mods, vk = WIN_KEY_MAP[canonical]
        for i in range(max(1, repeat)):
            events = [self._vk_event(m) for m in mods]
            events.append(self._vk_event(vk))
            events.append(self._vk_event(vk, key_up=True))
            events.extend(self._vk_event(m, key_up=True) for m in reversed(mods))
            self._send_inputs(events)
            if i + 1 < repeat:
                time.sleep(0.06)

    def type_text(self, text: str) -> None:
        """Type Unicode text via KEYEVENTF_UNICODE (handles Polish diacritics cleanly)."""
        if not text:
            return
        events = []
        raw = text.encode("utf-16-le")
        for i in range(0, len(raw), 2):
            code_unit = int.from_bytes(raw[i : i + 2], "little")
            events.append(self._unicode_event(code_unit, key_up=False))
            events.append(self._unicode_event(code_unit, key_up=True))
        self._send_inputs(events)

    def set_audio(self, action: AudioAction) -> None:
        # Prefer pycaw Core Audio API inside a COM apartment; fall back to media keys on any COM/API error
        try:
            with _com_apartment():
                from comtypes import CLSCTX_ALL
                from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

                devices = AudioUtilities.GetSpeakers()
                volume = _resolve_pycaw_endpoint_volume(devices, IAudioEndpointVolume, CLSCTX_ALL)

                if action == "mute":
                    volume.SetMute(1, None)
                elif action == "unmute":
                    volume.SetMute(0, None)
                elif action == "toggle_mute":
                    volume.SetMute(0 if volume.GetMute() else 1, None)
                elif action == "volume_up":
                    cur = volume.GetMasterVolumeLevelScalar()
                    volume.SetMasterVolumeLevelScalar(min(1.0, cur + 0.06), None)
                elif action == "volume_down":
                    cur = volume.GetMasterVolumeLevelScalar()
                    volume.SetMasterVolumeLevelScalar(max(0.0, cur - 0.06), None)
                return
        except Exception as exc:  # noqa: BLE001 — catches COMError, AttributeError, ImportError
            logger.debug("pycaw unavailable (%s); falling back to media keys", exc)
            vk_map = {
                "mute": VK_VOLUME_MUTE,
                "unmute": VK_VOLUME_MUTE,
                "toggle_mute": VK_VOLUME_MUTE,
                "volume_up": VK_VOLUME_UP,
                "volume_down": VK_VOLUME_DOWN,
            }
            vk = vk_map[action]
            self._send_inputs([self._vk_event(vk), self._vk_event(vk, key_up=True)])

    def ppt_slide(
        self,
        command: PptCommand,
        slide_number: int | None = None,
        target_window_id: str | None = None,
    ) -> None:
        """Use PowerPoint COM automation when PowerPoint is targeted (or no other app is specified)."""
        use_ppt_com = target_window_id is None or self._is_powerpoint_window(target_window_id)
        if use_ppt_com:
            try:
                with _com_apartment():
                    import win32com.client

                    ppt = win32com.client.GetActiveObject("PowerPoint.Application")
                    if command == "start" and ppt.Presentations.Count > 0:
                        ppt.ActivePresentation.SlideShowSettings.Run()
                        return
                    if ppt.SlideShowWindows.Count > 0:
                        view = ppt.SlideShowWindows(1).View
                        if command == "next":
                            view.Next()
                            return
                        if command == "previous":
                            view.Previous()
                            return
                        if command == "first":
                            view.First()
                            return
                        if command == "last":
                            view.Last()
                            return
                        if command == "goto" and slide_number is not None:
                            total = int(ppt.ActivePresentation.Slides.Count)
                            clamped = max(1, min(slide_number, total)) if total > 0 else slide_number
                            view.GotoSlide(clamped)
                            return
                        if command == "exit":
                            view.Exit()
                            return
                        if command == "black_screen":
                            # 3 = ppSlideShowBlackScreen, 1 = ppSlideShowRunning
                            view.State = 1 if view.State == 3 else 3
                            return
            except Exception as exc:  # noqa: BLE001 — catches pywintypes.com_error when PPT closed
                logger.debug("PowerPoint COM inactive (%s); falling back to keystrokes", exc)

        # Fallback to universal keystrokes (Google Slides, PDF, LibreOffice, etc.)
        super().ppt_slide(command, slide_number=slide_number, target_window_id=target_window_id)

    def word_doc(self, command: WordCommand, filename: str | None = None) -> None:
        """Native Microsoft Word COM automation for reliable document creation, save-as, and close."""
        import re
        from pathlib import Path

        try:
            with _com_apartment():
                import win32com.client

                try:
                    word = win32com.client.GetActiveObject("Word.Application")
                except Exception:
                    if command == "new":
                        word = win32com.client.Dispatch("Word.Application")
                        word.Visible = True
                    else:
                        raise

                if command == "new":
                    word.Visible = True
                    word.Documents.Add()
                    word.Activate()
                    return

                if command == "quit_no_save":
                    # wdDoNotSaveChanges = 0
                    word.Quit(0)
                    return

                if command == "quit":
                    if word.Documents.Count == 0 or all(
                        bool(word.Documents(i).Saved) for i in range(1, word.Documents.Count + 1)
                    ):
                        word.Quit(0)
                    else:
                        # Ask user via Word's native prompt instead of silently discarding work
                        word.Activate()
                        try:
                            word.Quit(-2)  # wdPromptToSaveChanges = -2
                        except Exception as exc:  # noqa: BLE001 — user clicked Cancel in Save dialog
                            logger.debug("Word Quit(-2) cancelled: %s", exc)
                    return

                if word.Documents.Count == 0:
                    return

                doc = word.ActiveDocument
                if command == "save":
                    if getattr(doc, "Path", ""):
                        doc.Save()
                    else:
                        word.Activate()
                        self.send_key("ctrl+s")
                    return

                if command == "save_as":
                    clean = re.sub(r'[\\/:*?"<>|]+', "", (filename or "").strip()).strip(" .")
                    if not clean:
                        word.Activate()
                        self.send_key("ctrl+s")
                        return
                    if not clean.lower().endswith(".docx"):
                        clean = f"{clean}.docx"
                    desktop = _windows_desktop_dir()
                    target = desktop if desktop.is_dir() else Path.home()
                    doc.SaveAs2(str(target / clean))
                    return

                if command == "close_no_save":
                    doc.Close(0)  # wdDoNotSaveChanges = 0
                    return

                if command == "close":
                    if bool(doc.Saved):
                        doc.Close(0)
                    else:
                        word.Activate()
                        try:
                            doc.Close(-2)  # wdPromptToSaveChanges = -2
                        except Exception as exc:  # noqa: BLE001 — user clicked Cancel in Save dialog
                            logger.debug("Word Close(-2) cancelled: %s", exc)
                    return
        except Exception as exc:  # noqa: BLE001 — fall back to keystrokes if Word COM unavailable
            logger.debug("Word COM inactive/failed (%s); falling back to keystrokes", exc)

        super().word_doc(command, filename=filename)

    def health_check(self) -> dict[str, str]:
        checks = {"adapter": self.name}
        for mod in ("win32gui", "win32com.client", "pycaw"):
            try:
                __import__(mod)
                checks[mod] = "ok"
            except ImportError:
                checks[mod] = "missing (fallback active)"
        return checks
