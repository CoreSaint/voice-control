"""End-to-end voice listening, routing, and execution loop."""

from __future__ import annotations

import signal
from collections import deque

from rich.console import Console

from voice_presenter.adapters import OSAdapter
from voice_presenter.audio import (
    AudioFeedback,
    SpeakerVerifier,
    SpokenTriggerGate,
    UtteranceCapture,
    WakeWordDetector,
    build_stt_backend,
)
from voice_presenter.config import AppConfig
from voice_presenter.executor import ActionExecutor
from voice_presenter.router import CommandRouter
from voice_presenter.router.dictation import match_dictation_start, match_dictation_stop


class VoicePresenterPipeline:
    """Runs the continuous mic -> trigger -> STT -> router -> OS action loop."""

    def __init__(
        self,
        config: AppConfig,
        adapter: OSAdapter,
        console: Console | None = None,
    ) -> None:
        self.config = config
        self.adapter = adapter
        self.console = console or Console()
        self.router = CommandRouter(
            config.router, allow_type_text=config.general.allow_type_text
        )
        self.executor = ActionExecutor(
            adapter,
            dry_run=config.general.dry_run,
            cooldown_seconds=config.general.cooldown_seconds,
            notifications=config.general.notifications,
            allow_type_text=config.general.allow_type_text,
        )
        self.trigger_gate = SpokenTriggerGate(config.trigger)
        self.feedback = AudioFeedback(config.feedback)
        self.speaker_verifier = SpeakerVerifier(
            profile_path=config.speaker.profile_path or None,
            threshold=config.speaker.threshold,
        )
        self.history: deque[str] = deque(maxlen=max(1, config.router.context_window_size))
        self._stop_requested = False

    def request_stop(self, *_: object) -> None:
        self._stop_requested = True

    def run(self) -> None:
        if hasattr(signal, "SIGINT"):
            try:
                signal.signal(signal.SIGINT, self.request_stop)
                if hasattr(signal, "SIGTERM"):
                    signal.signal(signal.SIGTERM, self.request_stop)
            except ValueError:
                pass  # Not running on main thread

        self.console.print(
            f"[bold cyan]Voice Presenter[/bold cyan] "
            f"(adapter=[green]{self.adapter.name}[/green], "
            f"lang=[yellow]{self.config.general.language}[/yellow], "
            f"mode=[magenta]{self.config.trigger.mode}[/magenta], "
            f"dry_run={self.config.general.dry_run})"
        )

        wake_detector = None
        if self.config.trigger.mode == "wakeword":
            self.console.print(
                f"Loading wake-word model [bold]{self.config.trigger.wakeword_model}[/bold]..."
            )
            wake_detector = WakeWordDetector(
                model_name=self.config.trigger.wakeword_model,
                threshold=self.config.trigger.wakeword_threshold,
            )

        self.console.print(
            f"Loading STT backend [bold]{self.config.stt.backend}[/bold] "
            f"([cyan]{self.config.stt.model}[/cyan])..."
        )
        stt = build_stt_backend(self.config.stt, language=self.config.general.language)
        capture = UtteranceCapture(self.config.audio)

        self.console.print("[bold green]Listening...[/bold green] Press Ctrl+C to stop.\n")
        dictation_mode = False

        def _on_wake(score: float) -> None:
            self.console.print(f"[bold magenta]● Wake word detected[/bold magenta] (score={score:.2f})")

        try:
            for audio in capture.iter_utterances(
                stop_check=lambda: self._stop_requested,
                is_paused=self.feedback.is_mic_gated,
                wake_detector=wake_detector,
                on_wake=_on_wake,
            ):
                if self.config.speaker.enabled and self.speaker_verifier.is_enrolled:
                    is_owner, spk_score = self.speaker_verifier.verify(
                        audio, sample_rate=self.config.audio.sample_rate
                    )
                    if not is_owner:
                        self.console.print(
                            f"[dim]Ignored other voice (score={spk_score:.2f} < "
                            f"{self.speaker_verifier.threshold:.2f})[/dim]"
                        )
                        continue
                transcript = stt.transcribe(audio, sample_rate=self.config.audio.sample_rate)
                if not transcript:
                    continue

                if dictation_mode:
                    if match_dictation_stop(transcript, self.config.trigger.prefixes):
                        dictation_mode = False
                        self.feedback.play_phrase("Koniec dyktowania")
                        self.console.print("[bold magenta]■ Dictation stopped[/bold magenta]")
                        continue
                    if self.config.general.dry_run:
                        self.console.print(f"[cyan]DRY-RUN DICTATE:[/cyan] {transcript}")
                    else:
                        self.adapter.type_text(transcript + " ")
                        self.console.print(f"[green]DICTATED:[/green] {transcript}")
                    continue

                if wake_detector is not None:
                    command_text = transcript
                    matched_label = f"wakeword:{self.config.trigger.wakeword_model}"
                else:
                    trig = self.trigger_gate.check(transcript)
                    if not trig.triggered:
                        self.history.append(transcript)
                        self.console.print(f"[dim]Heard (ignored): {transcript}[/dim]")
                        continue
                    command_text = trig.command
                    matched_label = trig.matched_trigger

                if match_dictation_start(command_text):
                    dictation_mode = True
                    self.feedback.play_phrase("Dyktowanie włączone")
                    self.console.print(
                        "[bold magenta]● Dictation mode ON[/bold magenta] "
                        "(say 'koniec dyktowania' to stop)"
                    )
                    continue

                self.console.print(
                    f"[bold yellow]▶ Command[/bold yellow] [{matched_label}]: {command_text}"
                )
                try:
                    windows = self.adapter.list_windows()
                    decision = self.router.route(
                        command_text,
                        windows=windows,
                        recent_history=list(self.history),
                    )
                    self.history.append(transcript)

                    result = self.executor.execute(decision)
                    if result.executed:
                        self.feedback.play_ok(decision.actions)
                        tag = "[cyan]DRY-RUN[/cyan]" if result.dry_run else "[green]EXECUTED[/green]"
                        self.console.print(
                            f"  {tag} ({decision.source}, {decision.latency_ms:.0f} ms, "
                            f"conf={decision.confidence:.2f}): {', '.join(result.summary)}"
                        )
                    else:
                        self.feedback.play_skip()
                        self.console.print(
                            f"  [dim]Skipped ({decision.source}, {decision.latency_ms:.0f} ms): "
                            f"{result.skipped_reason}[/dim]"
                        )
                except Exception as exc:  # noqa: BLE001 — includes Windows COMError / pywintypes
                    self.feedback.play_skip()
                    self.console.print(f"  [red]Action error (continuing): {exc}[/red]")
        finally:
            self.feedback.close()
            stt.close()
            self.router.close()
            self.console.print("\n[bold]Stopped.[/bold]")
