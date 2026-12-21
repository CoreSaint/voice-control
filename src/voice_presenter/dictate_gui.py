"""Dedicated Voxtype-style Polish/English Voice Dictation GUI (clipboard, direct typing, or preview).

Designed for non-technical users: one big Start/Stop button (plus global F9 hotkey on Windows),
selectable output mode (type into active window, copy to clipboard, both, or preview box only),
live mic level bar, mic selector, STT engine selector, and an editable transcript box.
"""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Literal

from voice_presenter.adapters import get_os_adapter
from voice_presenter.audio import (
    AudioFeedback,
    UtteranceCapture,
    build_stt_backend,
    list_input_devices,
)
from voice_presenter.audio.capture import TARGET_SAMPLE_RATE
from voice_presenter.config import AppConfig, FeedbackConfig, load_config
from voice_presenter.gui import _ensure_linux_display, _setup_gui_logging

logger = logging.getLogger(__name__)

OUTPUT_MODES: dict[str, Literal["type", "clipboard", "both", "preview"]] = {
    "Wpisuj bezpośrednio w aktywne okno (Word, przeglądarka…)": "type",
    "Kopiuj do schowka (wklej przez Ctrl+V)": "clipboard",
    "Wpisuj w okno + kopiuj do schowka": "both",
    "Tylko okno podglądu poniżej (bez wpisywania)": "preview",
}

ENGINE_OPTIONS: dict[str, tuple[Literal["parakeet", "faster_whisper"], str]] = {
    "Parakeet v3 (szybki ~0,4 s, 25 języków)": ("parakeet", "auto"),
    "Whisper small (tylko polski, wolniejszy)": ("faster_whisper", "small"),
    "Whisper base (tylko polski, średni)": ("faster_whisper", "base"),
}

VK_F9 = 0x78


def copy_to_clipboard(root: tk.Tk, text: str) -> bool:
    """Copy Unicode text cleanly to the OS clipboard via tkinter (retries on Windows lock)."""
    for _ in range(3):
        try:
            root.clipboard_clear()
            root.clipboard_append(text)
            root.update_idletasks()
            return True
        except tk.TclError:
            time.sleep(0.05)
    logger.warning("Clipboard busy; could not copy dictated text")
    return False


class DictationGUI:
    """Compact Voxtype-style dictation tool sharing Voice Control's local STT & typing stack."""

    def __init__(self, config_path: Path | None = None) -> None:
        _ensure_linux_display()
        self.cfg: AppConfig = load_config(config_path)
        # Dictation is explicitly toggled ON/OFF with Start or F9, so keep threshold sensitive
        self.cfg.audio.vad_rms_threshold = min(self.cfg.audio.vad_rms_threshold, 0.020)
        self.cfg.audio.adaptive_vad = False
        self.cfg.audio.max_speech_s = max(self.cfg.audio.max_speech_s, 12.0)

        self._stop_event = threading.Event()
        self._listening_event = threading.Event()  # Starts paused; click button or press F9 to dictate
        self._restart_capture_event = threading.Event()
        self._reload_stt_event = threading.Event()
        self._ready = False
        self._worker: threading.Thread | None = None
        self._active_engine_label: str = next(iter(ENGINE_OPTIONS))
        self._ui_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self._latest_level: tuple[float, float] = (0.0, self.cfg.audio.vad_rms_threshold)
        self._feedback = AudioFeedback(FeedbackConfig(mode="chime", volume=0.45))
        self._lock = threading.Lock()
        self._output_mode: Literal["type", "clipboard", "both", "preview"] = "type"
        self._device_label_to_spec: dict[str, str] = {}
        self._f9_was_down = False

        self.root = tk.Tk()
        self.root.title("Voice Dictation — Dyktowanie Głosowe")
        self.root.geometry("540x640")
        self.root.minsize(480, 560)
        self.root.configure(bg="#111827")

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(70, self._drain_ui_queue)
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
        font_family = "Segoe UI" if sys.platform == "win32" else "Sans"

        main = tk.Frame(self.root, bg=bg, padx=16, pady=14)
        main.pack(fill="both", expand=True)

        # Header
        header = tk.Frame(main, bg=bg)
        header.pack(fill="x", pady=(0, 10))
        tk.Label(
            header, text="Voice Dictation", font=(font_family, 15, "bold"), fg=fg, bg=bg
        ).pack(side="left")
        self.status_lbl = tk.Label(
            header,
            text="● Ładowanie modelu…",
            font=(font_family, 10, "bold"),
            fg="#fbbf24",
            bg="#374151",
            padx=10,
            pady=4,
        )
        self.status_lbl.pack(side="right")

        # Main Record / Stop button
        hotkey_hint = " (lub klawisz F9)" if sys.platform == "win32" else ""
        self.rec_btn = tk.Button(
            main,
            text=f"🎙  Zacznij dyktowanie{hotkey_hint}",
            font=(font_family, 12, "bold"),
            bg="#16a34a",
            fg="#ffffff",
            activebackground="#15803d",
            activeforeground="#ffffff",
            relief="flat",
            cursor="hand2",
            takefocus=0,
            pady=11,
            command=self._toggle_listening,
        )
        self.rec_btn.pack(fill="x", pady=(0, 10))

        # Mic meter + device picker
        mic_card = tk.Frame(main, bg=card, padx=12, pady=10)
        mic_card.pack(fill="x", pady=(0, 10))

        meter_top = tk.Frame(mic_card, bg=card)
        meter_top.pack(fill="x")
        tk.Label(
            meter_top, text="Poziom mikrofonu", font=(font_family, 9, "bold"), fg=fg, bg=card
        ).pack(side="left")
        self.thresh_lbl = tk.Label(
            meter_top,
            text=f"Próg: {self.cfg.audio.vad_rms_threshold:.3f}",
            font=(font_family, 8),
            fg=muted,
            bg=card,
        )
        self.thresh_lbl.pack(side="right")

        self.meter_canvas = tk.Canvas(
            mic_card, height=12, bg="#374151", highlightthickness=0, bd=0
        )
        self.meter_canvas.pack(fill="x", pady=(6, 4))
        self.meter_bar = self.meter_canvas.create_rectangle(0, 0, 0, 12, fill="#22c55e", width=0)
        self.meter_thresh_line = self.meter_canvas.create_line(
            0, 0, 0, 12, fill="#fbbf24", width=2
        )

        self.thresh_scale = tk.Scale(
            mic_card,
            from_=0.005,
            to=0.250,
            resolution=0.005,
            orient="horizontal",
            showvalue=False,
            takefocus=0,
            bg=card,
            fg=fg,
            troughcolor="#374151",
            highlightthickness=0,
            bd=0,
            command=self._on_thresh_change,
        )
        self.thresh_scale.set(self.cfg.audio.vad_rms_threshold)
        self.thresh_scale.pack(fill="x")

        mic_row = tk.Frame(mic_card, bg=card)
        mic_row.pack(fill="x", pady=(6, 0))
        tk.Label(mic_row, text="Mikrofon:", font=(font_family, 8), fg=muted, bg=card).pack(
            side="left", padx=(0, 8)
        )
        self._device_label_to_spec = {"Domyślny mikrofon systemowy": ""}
        try:
            for d in list_input_devices():
                self._device_label_to_spec[f"[{d['index']}] {d['name']}"] = str(d["index"])
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not list input devices: %s", exc)

        self.mic_var = tk.StringVar(value="Domyślny mikrofon systemowy")
        mic_combo = ttk.Combobox(
            mic_row,
            textvariable=self.mic_var,
            values=list(self._device_label_to_spec.keys()),
            state="readonly",
            takefocus=0,
        )
        mic_combo.pack(side="left", fill="x", expand=True)
        mic_combo.bind("<<ComboboxSelected>>", self._on_mic_change)

        # Output mode & Engine card
        opts_card = tk.Frame(main, bg=card, padx=12, pady=10)
        opts_card.pack(fill="x", pady=(0, 10))

        tk.Label(
            opts_card, text="Gdzie wstawiać tekst:", font=(font_family, 9, "bold"), fg=fg, bg=card
        ).pack(anchor="w")
        self.out_var = tk.StringVar(value=next(iter(OUTPUT_MODES)))
        out_combo = ttk.Combobox(
            opts_card,
            textvariable=self.out_var,
            values=list(OUTPUT_MODES.keys()),
            state="readonly",
            takefocus=0,
        )
        out_combo.pack(fill="x", pady=(4, 8))
        out_combo.bind("<<ComboboxSelected>>", self._on_output_mode_change)

        tk.Label(
            opts_card, text="Model rozpoznawania mowy:", font=(font_family, 9, "bold"), fg=fg, bg=card
        ).pack(anchor="w")
        default_eng = next(iter(ENGINE_OPTIONS))
        for lbl, (bk, mdl) in ENGINE_OPTIONS.items():
            if bk == self.cfg.stt.backend and (bk == "parakeet" or mdl == self.cfg.stt.model):
                default_eng = lbl
                break
        self.engine_var = tk.StringVar(value=default_eng)
        self._active_engine_label = default_eng
        eng_combo = ttk.Combobox(
            opts_card,
            textvariable=self.engine_var,
            values=list(ENGINE_OPTIONS.keys()),
            state="readonly",
            takefocus=0,
        )
        eng_combo.pack(fill="x", pady=(4, 6))
        eng_combo.bind("<<ComboboxSelected>>", self._on_engine_change)

        self.topmost_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            opts_card,
            text="Zawsze na wierzchu (łatwe przełączanie obok Worda)",
            variable=self.topmost_var,
            command=lambda: self.root.attributes("-topmost", bool(self.topmost_var.get())),
            takefocus=0,
            bg=card,
            fg=fg,
            selectcolor="#111827",
            activebackground=card,
            activeforeground=fg,
            font=(font_family, 9),
        ).pack(anchor="w")

        # Editable transcript area + Copy / Clear buttons
        text_card = tk.Frame(main, bg=card, padx=12, pady=10)
        text_card.pack(fill="both", expand=True)

        text_top = tk.Frame(text_card, bg=card)
        text_top.pack(fill="x", pady=(0, 6))
        tk.Label(
            text_top, text="Podyktowany tekst", font=(font_family, 9, "bold"), fg=fg, bg=card
        ).pack(side="left")

        btn_row = tk.Frame(text_top, bg=card)
        btn_row.pack(side="right")
        tk.Button(
            btn_row,
            text="📋 Kopiuj wszystko",
            font=(font_family, 8, "bold"),
            bg="#2563eb",
            fg="#ffffff",
            relief="flat",
            cursor="hand2",
            takefocus=0,
            padx=8,
            pady=2,
            command=self._copy_all,
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            btn_row,
            text="🗑 Wyczyść",
            font=(font_family, 8),
            bg="#374151",
            fg=fg,
            relief="flat",
            cursor="hand2",
            takefocus=0,
            padx=8,
            pady=2,
            command=lambda: self.transcript_box.delete("1.0", "end"),
        ).pack(side="left")

        self.transcript_box = tk.Text(
            text_card,
            height=8,
            wrap="word",
            font=(font_family, 10),
            bg="#111827",
            fg=fg,
            insertbackground=fg,
            relief="flat",
            padx=8,
            pady=6,
        )
        self.transcript_box.pack(fill="both", expand=True)

        self.info_lbl = tk.Label(
            main,
            text="Gotowy — kliknij 'Zacznij dyktowanie' lub naciśnij F9.",
            font=(font_family, 8),
            fg=muted,
            bg=bg,
            anchor="w",
        )
        self.info_lbl.pack(fill="x", pady=(6, 0))

    def _toggle_listening(self) -> None:
        if not self._ready:
            return
        hotkey_hint = " (F9)" if sys.platform == "win32" else ""
        if self._listening_event.is_set():
            self._listening_event.clear()
            self.rec_btn.configure(
                text=f"🎙  Zacznij dyktowanie{hotkey_hint}",
                bg="#16a34a",
                activebackground="#15803d",
            )
            self.status_lbl.configure(text="⏸ Gotowy (wyłączony)", fg="#9ca3af")
            logger.info("DICTATE_STOP")
            self._feedback.play_skip()
        else:
            self._listening_event.set()
            self.rec_btn.configure(
                text=f"⏹  Zatrzymaj dyktowanie{hotkey_hint}",
                bg="#dc2626",
                activebackground="#b91c1c",
            )
            self.status_lbl.configure(text="● Dyktowanie…", fg="#ef4444")
            logger.info("DICTATE_START | mode=%s | thresh=%.3f", self._output_mode, self.cfg.audio.vad_rms_threshold)
            self._feedback.play_phrase("")

    def _on_thresh_change(self, val: str) -> None:
        v = float(val)
        with self._lock:
            self.cfg.audio.vad_rms_threshold = v
            self.cfg.audio.adaptive_vad = False

    def _on_mic_change(self, _event: object = None) -> None:
        spec = self._device_label_to_spec.get(self.mic_var.get(), "")
        with self._lock:
            self.cfg.audio.device = spec
        self._restart_capture_event.set()

    def _on_output_mode_change(self, _event: object = None) -> None:
        with self._lock:
            self._output_mode = OUTPUT_MODES[self.out_var.get()]

    def _on_engine_change(self, _event: object = None) -> None:
        bk, mdl = ENGINE_OPTIONS[self.engine_var.get()]
        with self._lock:
            self.cfg.stt.backend = bk
            self.cfg.stt.model = mdl
            self.cfg.stt.vad_filter = bk == "faster_whisper"
        self._reload_stt_event.set()
        self._restart_capture_event.set()

    def _copy_all(self) -> None:
        content = self.transcript_box.get("1.0", "end").strip()
        if content:
            copy_to_clipboard(self.root, content)
            self.info_lbl.configure(text="✓ Skopiowano cały tekst do schowka (Ctrl+V aby wkleić).", fg="#22c55e")

    def _start_worker(self) -> None:
        # Clear any stale F9 latch bit on Windows before polling
        if sys.platform == "win32":
            try:
                import ctypes

                ctypes.windll.user32.GetAsyncKeyState(VK_F9)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Initial F9 state clear failed: %s", exc)
        self._worker = threading.Thread(target=self._worker_loop, name="vd-worker", daemon=True)
        self._worker.start()

    def _worker_loop(self) -> None:
        adapter = get_os_adapter()
        stt = None
        try:
            while not self._stop_event.is_set():
                if stt is None or self._reload_stt_event.is_set():
                    self._reload_stt_event.clear()
                    with self._lock:
                        stt_cfg = self.cfg.stt.model_copy()
                        lang = self.cfg.general.language
                        requested_label = self.engine_var.get()
                    self._ready = False
                    self._ui_queue.put(("status", (f"● Ładowanie {stt_cfg.backend}…", "#fbbf24")))
                    try:
                        new_stt = build_stt_backend(stt_cfg, language=lang)
                    except Exception as exc:
                        logger.exception("Failed to load STT backend %s/%s", stt_cfg.backend, stt_cfg.model)
                        self._ui_queue.put(("revert_engine", self._active_engine_label))
                        self._ui_queue.put(("info", (f"Błąd ładowania modelu: {exc}", "#ef4444")))
                        if stt is None:
                            self._ui_queue.put(("status", ("✖ Błąd ładowania modelu", "#ef4444")))
                            time.sleep(2.0)
                            continue
                    else:
                        if stt is not None:
                            stt.close()
                        stt = new_stt
                        self._active_engine_label = requested_label
                        self._ui_queue.put(
                            ("info", (f"✓ Model gotowy: {requested_label}", "#22c55e"))
                        )
                    self._ready = True
                    if self._listening_event.is_set():
                        self._ui_queue.put(("status", ("● Dyktowanie…", "#ef4444")))
                    else:
                        self._ui_queue.put(("status", ("⏸ Gotowy (kliknij Start lub F9)", "#22c55e")))

                self._restart_capture_event.clear()
                capture = UtteranceCapture(self.cfg.audio)

                def _on_level(rms: float, eff: float) -> None:
                    self._latest_level = (rms, eff)

                try:
                    for audio in capture.iter_utterances(
                        stop_check=lambda: self._stop_event.is_set()
                        or self._restart_capture_event.is_set()
                        or self._reload_stt_event.is_set(),
                        is_paused=lambda: (not self._listening_event.is_set())
                        or self._feedback.is_mic_gated(),
                        on_level=_on_level,
                    ):
                        if self._stop_event.is_set() or not self._listening_event.is_set():
                            break
                        self._ui_queue.put(("status", ("● Rozpoznawanie…", "#38bdf8")))
                        t0 = time.perf_counter()
                        text = stt.transcribe(audio, sample_rate=TARGET_SAMPLE_RATE)
                        ms = (time.perf_counter() - t0) * 1000.0
                        if self._stop_event.is_set() or not self._listening_event.is_set():
                            break
                        if text:
                            with self._lock:
                                mode = self._output_mode
                            logger.info("DICTATE_TEXT | stt=%.0fms | mode=%s | text=%r", ms, mode, text)
                            self._ui_queue.put(("text", (text, mode, ms, adapter)))
                        else:
                            peak = float(audio.max()) if len(audio) else 0.0
                            logger.info(
                                "DICTATE_EMPTY | stt=%.0fms | clip=%.2fs | peak=%.3f",
                                ms,
                                len(audio) / float(TARGET_SAMPLE_RATE),
                                peak,
                            )
                        if self._listening_event.is_set():
                            self._ui_queue.put(("status", ("● Dyktowanie…", "#ef4444")))
                except Exception as exc:  # noqa: BLE001
                    if self._stop_event.is_set():
                        break
                    logger.warning("Dictation capture error (%s); retrying in 2s", exc)
                    self._ui_queue.put(("info", (f"Błąd mikrofonu: {exc}", "#ef4444")))
                    time.sleep(2.0)
        except Exception as exc:
            logger.exception("Dictation worker failed")
            self._ui_queue.put(("status", ("✖ Błąd uruchamiania", "#ef4444")))
            self._ui_queue.put(("info", (str(exc), "#ef4444")))
        finally:
            if stt is not None:
                stt.close()

    def _poll_global_hotkey(self) -> None:
        """Poll global F9 hotkey on Windows (checks both live-down and latched-press bits)."""
        if sys.platform != "win32":
            return
        try:
            import ctypes

            state = ctypes.windll.user32.GetAsyncKeyState(VK_F9)
            is_down = bool(state & 0x8000)
            was_pressed = bool(state & 0x0001)
            if (is_down and not self._f9_was_down) or (was_pressed and not self._f9_was_down):
                self._toggle_listening()
            self._f9_was_down = is_down
        except Exception as exc:  # noqa: BLE001
            logger.debug("F9 hotkey poll failed: %s", exc)

    def _drain_ui_queue(self) -> None:
        try:
            self._poll_global_hotkey()

            rms, eff = self._latest_level
            width = max(1, self.meter_canvas.winfo_width())
            scale_max = max(0.15, eff * 2.0)
            ratio = min(1.0, rms / scale_max)
            thresh_x = int(width * min(1.0, eff / scale_max))
            bar_color = "#22c55e" if rms >= eff else "#64748b"
            self.meter_canvas.coords(self.meter_bar, 0, 0, int(width * ratio), 12)
            self.meter_canvas.itemconfig(self.meter_bar, fill=bar_color)
            self.meter_canvas.coords(self.meter_thresh_line, thresh_x, 0, thresh_x, 12)
            self.thresh_lbl.configure(text=f"Próg: {eff:.3f}")

            while True:
                try:
                    kind, payload = self._ui_queue.get_nowait()
                except queue.Empty:
                    break
                if kind == "status":
                    txt, col = payload  # type: ignore[misc]
                    self.status_lbl.configure(text=txt, fg=col)
                elif kind == "info":
                    txt, col = payload  # type: ignore[misc]
                    self.info_lbl.configure(text=txt, fg=col)
                elif kind == "revert_engine":
                    self.engine_var.set(str(payload))
                elif kind == "text":
                    text, mode, ms, adapter = payload  # type: ignore[misc]
                    self.transcript_box.insert("end", text + " ")
                    self.transcript_box.see("end")
                    if mode in {"clipboard", "both"}:
                        copy_to_clipboard(self.root, text)
                    self_focused = self.root.focus_displayof() is not None
                    if mode in {"type", "both"} and not self_focused:
                        try:
                            adapter.type_text(text + " ")
                        except Exception as exc:  # noqa: BLE001
                            logger.warning("Direct typing failed: %s", exc)
                    if mode in {"type", "both"} and self_focused:
                        mode_note = "dodano tutaj (kliknij w Worda aby wpisywać bezpośrednio)"
                    else:
                        mode_note = {
                            "type": "wpisano w okno",
                            "clipboard": "skopiowano do schowka",
                            "both": "wpisano + schowek",
                            "preview": "dodano do podglądu",
                        }[mode]
                    self.info_lbl.configure(text=f"✓ {mode_note} ({ms:.0f} ms)", fg="#22c55e")
        except Exception:
            logger.exception("Error in DictationGUI UI loop")
        finally:
            if not self._stop_event.is_set():
                self.root.after(40, self._drain_ui_queue)

    def _on_close(self) -> None:
        self._stop_event.set()
        self._listening_event.clear()
        self._feedback.close()
        if self._worker is not None and self._worker.is_alive():
            self._worker.join(timeout=1.5)
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def launch_dictate_gui(config_path: Path | None = None) -> None:
    """Entry point for `voice-dictate-gui` and `voice-control dictate`."""
    _setup_gui_logging()
    DictationGUI(config_path=config_path).run()


if __name__ == "__main__":
    launch_dictate_gui()
