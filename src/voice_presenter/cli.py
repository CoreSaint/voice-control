"""Command-line interface for Voice Presenter."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from voice_presenter.adapters import get_os_adapter
from voice_presenter.audio import SpokenTriggerGate, list_input_devices
from voice_presenter.config import load_config
from voice_presenter.executor import ActionExecutor
from voice_presenter.gui import launch_gui
from voice_presenter.pipeline import VoicePresenterPipeline
from voice_presenter.router import CommandRouter

app = typer.Typer(
    name="voice-presenter",
    help="Cross-platform Polish/English local voice controller for live presentations.",
    no_args_is_help=True,
)
console = Console()


@app.command()
def gui(
    config: Annotated[
        Path | None, typer.Option("--config", "-c", help="Path to config.toml")
    ] = None,
) -> None:
    """Open the simple Polish presenter GUI window (double-click friendly)."""
    launch_gui(config_path=config)


@app.command()
def dictate(
    config: Annotated[
        Path | None, typer.Option("--config", "-c", help="Path to config.toml")
    ] = None,
) -> None:
    """Open the dedicated Voxtype-style Voice Dictation window (clipboard or direct typing)."""
    from voice_presenter.dictate_gui import launch_dictate_gui

    launch_dictate_gui(config_path=config)


@app.command()
def run(
    config: Annotated[
        Path | None, typer.Option("--config", "-c", help="Path to config.toml")
    ] = None,
    mode: Annotated[
        str | None,
        typer.Option("--mode", "-m", help="Override trigger mode: prefix | presentation | wakeword"),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Log planned actions without controlling the desktop"),
    ] = False,
    language: Annotated[
        str | None, typer.Option("--language", "-l", help="Override language (pl/en)")
    ] = None,
) -> None:
    """Start continuous voice listening and computer control."""
    cfg = load_config(config)
    if mode is not None:
        if mode not in {"prefix", "presentation", "wakeword"}:
            raise typer.BadParameter("mode must be one of: prefix, presentation, wakeword")
        cfg.trigger.mode = mode  # type: ignore[assignment]
    if dry_run:
        cfg.general.dry_run = True
    if language is not None:
        cfg.general.language = language

    adapter = get_os_adapter()
    pipeline = VoicePresenterPipeline(cfg, adapter, console=console)
    pipeline.run()


@app.command("test-command")
def test_command(
    text: Annotated[
        str, typer.Argument(help="Simulated voice command or full triggered utterance")
    ],
    config: Annotated[
        Path | None, typer.Option("--config", "-c", help="Path to config.toml")
    ] = None,
    execute: Annotated[
        bool,
        typer.Option("--execute", help="Actually perform the desktop action (default is dry-run)"),
    ] = False,
    check_trigger: Annotated[
        bool,
        typer.Option("--check-trigger", help="Run the spoken trigger gate before routing"),
    ] = False,
    no_llm: Annotated[
        bool, typer.Option("--no-llm", help="Disable LLM fallback (fast-path only)")
    ] = False,
) -> None:
    """Test how a spoken Polish/English command is routed against your live open windows."""
    cfg = load_config(config)
    if no_llm:
        cfg.router.enable_llm = False

    adapter = get_os_adapter()
    windows_list = adapter.list_windows()

    command = text
    if check_trigger:
        trig = SpokenTriggerGate(cfg.trigger).check(text)
        if not trig.triggered:
            console.print(f"[yellow]Not triggered[/yellow] (mode={cfg.trigger.mode}): {text!r}")
            raise typer.Exit(code=0)
        console.print(f"[green]Triggered[/green] ({trig.matched_trigger}) -> {trig.command!r}")
        command = trig.command

    router = CommandRouter(cfg.router, allow_type_text=cfg.general.allow_type_text)
    try:
        decision = router.route(command, windows=windows_list)
    finally:
        router.close()

    console.print(f"[bold]Source:[/bold]     {decision.source} ({decision.latency_ms:.1f} ms)")
    console.print(
        f"[bold]Execute:[/bold]    {decision.should_execute} (confidence={decision.confidence:.2f})"
    )
    console.print(f"[bold]Reason:[/bold]     {decision.reason}")
    console.print(
        f"[bold]Actions:[/bold]    {[a.model_dump(exclude_none=True) for a in decision.actions]}"
    )

    executor = ActionExecutor(
        adapter, dry_run=not execute, allow_type_text=cfg.general.allow_type_text
    )
    result = executor.execute(decision, bypass_cooldown=True)
    if result.executed:
        tag = "[cyan]DRY-RUN[/cyan]" if result.dry_run else "[green]EXECUTED[/green]"
        console.print(f"{tag}: {', '.join(result.summary)}")
    else:
        console.print(f"[dim]Skipped: {result.skipped_reason}[/dim]")


@app.command()
def windows() -> None:
    """List open desktop windows as seen by the active OS adapter."""
    adapter = get_os_adapter()
    win_list = adapter.list_windows()
    table = Table(title=f"Open Windows ({adapter.name})")
    table.add_column("Active", justify="center")
    table.add_column("ID", style="cyan")
    table.add_column("WS", justify="right")
    table.add_column("App", style="green")
    table.add_column("Title")
    for w in win_list:
        table.add_row(
            "*" if w.focused else "",
            w.id,
            "" if w.workspace is None else str(w.workspace),
            w.app,
            w.title,
        )
    console.print(table)


@app.command()
def devices() -> None:
    """List available microphone input devices."""
    devs = list_input_devices()
    table = Table(title="Audio Input Devices")
    table.add_column("Default", justify="center")
    table.add_column("Index", justify="right", style="cyan")
    table.add_column("Channels", justify="right")
    table.add_column("Sample Rate", justify="right")
    table.add_column("Name", style="green")
    for d in devs:
        table.add_row(
            "*" if d["is_default"] else "",
            str(d["index"]),
            str(d["channels"]),
            f"{d['default_samplerate']:.0f} Hz",
            d["name"],
        )
    console.print(table)


@app.command()
def doctor(
    config: Annotated[
        Path | None, typer.Option("--config", "-c", help="Path to config.toml")
    ] = None,
) -> None:
    """Check OS adapter, microphone, STT packages, and local LLM server reachability."""
    cfg = load_config(config)
    table = Table(title="Voice Presenter Doctor")
    table.add_column("Component", style="bold")
    table.add_column("Status")

    try:
        adapter = get_os_adapter()
        for k, v in adapter.health_check().items():
            table.add_row(f"OS / {k}", v)
        table.add_row("OS / visible windows", str(len(adapter.list_windows())))
    except (RuntimeError, OSError) as exc:
        table.add_row("OS adapter", f"[red]ERROR: {exc}[/red]")

    try:
        devs = list_input_devices()
        table.add_row("Audio input devices", f"[green]{len(devs)} found[/green]")
    except (RuntimeError, OSError, ValueError) as exc:
        table.add_row("Audio input devices", f"[red]ERROR: {exc}[/red]")

    for mod, extra in (
        ("faster_whisper", "stt"),
        ("onnx_asr", "parakeet"),
        ("openwakeword", "wakeword"),
    ):
        try:
            __import__(mod)
            table.add_row(f"Package: {mod}", "[green]installed[/green]")
        except ImportError:
            table.add_row(
                f"Package: {mod}",
                f"[yellow]not installed[/yellow] (run: uv sync --extra {extra})",
            )

    router = CommandRouter(cfg.router)
    try:
        ok, msg = router.llm.check_health()
        color = "green" if ok else "yellow"
        table.add_row(
            f"LLM ({cfg.router.llm_base_url})",
            f"[{color}]{msg}[/{color}] (model={cfg.router.llm_model})",
        )
    finally:
        router.close()

    console.print(table)


if __name__ == "__main__":
    app()
