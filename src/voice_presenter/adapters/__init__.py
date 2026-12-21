"""OS adapter factory."""

from __future__ import annotations

import os
import sys

from voice_presenter.adapters.base import MockOSAdapter, OSAdapter


def get_os_adapter(force_mock: bool = False) -> OSAdapter:
    """Return the appropriate OS adapter for the current platform."""
    if force_mock:
        return MockOSAdapter()

    if sys.platform == "win32":
        from voice_presenter.adapters.windows import WindowsOSAdapter

        return WindowsOSAdapter()

    if sys.platform.startswith("linux") and (
        os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or _command_exists("hyprctl")
    ):
        from voice_presenter.adapters.linux_hyprland import HyprlandOSAdapter

        return HyprlandOSAdapter()

    raise RuntimeError(
        f"Unsupported desktop environment (platform={sys.platform}). "
        "Supported: Windows (Win32) and Linux (Hyprland)."
    )


def _command_exists(cmd: str) -> bool:
    import shutil

    return shutil.which(cmd) is not None


__all__ = ["MockOSAdapter", "OSAdapter", "get_os_adapter"]
