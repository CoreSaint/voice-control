"""Simple, presenter-friendly Polish desktop GUI (built-in tkinter, zero extra deps).

Designed for non-technical users on Windows and Linux: double-click to start,
one big Pause/Resume button, live microphone meter, and plain-Polish status feed.
"""

from __future__ import annotations

import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from collections import deque
from pathlib import Path
from tkinter import ttk
from typing import Literal

import httpx

from voice_presenter.adapters import get_os_adapter
from voice_presenter.audio import (
    SpokenTriggerGate,
    UtteranceCapture,
    WakeWordDetector,
    build_stt_backend,
)
from voice_presenter.config import AppConfig, load_config
from voice_presenter.executor import ActionExecutor
from voice_presenter.router import CommandRouter

MODE_LABELS: dict[str, Literal["presentation", "prefix"]] = {
    "Tryb prezentacji (slajdy bez hasła + 'Komputer, ...')": "presentation",
    "Tylko z hasłem 'Komputer, ...' (najbezpieczniejszy)": "prefix",
}


def _ensure_llm_running(
    base_url: str, model_name: str
) -> tuple[bool, str, subprocess.Popen[bytes] | None]:
    """Ensure the configured local LLM server (Ollama :11434 or llama-server :18766) is running."""
    models_url = f"{base_url.rstrip('/')}/models"
    try:
        r = httpx.get(models_url, timeout=1.5)
        if r.status_code == 200:
            return True, f"AI gotowe ({model_name})", None
    except httpx.HTTPError:
        pass

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    spawned: subprocess.Popen[bytes] | None = None

    # 1. Windows / standard Ollama (:11434)
    if "11434" in base_url and shutil.which("ollama"):
        try:
            spawned = subprocess.Popen(
                ["ollama", "serve"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except OSError:
            spawned = None

    # 2. Local llama-server helper script (:18766 on Linux dev laptop)
    elif "18766" in base_url and not sys.platform.startswith("win"):
        script = Path(__file__).resolve().parents[2] / "scripts" / "serve-local.sh"
        if script.is_file():
            arg = "gemma"
            if "ministral" in model_name.lower():
                arg = "ministral"
            elif "bielik" in model_name.lower():
                arg = "bielik"
            try:
                spawned = subprocess.Popen(
                    [str(script), arg],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except OSError:
                spawned = None

    if spawned is not None:
        for _ in range(30):
            if spawned.poll() is not None:
                break
            time.sleep(0.5)
            try:
                if httpx.get(models_url, timeout=1.0).status_code == 200:
                    return True, f"AI uruchomione ({model_name})", spawned
            except httpx.HTTPError:
                continue

    return False, "Brak połączenia z LLM — działają szybkie komendy slajdów", spawned


def _ensure_linux_display() -> None:
    """Auto-discover XWayland DISPLAY on Linux when unset in tmux/Herdr panes."""
    if not sys.platform.startswith("linux") or os.environ.get("DISPLAY"):
        return
    x11_dir = Path("/tmp/.X11-unix")
    if not x11_dir.is_dir():
        return
    sockets = sorted(
        (m.group(1) for p in x11_dir.iterdir() if (m := re.fullmatch(r"X(\d+)", p.name))),
        key=int,
    )
    if sockets:
        os.environ["DISPLAY"] = f":{sockets[0]}"


class PresenterGUI:
    """Minimal, self-explanatory Polish control window for Voice Presenter."""

    def __init__(self, config_path: Path | None = None) -> None:
        _ensure_linux_display()
        self.cfg: AppConfig = load_config(config_path)
        if self.cfg.trigger.mode not in {"presentation", "prefix"}:
            self.cfg.trigger.mode = "presentation"

        self._stop_event = threading.Event()
        self._paused_event = threading.Event()
        self._ui_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._managed_llm_proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()

        self.root = tk.Tk()
        self.root.title("Voice Presenter — Sterowanie Głosowe")
        self.root.geometry("540x520")
        self.root.minsize(480, 460)
        self.root.configure(bg="#111827")

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(80, self._drain_ui_queue)
        self._start_worker()

    def _build_ui(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        bg = "#111827"
        card = "#1f2937"
        fg = "#f9fafb"
        muted = "#9ca3af"

        main = tk.Frame(self.root, bg=bg, padx=18, pady=16)
        main.pack(fill="both", expand=True)

        # Header & status pill
        header = tk.Frame(main, bg=bg)
        header.pack(fill="x", pady=(0, 12))

        tk.Label(
            header,
            text="Voice Presenter",
            font=("Segoe UI" if sys.platform == "win32" else "Sans", 16, "bold"),
            fg=fg,
            bg=bg,
        ).pack(side="left")

        self.status_lbl = tk.Label(
            header,
            text="● Uruchamianie…",
            font=("Segoe UI" if sys.platform == "win32" else "Sans", 10, "bold"),
            fg="#fbbf24",
            bg="#374151",
            padx=10,
            pady=4,
        )
        self.status_lbl.pack(side="right")

        # Main Pause / Resume button
        self.toggle_btn = tk.Button(
            main,
            text="⏸  Wstrzymaj nasłuchiwanie",
            font=("Segoe UI" if sys.platform == "win32" else "Sans", 12, "bold"),
            bg="#2563eb",
            fg="#ffffff",
            activebackground="#1d4ed8",
            activeforeground="#ffffff",
            relief="flat",
            cursor="hand2",
            pady=10,
            command=self._toggle_pause,
        )
        self.toggle_btn.pack(fill="x", pady=(0, 12))

        # Live microphone level meter
        meter_card = tk.Frame(main, bg=card, padx=12, pady=10)
        meter_card.pack(fill="x", pady=(0, 12))

        meter_top = tk.Frame(meter_card, bg=card)
        meter_top.pack(fill="x")
        tk.Label(meter_top, text="Poziom mikrofonu", font=("Sans", 9, "bold"), fg=fg, bg=card).pack(
            side="left"
        )
        self.llm_status_lbl = tk.Label(
            meter_top, text="Sprawdzanie AI…", font=("Sans", 8), fg=muted, bg=card
        )
        self.llm_status_lbl.pack(side="right")

        self.meter_canvas = tk.Canvas(
            meter_card, height=14, bg="#374151", highlightthickness=0, bd=0
        )
        self.meter_canvas.pack(fill="x", pady=(6, 0))
        self.meter_bar = self.meter_canvas.create_rectangle(0, 0, 0, 14, fill="#22c55e", width=0)
        self.meter_thresh_line = self.meter_canvas.create_line(
            0, 0, 0, 14, fill="#fbbf24", width=2
        )

        # Sensitivity slider (lets user tune mic threshold live for any room)
        sens_row = tk.Frame(meter_card, bg=card)
        sens_row.pack(fill="x", pady=(6, 0))
        tk.Label(
            sens_row,
            text="Próg głosu (żółta kreska):",
            font=("Sans", 8),
            fg=muted,
            bg=card,
        ).pack(side="left")
        self.thresh_val_lbl = tk.Label(
            sens_row,
            text=f"{self.cfg.audio.vad_rms_threshold:.3f}",
            font=("Sans", 8),
            fg=muted,
            bg=card,
        )
        self.thresh_val_lbl.pack(side="right")
        self.thresh_scale = tk.Scale(
            meter_card,
            from_=0.005,
            to=0.120,
            resolution=0.005,
            orient="horizontal",
            showvalue=False,
            bg=card,
            fg=fg,
            troughcolor="#374151",
            highlightthickness=0,
            bd=0,
            command=self._on_thresh_change,
        )
        self.thresh_scale.set(self.cfg.audio.vad_rms_threshold)
        self.thresh_scale.pack(fill="x")

        # Settings card (Mode + Dry-run)
        opts_card = tk.Frame(main, bg=card, padx=12, pady=10)
        opts_card.pack(fill="x", pady=(0, 12))

        tk.Label(opts_card, text="Tryb wyzwalania:", font=("Sans", 9, "bold"), fg=fg, bg=card).pack(
            anchor="w"
        )
        self.mode_var = tk.StringVar()
        reverse_labels = {v: k for k, v in MODE_LABELS.items()}
        self.mode_var.set(reverse_labels.get(self.cfg.trigger.mode, next(iter(MODE_LABELS))))

        mode_combo = ttk.Combobox(
            opts_card,
            textvariable=self.mode_var,
            values=list(MODE_LABELS.keys()),
            state="readonly",
        )
        mode_combo.pack(fill="x", pady=(4, 8))
        mode_combo.bind("<<ComboboxSelected>>", self._on_mode_change)

        self.dry_run_var = tk.BooleanVar(value=self.cfg.general.dry_run)
        dry_cb = tk.Checkbutton(
            opts_card,
            text="Tryb testowy (pokaż co zrobi, ale nie klikaj)",
            variable=self.dry_run_var,
            command=self._on_dry_run_change,
            bg=card,
            fg=fg,
            selectcolor="#111827",
            activebackground=card,
            activeforeground=fg,
            font=("Sans", 9),
        )
        dry_cb.pack(anchor="w")

        # Live feed card
        feed_card = tk.Frame(main, bg=card, padx=12, pady=10)
        feed_card.pack(fill="both", expand=True, pady=(0, 10))

        tk.Label(feed_card, text="Ostatnia aktywność", font=("Sans", 9, "bold"), fg=fg, bg=card).pack(
            anchor="w", pady=(0, 6)
        )
        self.heard_lbl = tk.Label(
            feed_card,
            text="Usłyszano: —",
            font=("Sans", 9),
            fg=muted,
            bg=card,
            anchor="w",
            justify="left",
            wraplength=470,
        )
        self.heard_lbl.pack(fill="x", pady=(0, 4))

        self.action_lbl = tk.Label(
            feed_card,
            text="Akcja: Oczekiwanie na polecenie…",
            font=("Sans", 10, "bold"),
            fg="#38bdf8",
            bg=card,
            anchor="w",
            justify="left",
            wraplength=470,
        )
        self.action_lbl.pack(fill="x")

        # Polish quick cheat-sheet
        tips = (
            'Przykłady:  "następny slajd"  •  "poprzedni slajd"  •  "Komputer, slajd 5"\n'
            '"Komputer, przełącz na PowerPointa"  •  "Komputer, pokaż przeglądarkę"  •  "Komputer, wycisz"'
        )
        tk.Label(
            main,
            text=tips,
            font=("Sans", 9),
            fg=muted,
            bg=bg,
            justify="center",
        ).pack(fill="x")

    def _toggle_pause(self) -> None:
        if self._paused_event.is_set():
            self._paused_event.clear()
            self.toggle_btn.configure(text="⏸  Wstrzymaj nasłuchiwanie", bg="#2563eb")
            self.status_lbl.configure(text="● Słucham…", fg="#22c55e")
        else:
            self._paused_event.set()
            self.toggle_btn.configure(text="▶  Wznów nasłuchiwanie", bg="#16a34a")
            self.status_lbl.configure(text="⏸ Wstrzymany", fg="#f59e0b")

    def _on_mode_change(self, _event: object = None) -> None:
        new_mode = MODE_LABELS[self.mode_var.get()]
        with self._lock:
            self.cfg.trigger.mode = new_mode

    def _on_dry_run_change(self) -> None:
        with self._lock:
            self.cfg.general.dry_run = bool(self.dry_run_var.get())

    def _on_thresh_change(self, val: str) -> None:
        new_val = float(val)
        self.thresh_val_lbl.configure(text=f"{new_val:.3f}")
        with self._lock:
            self.cfg.audio.vad_rms_threshold = new_val

    def _start_worker(self) -> None:
        self._worker = threading.Thread(target=self._worker_loop, daemon=True)
        self._worker.start()

    def _worker_loop(self) -> None:
        try:
            self._ui_queue.put(("status", ("● Uruchamianie AI…", "#fbbf24")))
            ok_llm, llm_msg, spawned = _ensure_llm_running(
                self.cfg.router.llm_base_url, self.cfg.router.llm_model
            )
            # Only stop a llama-server we spawned ourselves (leave Ollama resident for reuse)
            if spawned is not None and "18766" in self.cfg.router.llm_base_url:
                self._managed_llm_proc = spawned
            self._ui_queue.put(("llm_status", (llm_msg, "#22c55e" if ok_llm else "#f59e0b")))

            adapter = get_os_adapter()
            router = CommandRouter(self.cfg.router)
            executor = ActionExecutor(
                adapter,
                dry_run=self.cfg.general.dry_run,
                cooldown_seconds=self.cfg.general.cooldown_seconds,
                notifications=False,
            )

            self._ui_queue.put(("status", ("● Ładowanie Whisper…", "#fbbf24")))
            stt = build_stt_backend(self.cfg.stt, language=self.cfg.general.language)
            capture = UtteranceCapture(self.cfg.audio)

            wake_detector = None
            if self.cfg.trigger.mode == "wakeword":
                wake_detector = WakeWordDetector(
                    model_name=self.cfg.trigger.wakeword_model,
                    threshold=self.cfg.trigger.wakeword_threshold,
                )

            history: deque[str] = deque(maxlen=max(1, self.cfg.router.context_window_size))
            self._ui_queue.put(("status", ("● Słucham…", "#22c55e")))

            def _on_level(rms: float, eff_thresh: float) -> None:
                self._ui_queue.put(("level", (rms, eff_thresh)))

            try:
                for audio in capture.iter_utterances(
                    stop_check=self._stop_event.is_set,
                    is_paused=self._paused_event.is_set,
                    wake_detector=wake_detector,
                    on_level=_on_level,
                ):
                    if self._stop_event.is_set():
                        break
                    self._ui_queue.put(("status", ("● Rozpoznawanie…", "#38bdf8")))
                    transcript = stt.transcribe(audio, sample_rate=self.cfg.audio.sample_rate)
                    if not transcript:
                        if not self._paused_event.is_set():
                            self._ui_queue.put(("status", ("● Słucham…", "#22c55e")))
                        continue

                    self._ui_queue.put(("heard", transcript))

                    with self._lock:
                        trigger_cfg = self.cfg.trigger.model_copy()
                        executor.dry_run = self.cfg.general.dry_run

                    gate = SpokenTriggerGate(trigger_cfg)
                    trig = gate.check(transcript)
                    if not trig.triggered:
                        history.append(transcript)
                        self._ui_queue.put(("action", ("(zwykła mowa — pominięto)", "#9ca3af")))
                        if not self._paused_event.is_set():
                            self._ui_queue.put(("status", ("● Słucham…", "#22c55e")))
                        continue

                    try:
                        windows = adapter.list_windows()
                        decision = router.route(
                            trig.command, windows=windows, recent_history=list(history)
                        )
                        history.append(transcript)
                        result = executor.execute(decision)
                        if result.executed:
                            prefix = "[TEST] " if result.dry_run else "✓ "
                            msg = f"{prefix}{', '.join(result.summary)} ({decision.latency_ms:.0f} ms)"
                            self._ui_queue.put(("action", (msg, "#22c55e")))
                        else:
                            self._ui_queue.put(
                                ("action", (f"Pominięto: {result.skipped_reason}", "#f59e0b"))
                            )
                    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
                        self._ui_queue.put(("action", (f"Błąd akcji: {exc}", "#ef4444")))

                    if not self._paused_event.is_set():
                        self._ui_queue.put(("status", ("● Słucham…", "#22c55e")))
            finally:
                router.close()
        except Exception as exc:  # noqa: BLE001 — top-level GUI worker thread boundary
            self._ui_queue.put(("status", ("✖ Błąd uruchamiania", "#ef4444")))
            self._ui_queue.put(("action", (str(exc), "#ef4444")))

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                kind, payload = self._ui_queue.get_nowait()
            except queue.Empty:
                break

            if kind == "status":
                text, color = payload  # type: ignore[misc]
                self.status_lbl.configure(text=text, fg=color)
            elif kind == "llm_status":
                text, color = payload  # type: ignore[misc]
                self.llm_status_lbl.configure(text=text, fg=color)
            elif kind == "level":
                rms, eff_thresh = payload  # type: ignore[misc]
                width = max(1, self.meter_canvas.winfo_width())
                scale_max = max(0.12, eff_thresh * 2.5)
                ratio = min(1.0, float(rms) / scale_max)
                thresh_x = int(width * min(1.0, float(eff_thresh) / scale_max))
                bar_color = "#22c55e" if float(rms) >= float(eff_thresh) else "#64748b"
                self.meter_canvas.coords(self.meter_bar, 0, 0, int(width * ratio), 14)
                self.meter_canvas.itemconfig(self.meter_bar, fill=bar_color)
                self.meter_canvas.coords(self.meter_thresh_line, thresh_x, 0, thresh_x, 14)
            elif kind == "heard":
                self.heard_lbl.configure(text=f'Usłyszano: "{payload}"')
            elif kind == "action":
                text, color = payload  # type: ignore[misc]
                self.action_lbl.configure(text=f"Akcja: {text}", fg=color)

        if not self._stop_event.is_set():
            self.root.after(60, self._drain_ui_queue)

    def _on_close(self) -> None:
        self._stop_event.set()
        proc = self._managed_llm_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def launch_gui(config_path: Path | None = None) -> None:
    """Entry point for `voice-presenter-gui` and `voice-presenter gui`."""
    PresenterGUI(config_path=config_path).run()


if __name__ == "__main__":
    launch_gui()
