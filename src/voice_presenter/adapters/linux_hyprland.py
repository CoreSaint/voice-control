"""Linux Hyprland (Wayland) OS adapter using hyprctl, wtype, and wpctl."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from voice_presenter.adapters.base import OSAdapter
from voice_presenter.models import AudioAction, WindowInfo


def discover_hyprland_signature(runtime_dir: Path | None = None) -> str | None:
    """Find the active Hyprland instance signature when unset/stale in tmux/Herdr/systemd."""
    env_sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    base = runtime_dir or Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    hypr_dir = base / "hypr"

    if env_sig and (hypr_dir / env_sig / ".socket.sock").exists():
        return env_sig

    if not hypr_dir.is_dir():
        return env_sig or None

    candidates = [
        p
        for p in hypr_dir.iterdir()
        if p.is_dir() and (p / ".socket.sock").exists()
    ]
    if not candidates:
        return env_sig or None

    newest = max(candidates, key=lambda p: (p / ".socket.sock").stat().st_mtime)
    return newest.name

# Maps canonical key names -> (hyprctl modifiers, XKB keysym)
HYPR_KEY_MAP: dict[str, tuple[str, str]] = {
    "right": ("", "Right"),
    "left": ("", "Left"),
    "up": ("", "Up"),
    "down": ("", "Down"),
    "page_down": ("", "Page_Down"),
    "page_up": ("", "Page_Up"),
    "home": ("", "Home"),
    "end": ("", "End"),
    "f5": ("", "F5"),
    "f11": ("", "F11"),
    "escape": ("", "Escape"),
    "space": ("", "space"),
    "enter": ("", "Return"),
    "tab": ("", "Tab"),
    "b": ("", "b"),
    "w": ("", "w"),
    "ctrl+tab": ("CTRL", "Tab"),
    "ctrl+shift+tab": ("CTRL SHIFT", "Tab"),
    "ctrl+1": ("CTRL", "1"),
    "ctrl+2": ("CTRL", "2"),
    "ctrl+3": ("CTRL", "3"),
    "ctrl+4": ("CTRL", "4"),
    "ctrl+5": ("CTRL", "5"),
    "ctrl+6": ("CTRL", "6"),
    "ctrl+7": ("CTRL", "7"),
    "ctrl+8": ("CTRL", "8"),
    "ctrl+9": ("CTRL", "9"),
    "ctrl+plus": ("CTRL", "equal"),
    "ctrl+minus": ("CTRL", "minus"),
    "ctrl+0": ("CTRL", "0"),
    "ctrl+l": ("CTRL", "l"),
    "ctrl+n": ("CTRL", "n"),
    "ctrl+s": ("CTRL", "s"),
    "ctrl+w": ("CTRL", "w"),
    "alt+tab": ("ALT", "Tab"),
    "super+f": ("SUPER", "f"),
    "media_play_pause": ("", "XF86AudioPlay"),
}


def parse_hyprctl_clients(
    raw_json: str, active_address: str | None = None, *, exclude_pid: int | None = None
) -> list[WindowInfo]:
    """Parse `hyprctl clients -j` JSON into normalized WindowInfo records."""
    clients = json.loads(raw_json)
    windows: list[WindowInfo] = []
    for item in clients:
        if not item.get("mapped", True):
            continue
        if exclude_pid is not None and item.get("pid") == exclude_pid:
            continue
        address = str(item.get("address", ""))
        title = str(item.get("title", "")).strip()
        app_class = str(item.get("class") or item.get("initialClass") or "unknown")
        ws_obj = item.get("workspace") or {}
        ws_id = ws_obj.get("id")
        is_focused = (
            address == active_address
            if active_address is not None
            else item.get("focusHistoryID") == 0
        )
        windows.append(
            WindowInfo(
                id=address,
                app=app_class,
                title=title,
                workspace=ws_id,
                focused=is_focused,
                extra={
                    "monitor": item.get("monitor"),
                    "fullscreen": item.get("fullscreen", 0),
                    "pid": item.get("pid"),
                },
            )
        )
    # Put active window first, then sort by workspace
    windows.sort(key=lambda w: (not w.focused, str(w.workspace or 99), w.app.lower()))
    return windows


class HyprlandOSAdapter(OSAdapter):
    """Controls Hyprland windows, workspaces, Wayland keystrokes, and PipeWire audio."""

    @property
    def name(self) -> str:
        return "linux-hyprland"

    def _env(self) -> dict[str, str]:
        env = os.environ.copy()
        sig = discover_hyprland_signature()
        if sig:
            env["HYPRLAND_INSTANCE_SIGNATURE"] = sig
        return env

    def _run(self, cmd: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=check,
            timeout=5,
            env=self._env(),
        )

    def _active_address(self) -> str | None:
        try:
            proc = self._run(["hyprctl", "activewindow", "-j"], check=False)
            if proc.returncode == 0 and proc.stdout.strip():
                return json.loads(proc.stdout).get("address")
        except (subprocess.SubprocessError, json.JSONDecodeError, OSError):
            return None
        return None

    def list_windows(self) -> list[WindowInfo]:
        proc = self._run(["hyprctl", "clients", "-j"])
        return parse_hyprctl_clients(
            proc.stdout, active_address=self._active_address(), exclude_pid=os.getpid()
        )

    def _dispatch_lua_or_legacy(self, lua_expr: str, legacy_cmd: list[str]) -> None:
        """Support Hyprland 0.57+ Lua dispatch (`hyprctl eval`) with legacy `dispatch` fallback."""
        proc = self._run(["hyprctl", "eval", lua_expr], check=False)
        if proc.returncode == 0:
            return
        self._run(legacy_cmd, check=True)

    def focus_window(self, window_id: str) -> None:
        target = window_id if window_id.startswith("address:") else f"address:{window_id}"
        safe = target.replace("\\", "\\\\").replace('"', '\\"')
        self._dispatch_lua_or_legacy(
            f'hl.dispatch(hl.dsp.focus({{ window = "{safe}" }}))',
            ["hyprctl", "dispatch", "focuswindow", target],
        )

    def switch_workspace(self, workspace: int) -> None:
        self._dispatch_lua_or_legacy(
            f'hl.dispatch(hl.dsp.focus({{ workspace = "{workspace}" }}))',
            ["hyprctl", "dispatch", "workspace", str(workspace)],
        )

    def send_key(
        self,
        key: str,
        target_window_id: str | None = None,
        repeat: int = 1,
    ) -> None:
        canonical = key.strip().lower()
        if canonical not in HYPR_KEY_MAP:
            raise ValueError(f"Unsupported key for Hyprland adapter: {key!r}")

        mods, keysym = HYPR_KEY_MAP[canonical]
        for i in range(max(1, repeat)):
            if target_window_id:
                addr = (
                    target_window_id
                    if target_window_id.startswith("address:")
                    else f"address:{target_window_id}"
                )
                safe_addr = addr.replace("\\", "\\\\").replace('"', '\\"')
                self._dispatch_lua_or_legacy(
                    f'hl.dispatch(hl.dsp.send_shortcut({{ mods = "{mods}", key = "{keysym}", window = "{safe_addr}" }}))',
                    ["hyprctl", "dispatch", "sendshortcut", f"{mods},{keysym},{addr}"],
                )
            elif shutil.which("wtype"):
                self._send_wtype(mods, keysym)
            else:
                self._dispatch_lua_or_legacy(
                    f'hl.dispatch(hl.dsp.send_shortcut({{ mods = "{mods}", key = "{keysym}", window = "activewindow" }}))',
                    ["hyprctl", "dispatch", "sendshortcut", f"{mods},{keysym},activewindow"],
                )
            if i + 1 < repeat:
                time.sleep(0.06)

    def _send_wtype(self, mods: str, keysym: str) -> None:
        mod_map = {"CTRL": "ctrl", "SHIFT": "shift", "ALT": "alt", "SUPER": "logo"}
        active_mods = [mod_map[m] for m in mods.split() if m in mod_map]
        cmd = ["wtype"]
        for m in active_mods:
            cmd.extend(["-M", m])
        cmd.extend(["-k", keysym])
        for m in reversed(active_mods):
            cmd.extend(["-m", m])
        self._run(cmd)

    def type_text(self, text: str) -> None:
        if not text:
            return
        if shutil.which("wtype"):
            self._run(["wtype", "--", text])
        elif shutil.which("wl-copy"):
            subprocess.run(["wl-copy"], input=text, text=True, check=True, timeout=5)
        else:
            raise RuntimeError("Neither `wtype` nor `wl-copy` is installed for text input.")

    def set_audio(self, action: AudioAction) -> None:
        sink = "@DEFAULT_AUDIO_SINK@"
        if action == "mute":
            self._run(["wpctl", "set-mute", sink, "1"])
        elif action == "unmute":
            self._run(["wpctl", "set-mute", sink, "0"])
        elif action == "toggle_mute":
            self._run(["wpctl", "set-mute", sink, "toggle"])
        elif action == "volume_up":
            self._run(["wpctl", "set-volume", "-l", "1.0", sink, "5%+"])
        elif action == "volume_down":
            self._run(["wpctl", "set-volume", sink, "5%-"])

    def notify(self, title: str, message: str) -> None:
        if shutil.which("notify-send"):
            self._run(
                ["notify-send", "-a", "Voice Presenter", "-t", "2000", title, message],
                check=False,
            )

    def health_check(self) -> dict[str, str]:
        return {
            "adapter": self.name,
            "hyprctl": shutil.which("hyprctl") or "MISSING",
            "wtype": shutil.which("wtype") or "missing (will use hyprctl sendshortcut)",
            "wpctl": shutil.which("wpctl") or "missing",
            "notify-send": shutil.which("notify-send") or "optional",
        }
