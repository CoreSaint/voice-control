# Voice Presenter

Cross-platform, 100% local voice controller for live presentations in **Polish** (and English).

- **Develop & test on Linux (Hyprland)** via `hyprctl`, `wtype`, and `wpctl`.
- **Run natively on Windows** via Win32 `EnumWindows`, `SendInput` (including `KEYEVENTF_UNICODE` for Polish diacritics), `pycaw` audio control, and optional **PowerPoint COM** slideshow automation (works even when PowerPoint is unfocused on a projector).
- **Two-speed routing**:
  1. **Fast path (~1 ms):** diacritic-tolerant Polish & English matcher for instant slide navigation (*"następny slajd"*, *"dwa slajdy dalej"*, *"slajd numer 5"*, *"poprzedni slajd"*, *"pełny ekran"*, *"wycisz"*).
  2. **Local LLM router (~300–700 ms):** OpenAI-compatible client (Ollama, `llama-server`, LM Studio) with live open-window awareness + strict JSON Schema allowlist for multi-step or app-switching commands (*"przełącz na przeglądarkę i pokaż następną kartę"*).

---

## Quick Start (Linux Hyprland — Dev Machine)

```bash
cd ~/Projects/voice-presenter
cp config.example.toml config.toml

# Core CLI + fast-path + LLM router + tests
uv sync --extra dev

# Add local Polish Whisper STT (large-v3-turbo)
uv sync --extra stt

# Optional: add openWakeWord low-CPU wake-word engine
uv sync --extra wakeword
```

### Verify & Test Without Touching Your Desktop

```bash
# Check OS adapter, microphone, STT packages, and LLM endpoint
uv run voice-presenter doctor

# Inspect open windows seen by the router
uv run voice-presenter windows

# Test Polish fast-path routing (dry-run by default)
uv run voice-presenter test-command "następny slajd proszę"
uv run voice-presenter test-command "dwa slajdy dalej"

# Test trigger gate + window-aware LLM routing against your local llama-server (:18765)
VOICE_PRESENTER_LLM_URL=http://127.0.0.1:18765/v1 \
VOICE_PRESENTER_LLM_MODEL=gemma26 \
uv run voice-presenter test-command --check-trigger "Komputer, przełącz na przeglądarkę i następna karta"

# Run live listener in dry-run mode first
uv run voice-presenter run --dry-run
```

---

## Quick Start (Windows — Double-Click Setup for Non-Technical Users)

1. Install [Ollama for Windows](https://ollama.com/download/windows) (one-time click-through installer).
2. Download or clone this repository onto the Windows PC:
   ```powershell
   git clone https://github.com/CoreSaint/voice-presenter.git
   ```
   *(Or click **Code → Download ZIP** on GitHub and unzip it.)*
3. Double-click **`Install Voice Presenter.bat`** once. It automatically installs Python/dependencies, downloads **Parakeet TDT 0.6B v3** (Polish/EU speech recognition, ONNX CPU) and **`gemma4:e4b`**, and creates a **`Voice Presenter`** icon on the **Desktop**.
4. From then on, the presenter just **double-clicks the `Voice Presenter` Desktop icon** (or **`Start Voice Presenter.bat`**) — it opens a simple Polish window with a big Pause/Resume button, live mic meter, and no terminal window.

*(Optional: when you're ready to hand over a compiled folder with zero Python/uv setup, run `scripts\build-windows-exe.ps1` on Windows to build `dist\VoicePresenter\VoicePresenter.exe`.)*

---

## Trigger Modes

Configure in `config.toml` or pass `--mode`:

| Mode | How it triggers | Best for |
|---|---|---|
| `prefix` | Listens via VAD + Polish Whisper; fires only when speech starts with a prefix (*"Komputer, ..."*, *"Asystent, ..."*) | Zero accidental triggers while speaking Polish |
| `presentation` | Prefix triggers **plus** natural Polish slide cues (*"następny slajd"*, *"poprzedni slajd"*) without saying a robot name | Smooth live presentations |
| `wakeword` | Ultra-light `openWakeWord` (~1–2% CPU); Whisper only runs after hearing the wake word | Longest battery / silent fan |

---

## Benchmarked Local Models (Polish, 16-Case Presentation Suite)

- **STT:** **`parakeet`** (`nemo-parakeet-tdt-0.6b-v3` INT8 ONNX, default) — **~300–450 ms on CPU**, 25 EU languages incl. Polish, zero CUDA dependencies. *(Optional: `faster_whisper` via `uv sync --extra stt`.)*
- **Router LLM (tested on AMD Radeon 860M Vulkan, `Q4_K_M`, compact JSON schema + dynamic window-ID enum):**
  - **`gemma4:e4b`** *(default)* — **15/16 (93.8%)**, 3/3 safety, ~2.7 s p50 on iGPU (~0.3–0.6 s on discrete GPU)
  - **`bielik-11b-v3.2`** — **15/16 (93.8%)**, 3/3 safety, strongest native Polish nuance (recommended if the Windows machine has a discrete NVIDIA GPU)
  - **`ministral-3:3b`** — **13/16 (81.2%)**, fastest & lightest (~2.0 GB, ~2.1 s p50 on iGPU)

Full benchmark harness and JSON/HTML results live in `bench/`.

---

## Project Layout

```text
src/voice_presenter/
├── adapters/
│   ├── base.py             # Cross-platform OSAdapter interface + MockOSAdapter
│   ├── linux_hyprland.py   # Hyprland (hyprctl, wtype, wpctl)
│   └── windows.py          # Windows native (Win32 EnumWindows, SendInput, pycaw, PowerPoint COM)
├── audio/
│   ├── capture.py          # Cross-platform PipeWire/WASAPI mic capture + VAD
│   ├── stt.py              # faster-whisper (Polish large-v3-turbo) + OpenAI Whisper API
│   └── triggers.py         # SpokenTriggerGate (prefix/presentation) + openWakeWord
├── router/
│   ├── fast_path.py        # <1 ms Polish & English deterministic slide/audio matcher
│   └── llm_router.py       # OpenAI-compatible strict JSON Schema router with live window list
├── config.py               # TOML + env config
├── executor.py             # Allowlisted executor with cooldown & dry-run
├── models.py               # Flat Pydantic schemas optimized for 3B–8B models
├── pipeline.py             # Live audio -> STT -> router -> action loop
└── cli.py                  # Typer CLI (run, test-command, windows, devices, doctor)
```
