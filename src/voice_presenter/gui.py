"""Simple, presenter-friendly Polish desktop GUI (built-in tkinter, zero extra deps).

Designed for non-technical users on Windows and Linux: double-click to start,
one big Pause/Resume button, microphone picker, live mic meter with threshold line,
auto-started local AI server, crash logging, and plain-Polish status feed.
"""

from __future__ import annotations

import logging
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
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Literal

import httpx

from voice_presenter.adapters import get_os_adapter
from voice_presenter.audio import (
    AudioFeedback,
    SpeakerVerifier,
    SpokenTriggerGate,
    UtteranceCapture,
    build_stt_backend,
    list_input_devices,
)
from voice_presenter.audio.capture import TARGET_SAMPLE_RATE, resample_to_16k, resolve_device
from voice_presenter.config import AppConfig, load_config
from voice_presenter.executor import ActionExecutor
from voice_presenter.router import CommandRouter
from voice_presenter.router.dictation import match_dictation_start, match_dictation_stop

logger = logging.getLogger(__name__)

MODE_LABELS: dict[str, Literal["presentation", "prefix"]] = {
    "Tryb prezentacji (slajdy bez hasła + 'Dell, ...')": "presentation",
    "Tylko z hasłem 'Dell, ...' (najbezpieczniejszy)": "prefix",
}

FEEDBACK_LABELS: dict[str, Literal["off", "chime", "voice"]] = {
    "Wyłączone (cisza — na prezentację)": "off",
    "Sygnał dźwiękowy (krótki ton)": "chime",
    "Głos PL — Piper (mówi co wykonał)": "voice",
}


def _setup_gui_logging() -> Path:
    """Guard pythonw.exe null stdout/stderr and enable rotating crash/activity logs."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115

    if sys.platform == "win32":
        log_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "VoicePresenter"
    else:
        log_dir = Path.home() / ".local" / "state" / "voice-presenter"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "app.log"

    root_logger = logging.getLogger("voice_presenter")
    if not root_logger.handlers:
        handler = RotatingFileHandler(log_path, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root_logger.addHandler(handler)
        root_logger.setLevel(logging.INFO)
    return log_path


def _find_ollama_executable() -> str | None:
    if found := shutil.which("ollama"):
        return found
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            candidate = Path(local_app) / "Programs" / "Ollama" / "ollama.exe"
            if candidate.is_file():
                return str(candidate)
    return None


def _check_model_available(models_url: str, model_name: str) -> tuple[bool, bool]:
    """Return (server_reachable, model_present) for an OpenAI-compatible /v1/models endpoint."""
    try:
        r = httpx.get(models_url, timeout=1.5)
        if r.status_code != 200:
            return False, False
        data = r.json().get("data", [])
        ids = [str(m.get("id", "")).lower() for m in data]
        if not ids:
            return True, True
        target = model_name.lower()
        target_base = target.split(":", 1)[0]
        present = any(m == target or m.startswith(target) or m.split(":", 1)[0] == target_base for m in ids)
        return True, present
    except (httpx.HTTPError, ValueError):
        return False, False


def _ensure_llm_running(
    base_url: str,
    model_name: str,
    stop_event: threading.Event | None = None,
) -> tuple[bool, str, subprocess.Popen[bytes] | None]:
    """Ensure the configured local LLM server (Ollama :11434 or llama-server :18766) is running."""
    models_url = f"{base_url.rstrip('/')}/models"
    reachable, has_model = _check_model_available(models_url, model_name)
    if reachable:
        if has_model:
            return True, f"AI gotowe ({model_name})", None
        return False, f"Brak modelu {model_name} — uruchom instalator", None

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    spawned: subprocess.Popen[bytes] | None = None

    # 1. Windows / standard Ollama (:11434) with 60m keep-alive so model isn't evicted mid-talk
    if "11434" in base_url and (ollama_bin := _find_ollama_executable()):
        env = os.environ.copy()
        env.setdefault("OLLAMA_KEEP_ALIVE", "60m")
        try:
            spawned = subprocess.Popen(
                [ollama_bin, "serve"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
                env=env,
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
            if stop_event is not None and stop_event.is_set():
                return False, "Zatrzymano", spawned
            if spawned.poll() is not None:
                break
            time.sleep(0.5)
            reachable, has_model = _check_model_available(models_url, model_name)
            if reachable:
                if has_model:
                    return True, f"AI uruchomione ({model_name})", spawned
                return False, f"Brak modelu {model_name} w Ollama", spawned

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
            self.cfg.trigger.mode = "prefix"

        self._stop_event = threading.Event()
        self._paused_event = threading.Event()
        self._dictation_event = threading.Event()
        self._restart_capture_event = threading.Event()
        self._ready = False
        self._ui_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self._latest_level: tuple[float, float] = (0.0, self.cfg.audio.vad_rms_threshold)
        self._worker: threading.Thread | None = None
        self._managed_llm_proc: subprocess.Popen[bytes] | None = None
        self._feedback = AudioFeedback(self.cfg.feedback)
        self._speaker = SpeakerVerifier(
            profile_path=self.cfg.speaker.profile_path or None,
            threshold=self.cfg.speaker.threshold,
        )
        # Auto-enable speaker lock if a voiceprint was already enrolled
        if self._speaker.is_enrolled:
            self.cfg.speaker.enabled = True
        self._enrolling = False
        self._lock = threading.Lock()
        self._device_label_to_spec: dict[str, str] = {}

        self.root = tk.Tk()
        self.root.title("Voice Control — Sterowanie Głosowe")
        self.root.geometry("560x770")
        self.root.minsize(500, 690)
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
        font_family = "Segoe UI" if sys.platform == "win32" else "Sans"

        main = tk.Frame(self.root, bg=bg, padx=18, pady=16)
        main.pack(fill="both", expand=True)

        # Header & status pill
        header = tk.Frame(main, bg=bg)
        header.pack(fill="x", pady=(0, 12))

        tk.Label(
            header,
            text="Voice Control",
            font=(font_family, 16, "bold"),
            fg=fg,
            bg=bg,
        ).pack(side="left")

        self.status_lbl = tk.Label(
            header,
            text="● Uruchamianie…",
            font=(font_family, 10, "bold"),
            fg="#fbbf24",
            bg="#374151",
            padx=10,
            pady=4,
        )
        self.status_lbl.pack(side="right")

        # Main Pause / Resume button (takefocus=0 prevents accidental Space/Enter activation)
        self.toggle_btn = tk.Button(
            main,
            text="⏸  Wstrzymaj nasłuchiwanie",
            font=(font_family, 12, "bold"),
            bg="#2563eb",
            fg="#ffffff",
            activebackground="#1d4ed8",
            activeforeground="#ffffff",
            relief="flat",
            cursor="hand2",
            takefocus=0,
            pady=10,
            command=self._toggle_pause,
        )
        self.toggle_btn.pack(fill="x", pady=(0, 12))

        # Live microphone level meter + device picker + sensitivity slider
        meter_card = tk.Frame(main, bg=card, padx=12, pady=10)
        meter_card.pack(fill="x", pady=(0, 12))

        meter_top = tk.Frame(meter_card, bg=card)
        meter_top.pack(fill="x")
        tk.Label(
            meter_top, text="Poziom mikrofonu", font=(font_family, 9, "bold"), fg=fg, bg=card
        ).pack(side="left")
        self.llm_status_lbl = tk.Label(
            meter_top, text="Sprawdzanie AI…", font=(font_family, 8), fg=muted, bg=card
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

        # Sensitivity slider
        sens_row = tk.Frame(meter_card, bg=card)
        sens_row.pack(fill="x", pady=(8, 0))
        tk.Label(
            sens_row,
            text="Próg głosu (żółta kreska):",
            font=(font_family, 8),
            fg=muted,
            bg=card,
        ).pack(side="left")
        self.thresh_val_lbl = tk.Label(
            sens_row,
            text=f"{self.cfg.audio.vad_rms_threshold:.3f}",
            font=(font_family, 8),
            fg=muted,
            bg=card,
        )
        self.thresh_val_lbl.pack(side="right")
        self.thresh_scale = tk.Scale(
            meter_card,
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

        # Microphone device selector
        mic_row = tk.Frame(meter_card, bg=card)
        mic_row.pack(fill="x", pady=(6, 0))
        tk.Label(mic_row, text="Mikrofon:", font=(font_family, 8), fg=muted, bg=card).pack(
            side="left", padx=(0, 8)
        )
        self._device_label_to_spec = {"Domyślny mikrofon systemowy": ""}
        try:
            for d in list_input_devices():
                label = f"[{d['index']}] {d['name']}"
                self._device_label_to_spec[label] = str(d["index"])
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not enumerate input devices for GUI: %s", exc)

        self.mic_var = tk.StringVar(value="Domyślny mikrofon systemowy")
        if self.cfg.audio.device:
            for lbl, spec in self._device_label_to_spec.items():
                if spec == self.cfg.audio.device or self.cfg.audio.device.lower() in lbl.lower():
                    self.mic_var.set(lbl)
                    break

        mic_combo = ttk.Combobox(
            mic_row,
            textvariable=self.mic_var,
            values=list(self._device_label_to_spec.keys()),
            state="readonly",
            takefocus=0,
        )
        mic_combo.pack(side="left", fill="x", expand=True)
        mic_combo.bind("<<ComboboxSelected>>", self._on_mic_change)

        # Settings card (Mode + Dry-run)
        opts_card = tk.Frame(main, bg=card, padx=12, pady=10)
        opts_card.pack(fill="x", pady=(0, 12))

        tk.Label(
            opts_card, text="Tryb wyzwalania:", font=(font_family, 9, "bold"), fg=fg, bg=card
        ).pack(anchor="w")
        self.mode_var = tk.StringVar()
        reverse_labels = {v: k for k, v in MODE_LABELS.items()}
        self.mode_var.set(reverse_labels.get(self.cfg.trigger.mode, next(iter(MODE_LABELS))))

        mode_combo = ttk.Combobox(
            opts_card,
            textvariable=self.mode_var,
            values=list(MODE_LABELS.keys()),
            state="readonly",
            takefocus=0,
        )
        mode_combo.pack(fill="x", pady=(4, 8))
        mode_combo.bind("<<ComboboxSelected>>", self._on_mode_change)

        tk.Label(
            opts_card,
            text="Potwierdzenie dźwiękowe:",
            font=(font_family, 9, "bold"),
            fg=fg,
            bg=card,
        ).pack(anchor="w")
        self.feedback_var = tk.StringVar()
        rev_fb = {v: k for k, v in FEEDBACK_LABELS.items()}
        self.feedback_var.set(rev_fb.get(self.cfg.feedback.mode, next(iter(FEEDBACK_LABELS))))

        fb_combo = ttk.Combobox(
            opts_card,
            textvariable=self.feedback_var,
            values=list(FEEDBACK_LABELS.keys()),
            state="readonly",
            takefocus=0,
        )
        fb_combo.pack(fill="x", pady=(4, 8))
        fb_combo.bind("<<ComboboxSelected>>", self._on_feedback_change)

        self.follow_up_var = tk.BooleanVar(value=self.cfg.trigger.follow_up_enabled)
        follow_cb = tk.Checkbutton(
            opts_card,
            text=f"Tryb rozmowy (bez powtarzania hasła przez {int(self.cfg.trigger.follow_up_seconds)} s)",
            variable=self.follow_up_var,
            command=self._on_follow_up_change,
            takefocus=0,
            bg=card,
            fg=fg,
            selectcolor="#111827",
            activebackground=card,
            activeforeground=fg,
            font=(font_family, 9),
        )
        follow_cb.pack(anchor="w", pady=(0, 4))

        self.dictation_var = tk.BooleanVar(value=False)
        dict_cb = tk.Checkbutton(
            opts_card,
            text="Tryb dyktowania (wpisuj wszystko co mówisz; 'koniec dyktowania' wyłącza)",
            variable=self.dictation_var,
            command=self._on_dictation_change,
            takefocus=0,
            bg=card,
            fg=fg,
            selectcolor="#111827",
            activebackground=card,
            activeforeground=fg,
            font=(font_family, 9),
        )
        dict_cb.pack(anchor="w", pady=(0, 4))

        # Speaker verification row (owner voiceprint lock + 3-sample enrollment button)
        spk_row = tk.Frame(opts_card, bg=card)
        spk_row.pack(fill="x", pady=(0, 4))
        self.speaker_var = tk.BooleanVar(
            value=bool(self.cfg.speaker.enabled and self._speaker.is_enrolled)
        )
        self.speaker_cb = tk.Checkbutton(
            spk_row,
            text="Tylko mój głos (ignoruj inne osoby)",
            variable=self.speaker_var,
            command=self._on_speaker_toggle,
            takefocus=0,
            bg=card,
            fg=fg,
            selectcolor="#111827",
            activebackground=card,
            activeforeground=fg,
            font=(font_family, 9),
        )
        self.speaker_cb.pack(side="left")

        enroll_txt = "🎙 Nagraj głos ponownie" if self._speaker.is_enrolled else "🎙 Nagraj mój głos"
        self.enroll_btn = tk.Button(
            spk_row,
            text=enroll_txt,
            font=(font_family, 8, "bold"),
            bg="#374151",
            fg="#f9fafb",
            activebackground="#4b5563",
            activeforeground="#ffffff",
            relief="flat",
            cursor="hand2",
            takefocus=0,
            padx=8,
            pady=2,
            command=self._start_voice_enrollment,
        )
        self.enroll_btn.pack(side="right")

        self.dry_run_var = tk.BooleanVar(value=self.cfg.general.dry_run)
        dry_cb = tk.Checkbutton(
            opts_card,
            text="Tryb testowy (pokaż co zrobi, ale nie klikaj)",
            variable=self.dry_run_var,
            command=self._on_dry_run_change,
            takefocus=0,
            bg=card,
            fg=fg,
            selectcolor="#111827",
            activebackground=card,
            activeforeground=fg,
            font=(font_family, 9),
        )
        dry_cb.pack(anchor="w")

        # Live feed card
        feed_card = tk.Frame(main, bg=card, padx=12, pady=10)
        feed_card.pack(fill="both", expand=True, pady=(0, 10))

        tk.Label(
            feed_card, text="Ostatnia aktywność", font=(font_family, 9, "bold"), fg=fg, bg=card
        ).pack(anchor="w", pady=(0, 6))
        self.heard_lbl = tk.Label(
            feed_card,
            text="Usłyszano: —",
            font=(font_family, 9),
            fg=muted,
            bg=card,
            anchor="w",
            justify="left",
            wraplength=490,
        )
        self.heard_lbl.pack(fill="x", pady=(0, 4))

        self.action_lbl = tk.Label(
            feed_card,
            text="Akcja: Oczekiwanie na polecenie…",
            font=(font_family, 10, "bold"),
            fg="#38bdf8",
            bg=card,
            anchor="w",
            justify="left",
            wraplength=490,
        )
        self.action_lbl.pack(fill="x")

        # Polish quick cheat-sheet
        tips = (
            'Przykłady:  "następny slajd"  •  "Dell, wpisz dzień dobry"  •  "Dell, zacznij dyktowanie"\n'
            '"Dell, przełącz na PowerPointa"  •  "Dell, pokaż przeglądarkę"  •  "Dell, wycisz"'
        )
        tk.Label(
            main,
            text=tips,
            font=(font_family, 9),
            fg=muted,
            bg=bg,
            justify="center",
        ).pack(fill="x")

    def _toggle_pause(self) -> None:
        if self._enrolling:
            return
        if self._paused_event.is_set():
            self._paused_event.clear()
            self.toggle_btn.configure(text="⏸  Wstrzymaj nasłuchiwanie", bg="#2563eb")
            if self._ready:
                self.status_lbl.configure(text="● Słucham…", fg="#22c55e")
        else:
            self._paused_event.set()
            self.toggle_btn.configure(text="▶  Wznów nasłuchiwanie", bg="#16a34a")
            self.status_lbl.configure(text="⏸ Wstrzymany", fg="#f59e0b")

    def _on_mode_change(self, _event: object = None) -> None:
        new_mode = MODE_LABELS[self.mode_var.get()]
        with self._lock:
            self.cfg.trigger.mode = new_mode

    def _on_feedback_change(self, _event: object = None) -> None:
        new_fb = FEEDBACK_LABELS[self.feedback_var.get()]
        with self._lock:
            self.cfg.feedback.mode = new_fb
        self._feedback.set_mode(new_fb)

    def _on_dry_run_change(self) -> None:
        with self._lock:
            self.cfg.general.dry_run = bool(self.dry_run_var.get())

    def _on_follow_up_change(self) -> None:
        with self._lock:
            self.cfg.trigger.follow_up_enabled = bool(self.follow_up_var.get())

    def _on_dictation_change(self) -> None:
        if self.dictation_var.get():
            self._dictation_event.set()
            if self._ready and not self._paused_event.is_set():
                self.status_lbl.configure(text="● Dyktowanie…", fg="#a855f7")
        else:
            self._dictation_event.clear()
            if self._ready and not self._paused_event.is_set():
                self.status_lbl.configure(text="● Słucham…", fg="#22c55e")

    def _on_speaker_toggle(self) -> None:
        want_on = bool(self.speaker_var.get())
        if want_on and not self._speaker.is_enrolled:
            self.speaker_var.set(False)
            self._start_voice_enrollment()
            return
        with self._lock:
            self.cfg.speaker.enabled = want_on

    def _start_voice_enrollment(self) -> None:
        if self._enrolling:
            return
        self._enrolling = True
        self.enroll_btn.configure(state="disabled", text="Nagrywanie…")
        was_paused = self._paused_event.is_set()
        self._paused_event.set()
        self._restart_capture_event.set()  # Release mic stream cleanly during enrollment
        threading.Thread(
            target=self._enrollment_worker,
            args=(was_paused,),
            name="vp-speaker-enroll",
            daemon=True,
        ).start()

    def _enrollment_worker(self, was_paused: bool) -> None:
        import numpy as np
        import sounddevice as sd

        prompts = [
            '1/3 — Przeczytaj: "Dell, otwórz program Word i nowy dokument"',
            '2/3 — Przeczytaj: "Dell, pokaż przeglądarkę i kalkulator"',
            '3/3 — Przeczytaj: "Dell, zapisz tekst i zacznij dyktowanie"',
        ]
        clips: list[np.ndarray] = []
        try:
            self._ui_queue.put(("status", ("● Ładowanie modelu głosu…", "#fbbf24")))
            self._speaker._ensure_session()
            device_idx = resolve_device(self.cfg.audio.device)
            try:
                dev_sr = round(float(sd.query_devices(device_idx, "input")["default_samplerate"]))
            except Exception:  # noqa: BLE001
                dev_sr = 16000
            sr = dev_sr if dev_sr > 0 else 16000
            dur_s = 6.0

            for i, prompt in enumerate(prompts, start=1):
                if self._stop_event.is_set():
                    return
                self._ui_queue.put(("heard", prompt))
                # Give 2 seconds to read the prompt before recording starts
                for prep in (2, 1):
                    if self._stop_event.is_set():
                        return
                    self._ui_queue.put(("status", (f"⏳ Próbka {i}/3 — przygotuj się ({prep}s)…", "#fbbf24")))
                    self._ui_queue.put(("action", (f"Przygotuj się do przeczytania zdania {i}/3…", "#fbbf24")))
                    time.sleep(1.0)

                self._ui_queue.put(("status", (f"🔴 MÓW TERAZ — próbka {i}/3 (6 s)…", "#ef4444")))
                self._ui_queue.put(("action", ("Mów teraz spokojnie normalnym głosem (6 s)…", "#ef4444")))
                rec = sd.rec(int(sr * dur_s), samplerate=sr, channels=1, dtype="float32", device=device_idx)
                for rem in range(int(dur_s), 0, -1):
                    if self._stop_event.is_set():
                        sd.stop()
                        return
                    self._ui_queue.put(("status", (f"🔴 MÓW TERAZ — próbka {i}/3 ({rem} s)…", "#ef4444")))
                    time.sleep(1.0)
                sd.wait()
                clip_16k = resample_to_16k(rec[:, 0], sr, int(16000 * dur_s))
                clips.append(clip_16k)
                self._ui_queue.put(("action", (f"✓ Nagrano próbkę {i}/3", "#22c55e")))
                time.sleep(0.8)

            self._ui_queue.put(("status", ("● Zapisywanie wzorca głosu…", "#38bdf8")))
            self._speaker.enroll_samples(clips, sample_rate=16000)
            with self._lock:
                self.cfg.speaker.enabled = True
            self._ui_queue.put(("enroll_done", True))
            self._ui_queue.put(
                ("action", ("✓ Zapisano Twój głos! Inne osoby w pokoju będą ignorowane.", "#22c55e"))
            )
            self._feedback.play_phrase("Zapisano głos właściciela")
        except Exception as exc:
            logger.exception("Voice enrollment failed")
            self._ui_queue.put(("enroll_done", False))
            self._ui_queue.put(("action", (f"Błąd nagrywania głosu: {exc}", "#ef4444")))
        finally:
            self._enrolling = False
            if not was_paused:
                self._paused_event.clear()
                self._ui_queue.put(("status", ("● Słucham…", "#22c55e")))
            else:
                self._ui_queue.put(("status", ("⏸ Wstrzymany", "#f59e0b")))

    def _on_thresh_change(self, val: str) -> None:
        new_val = float(val)
        self.thresh_val_lbl.configure(text=f"{new_val:.3f}")
        with self._lock:
            self.cfg.audio.vad_rms_threshold = new_val
            # Let manual slider adjustments take immediate visible effect
            self.cfg.audio.adaptive_vad = False

    def _on_mic_change(self, _event: object = None) -> None:
        spec = self._device_label_to_spec.get(self.mic_var.get(), "")
        with self._lock:
            self.cfg.audio.device = spec
        self._restart_capture_event.set()

    def _start_worker(self) -> None:
        self._worker = threading.Thread(target=self._worker_loop, daemon=True)
        self._worker.start()

    def _worker_loop(self) -> None:
        router: CommandRouter | None = None
        stt = None
        try:
            self._ui_queue.put(("status", ("● Uruchamianie AI…", "#fbbf24")))
            ok_llm, llm_msg, spawned = _ensure_llm_running(
                self.cfg.router.llm_base_url,
                self.cfg.router.llm_model,
                stop_event=self._stop_event,
            )
            if spawned is not None and "18766" in self.cfg.router.llm_base_url:
                self._managed_llm_proc = spawned
            if self._stop_event.is_set():
                return
            self._ui_queue.put(("llm_status", (llm_msg, "#22c55e" if ok_llm else "#f59e0b")))

            adapter = get_os_adapter()
            router = CommandRouter(
                self.cfg.router, allow_type_text=self.cfg.general.allow_type_text
            )
            executor = ActionExecutor(
                adapter,
                dry_run=self.cfg.general.dry_run,
                cooldown_seconds=self.cfg.general.cooldown_seconds,
                notifications=False,
                allow_type_text=self.cfg.general.allow_type_text,
            )

            # Warm up the LLM model in background so the first live voice command has zero cold lag
            if ok_llm and self.cfg.router.enable_llm:
                threading.Thread(
                    target=lambda: router.llm.route("wycisz", windows=[]),
                    name="vp-llm-warmup",
                    daemon=True,
                ).start()

            stt_name = "Parakeet" if self.cfg.stt.backend == "parakeet" else "Whisper"
            self._ui_queue.put(("status", (f"● Ładowanie {stt_name}…", "#fbbf24")))
            stt = build_stt_backend(self.cfg.stt, language=self.cfg.general.language)
            if self._stop_event.is_set():
                return

            stt_label = getattr(stt, "resolved_model", self.cfg.stt.model)
            stt_dev = getattr(stt, "resolved_device", self.cfg.stt.device)
            logger.info(
                "SESSION START | adapter=%s | stt=%s(%s) | llm=%s (%s) | mode=%s | dry_run=%s",
                adapter.name,
                stt_label,
                stt_dev,
                self.cfg.router.llm_model,
                llm_msg,
                self.cfg.trigger.mode,
                self.cfg.general.dry_run,
            )

            history: deque[str] = deque(maxlen=max(1, self.cfg.router.context_window_size))
            follow_up_until = 0.0
            self._ready = True
            if self._paused_event.is_set():
                self._ui_queue.put(("status", ("⏸ Wstrzymany", "#f59e0b")))
            else:
                self._ui_queue.put(("status", ("● Słucham…", "#22c55e")))

            def _on_level(rms: float, eff_thresh: float) -> None:
                self._latest_level = (rms, eff_thresh)

            while not self._stop_event.is_set():
                if self._enrolling:
                    time.sleep(0.1)
                    continue
                self._restart_capture_event.clear()
                capture = UtteranceCapture(self.cfg.audio)
                try:
                    for audio in capture.iter_utterances(
                        stop_check=lambda: self._stop_event.is_set()
                        or self._restart_capture_event.is_set(),
                        is_paused=lambda: self._paused_event.is_set()
                        or self._feedback.is_mic_gated(),
                        on_level=_on_level,
                    ):
                        if self._stop_event.is_set():
                            break
                        with self._lock:
                            spk_enabled = bool(self.cfg.speaker.enabled)
                        if spk_enabled and self._speaker.is_enrolled:
                            t_spk = time.perf_counter()
                            is_owner, spk_score = self._speaker.verify(
                                audio, sample_rate=TARGET_SAMPLE_RATE
                            )
                            spk_ms = (time.perf_counter() - t_spk) * 1000.0
                            if not is_owner:
                                logger.info(
                                    "SPEAKER_REJECTED | spk=%.0fms | score=%.2f | thresh=%.2f",
                                    spk_ms,
                                    spk_score,
                                    self._speaker.threshold,
                                )
                                self._ui_queue.put(
                                    (
                                        "action",
                                        (
                                            f"(inny głos — pominięto, zgodność {int(max(0.0, spk_score) * 100)}%)",
                                            "#9ca3af",
                                        ),
                                    )
                                )
                                if not self._paused_event.is_set():
                                    self._ui_queue.put(("status", ("● Słucham…", "#22c55e")))
                                continue
                            logger.info("SPEAKER_OK | spk=%.0fms | score=%.2f", spk_ms, spk_score)

                        self._ui_queue.put(("status", ("● Rozpoznawanie…", "#38bdf8")))
                        t_stt = time.perf_counter()
                        transcript = stt.transcribe(audio, sample_rate=TARGET_SAMPLE_RATE)
                        stt_ms = (time.perf_counter() - t_stt) * 1000.0
                        if not transcript:
                            peak = float(audio.max()) if len(audio) else 0.0
                            logger.info(
                                "EMPTY_STT | stt=%.0fms | clip=%.2fs | peak=%.3f",
                                stt_ms,
                                len(audio) / max(1, self.cfg.audio.sample_rate),
                                peak,
                            )
                            if not self._paused_event.is_set():
                                self._ui_queue.put(("status", ("● Słucham…", "#22c55e")))
                            continue

                        self._ui_queue.put(("heard", transcript))

                        with self._lock:
                            trigger_cfg = self.cfg.trigger.model_copy()
                            executor.dry_run = self.cfg.general.dry_run

                        # Continuous dictation mode: type everything until "koniec dyktowania"
                        if self._dictation_event.is_set():
                            if match_dictation_stop(transcript, trigger_cfg.prefixes):
                                self._dictation_event.clear()
                                self._feedback.play_phrase("Koniec dyktowania")
                                logger.info("DICTATION STOP | stt=%.0fms | text=%r", stt_ms, transcript)
                                self._ui_queue.put(("dictation", False))
                                self._ui_queue.put(("action", ("■ Koniec dyktowania", "#9ca3af")))
                                if not self._paused_event.is_set():
                                    self._ui_queue.put(("status", ("● Słucham…", "#22c55e")))
                                continue
                            try:
                                if executor.dry_run:
                                    msg = f'[TEST] ✎ "{transcript}"'
                                else:
                                    adapter.type_text(transcript + " ")
                                    msg = f'✎ Wpisano: "{transcript}"'
                                logger.info(
                                    "DICTATED | dry_run=%s | stt=%.0fms | text=%r",
                                    executor.dry_run,
                                    stt_ms,
                                    transcript,
                                )
                                self._ui_queue.put(("action", (msg, "#a855f7")))
                            except Exception as exc:
                                self._feedback.play_skip()
                                logger.exception("Dictation typing failed")
                                self._ui_queue.put(("action", (f"Błąd dyktowania: {exc}", "#ef4444")))
                            if not self._paused_event.is_set():
                                self._ui_queue.put(("status", ("● Dyktowanie…", "#a855f7")))
                            continue

                        gate = SpokenTriggerGate(trigger_cfg)
                        trig = gate.check(transcript)
                        in_follow_up = (
                            trigger_cfg.follow_up_enabled and time.monotonic() < follow_up_until
                        )
                        if not trig.triggered and not in_follow_up:
                            history.append(transcript)
                            logger.info(
                                "IGNORED | stt=%.0fms | mode=%s | text=%r",
                                stt_ms,
                                trigger_cfg.mode,
                                transcript,
                            )
                            self._ui_queue.put(
                                ("action", ("(zwykła mowa — pominięto)", "#9ca3af"))
                            )
                            if not self._paused_event.is_set():
                                self._ui_queue.put(("status", ("● Słucham…", "#22c55e")))
                            continue

                        command_text = trig.command if trig.triggered else transcript
                        matched_label = trig.matched_trigger if trig.triggered else "follow_up"
                        logger.info(
                            "TRIGGERED | stt=%.0fms | match=%s | cmd=%r",
                            stt_ms,
                            matched_label,
                            command_text,
                        )
                        if match_dictation_start(command_text):
                            self._dictation_event.set()
                            follow_up_until = 0.0
                            self._feedback.play_phrase("Dyktowanie włączone")
                            logger.info("DICTATION START | match=%s | cmd=%r", matched_label, command_text)
                            self._ui_queue.put(("dictation", True))
                            self._ui_queue.put(
                                ("action", ("✎ Dyktowanie włączone — powiedz 'koniec dyktowania'", "#a855f7"))
                            )
                            if not self._paused_event.is_set():
                                self._ui_queue.put(("status", ("● Dyktowanie…", "#a855f7")))
                            continue
                        try:
                            windows = adapter.list_windows()
                            decision = router.route(
                                command_text, windows=windows, recent_history=list(history)
                            )
                            history.append(transcript)
                            result = executor.execute(decision)
                            if result.executed:
                                self._feedback.play_ok(decision.actions)
                                if trigger_cfg.follow_up_enabled:
                                    follow_up_until = (
                                        time.monotonic() + trigger_cfg.follow_up_seconds
                                    )
                                prefix = "[TEST] " if result.dry_run else "✓ "
                                msg = f"{prefix}{', '.join(result.summary)} ({decision.latency_ms:.0f} ms)"
                                logger.info(
                                    "EXECUTED | dry_run=%s | source=%s | route=%.0fms | conf=%.2f | actions=%s",
                                    result.dry_run,
                                    decision.source,
                                    decision.latency_ms,
                                    decision.confidence,
                                    result.summary,
                                )
                                self._ui_queue.put(("action", (msg, "#22c55e")))
                            else:
                                # Non-command speech during follow-up cleanly closes the window
                                if not trig.triggered:
                                    follow_up_until = 0.0
                                    self._ui_queue.put(
                                        ("action", ("(zwykła mowa — zamknięto tryb rozmowy)", "#9ca3af"))
                                    )
                                else:
                                    self._feedback.play_skip()
                                    self._ui_queue.put(
                                        ("action", (f"Pominięto: {result.skipped_reason}", "#f59e0b"))
                                    )
                                logger.info(
                                    "SKIPPED | source=%s | route=%.0fms | conf=%.2f | reason=%s",
                                    decision.source,
                                    decision.latency_ms,
                                    decision.confidence,
                                    result.skipped_reason,
                                )
                        except Exception as exc:
                            self._feedback.play_skip()
                            logger.exception("Action execution failed")
                            self._ui_queue.put(("action", (f"Błąd akcji: {exc}", "#ef4444")))

                        if not self._paused_event.is_set():
                            if (
                                trigger_cfg.follow_up_enabled
                                and time.monotonic() < follow_up_until
                            ):
                                self._ui_queue.put(
                                    ("status", ("● Słucham dalej (bez hasła)…", "#38bdf8"))
                                )
                            else:
                                self._ui_queue.put(("status", ("● Słucham…", "#22c55e")))
                except Exception as exc:  # noqa: BLE001 — auto-retry if USB/HDMI mic disconnects
                    if self._stop_event.is_set():
                        break
                    logger.warning("Audio capture error (%s); retrying in 2s", exc)
                    self._ui_queue.put(("status", ("● Ponowne łączenie mikrofonu…", "#f59e0b")))
                    self._ui_queue.put(("action", (f"Błąd mikrofonu: {exc}", "#ef4444")))
                    time.sleep(2.0)
        except Exception as exc:
            logger.exception("GUI worker failed during startup")
            self._ui_queue.put(("status", ("✖ Błąd uruchamiania", "#ef4444")))
            self._ui_queue.put(("action", (str(exc), "#ef4444")))
        finally:
            logger.info("SESSION STOP")
            if router is not None:
                router.close()
            if stt is not None:
                stt.close()

    def _drain_ui_queue(self) -> None:
        try:
            # Update live mic bar from latest slot (never backs up during window drags)
            rms, eff_thresh = self._latest_level
            width = max(1, self.meter_canvas.winfo_width())
            scale_max = max(0.15, eff_thresh * 2.0)
            ratio = min(1.0, rms / scale_max)
            thresh_x = int(width * min(1.0, eff_thresh / scale_max))
            bar_color = "#22c55e" if rms >= eff_thresh else "#64748b"
            self.meter_canvas.coords(self.meter_bar, 0, 0, int(width * ratio), 14)
            self.meter_canvas.itemconfig(self.meter_bar, fill=bar_color)
            self.meter_canvas.coords(self.meter_thresh_line, thresh_x, 0, thresh_x, 14)
            self.thresh_val_lbl.configure(text=f"{eff_thresh:.3f}")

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
                elif kind == "heard":
                    self.heard_lbl.configure(text=f'Usłyszano: "{payload}"')
                elif kind == "action":
                    text, color = payload  # type: ignore[misc]
                    self.action_lbl.configure(text=f"Akcja: {text}", fg=color)
                elif kind == "dictation":
                    self.dictation_var.set(bool(payload))
                elif kind == "enroll_done":
                    ok = bool(payload)
                    self.enroll_btn.configure(
                        state="normal",
                        text="🎙 Nagraj głos ponownie" if self._speaker.is_enrolled else "🎙 Nagraj mój głos",
                    )
                    if ok:
                        self.speaker_var.set(True)
        except Exception:
            logger.exception("Error in PresenterGUI UI loop")
        finally:
            if not self._stop_event.is_set():
                self.root.after(60, self._drain_ui_queue)

    def _on_close(self) -> None:
        self._stop_event.set()
        self._feedback.close()
        if self._worker is not None and self._worker.is_alive():
            self._worker.join(timeout=1.5)
        proc = self._managed_llm_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except (OSError, subprocess.SubprocessError):
                pass
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def launch_gui(config_path: Path | None = None) -> None:
    """Entry point for `voice-presenter-gui` and `voice-presenter gui`."""
    log_path = _setup_gui_logging()
    try:
        PresenterGUI(config_path=config_path).run()
    except Exception as exc:
        logger.exception("Fatal error launching Voice Presenter GUI")
        try:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror(
                "Voice Presenter — Błąd",
                f"Nie udało się uruchomić aplikacji:\n\n{exc}\n\nSzczegóły: {log_path}",
            )
            root.destroy()
        except Exception as dialog_exc:  # noqa: BLE001
            logger.debug("Could not display error dialog: %s", dialog_exc)
        raise


if __name__ == "__main__":
    launch_gui()
