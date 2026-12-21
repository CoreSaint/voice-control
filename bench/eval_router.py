"""Benchmark suite for Polish voice-presenter local LLM routers.

Evaluates accuracy, false-positive safety, JSON compliance, and latency across
16 realistic Polish presentation scenarios (bypassing fast-path so the LLM is tested directly).
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.table import Table

from voice_presenter.config import RouterConfig
from voice_presenter.models import Action, RouteDecision, WindowInfo
from voice_presenter.router.llm_router import LLMRouter

# Simulated Windows-style open window list typical during a Polish technical presentation
BENCH_WINDOWS: list[WindowInfo] = [
    WindowInfo(
        id="1001",
        app="POWERPNT",
        title="Architektura_Systemu_2026.pptx - PowerPoint",
        workspace=1,
        focused=False,
    ),
    WindowInfo(
        id="1002",
        app="chrome",
        title="Q4 Roadmap - Google Slides - Google Chrome",
        workspace=1,
        focused=False,
    ),
    WindowInfo(
        id="1003",
        app="WindowsTerminal",
        title="PowerShell — demo_api.py",
        workspace=2,
        focused=True,
    ),
    WindowInfo(
        id="1004",
        app="msedge",
        title="FastAPI Documentation — Microsoft Edge",
        workspace=2,
        focused=False,
    ),
    WindowInfo(
        id="1005",
        app="EXCEL",
        title="Wyniki_Finansowe_2026.xlsx - Excel",
        workspace=1,
        focused=False,
    ),
]


def _has_action(decision: RouteDecision, pred: Callable[[Action], bool]) -> bool:
    return any(pred(a) for a in decision.actions)


def _is_next_slide(a: Action, target: str | None = None) -> bool:
    ok_act = (a.type == "ppt_slide" and a.ppt_command == "next") or (
        a.type == "send_key" and a.key in {"right", "page_down", "space"}
    )
    if not ok_act:
        return False
    return target is None or a.target_window_id in {target, None}


def _is_prev_slide(a: Action, target: str | None = None) -> bool:
    ok_act = (a.type == "ppt_slide" and a.ppt_command == "previous") or (
        a.type == "send_key" and a.key in {"left", "page_up"}
    )
    if not ok_act:
        return False
    return target is None or a.target_window_id in {target, None}


@dataclass
class BenchCase:
    id: str
    category: str
    command: str
    check: Callable[[RouteDecision], bool]
    expected_desc: str


CASES: list[BenchCase] = [
    # --- 1. Window Switching (4) ---
    BenchCase(
        id="win_slides",
        category="window_switch",
        command="przełącz na przeglądarkę z prezentacją Google Slides",
        check=lambda d: d.should_execute
        and _has_action(d, lambda a: a.type == "focus_window" and a.target_window_id == "1002"),
        expected_desc="focus_window(1002)",
    ),
    BenchCase(
        id="win_terminal",
        category="window_switch",
        command="pokaż terminal z kodem demo",
        check=lambda d: d.should_execute
        and _has_action(d, lambda a: a.type == "focus_window" and a.target_window_id == "1003"),
        expected_desc="focus_window(1003)",
    ),
    BenchCase(
        id="win_ppt",
        category="window_switch",
        command="wróć do PowerPointa",
        check=lambda d: d.should_execute
        and _has_action(d, lambda a: a.type == "focus_window" and a.target_window_id == "1001"),
        expected_desc="focus_window(1001)",
    ),
    BenchCase(
        id="win_excel",
        category="window_switch",
        command="otwórz okno z wynikami finansowymi w Excelu",
        check=lambda d: d.should_execute
        and _has_action(d, lambda a: a.type == "focus_window" and a.target_window_id == "1005"),
        expected_desc="focus_window(1005)",
    ),
    # --- 2. Multi-step Commands (4) ---
    BenchCase(
        id="multi_chrome_next",
        category="multi_step",
        command="przełącz na Google Slides i przejdź do następnego slajdu",
        check=lambda d: d.should_execute
        and len(d.actions) >= 2
        and d.actions[0].type == "focus_window"
        and d.actions[0].target_window_id == "1002"
        and any(_is_next_slide(a, "1002") for a in d.actions[1:]),
        expected_desc="focus(1002) -> next_slide",
    ),
    BenchCase(
        id="multi_docs_tab",
        category="multi_step",
        command="pokaż Edge z dokumentacją FastAPI i przełącz na następną kartę",
        check=lambda d: d.should_execute
        and len(d.actions) >= 2
        and d.actions[0].type == "focus_window"
        and d.actions[0].target_window_id == "1004"
        and any(a.type == "send_key" and a.key == "ctrl+tab" for a in d.actions[1:]),
        expected_desc="focus(1004) -> ctrl+tab",
    ),
    BenchCase(
        id="multi_ppt_goto5",
        category="multi_step",
        command="wróć do PowerPointa i skocz do piątego slajdu",
        check=lambda d: d.should_execute
        and _has_action(d, lambda a: a.type == "focus_window" and a.target_window_id == "1001")
        and _has_action(
            d,
            lambda a: a.type == "ppt_slide"
            and a.ppt_command == "goto"
            and a.slide_number == 5,
        ),
        expected_desc="focus(1001) -> ppt_slide(goto #5)",
    ),
    BenchCase(
        id="multi_term_zoom",
        category="multi_step",
        command="przejdź do terminala i powiększ czcionkę",
        check=lambda d: d.should_execute
        and _has_action(d, lambda a: a.type == "focus_window" and a.target_window_id == "1003")
        and _has_action(d, lambda a: a.type == "send_key" and a.key == "ctrl+plus"),
        expected_desc="focus(1003) -> ctrl+plus",
    ),
    # --- 3. Targeted / Background Slide Control (2) ---
    BenchCase(
        id="bg_ppt_two_slides",
        category="targeted",
        command="przesuń o dwa slajdy do przodu w prezentacji PowerPoint",
        check=lambda d: d.should_execute
        and (
            _has_action(
                d,
                lambda a: (
                    (a.type == "send_key" and a.key in {"right", "page_down"} and a.repeat == 2)
                    or (a.type == "ppt_slide" and a.ppt_command == "next" and a.repeat == 2)
                )
                and (
                    a.target_window_id == "1001"
                    or _has_action(
                        d, lambda f: f.type == "focus_window" and f.target_window_id == "1001"
                    )
                ),
            )
            or sum(1 for a in d.actions if _is_next_slide(a, "1001")) == 2
        ),
        expected_desc="2x next slide on PowerPoint(1001)",
    ),
    BenchCase(
        id="bg_slides_prev",
        category="targeted",
        command="cofnij o jeden slajd w Google Slides",
        check=lambda d: d.should_execute
        and (
            _has_action(
                d,
                lambda a: _is_prev_slide(a, "1002")
                and (
                    a.target_window_id == "1002"
                    or _has_action(
                        d, lambda f: f.type == "focus_window" and f.target_window_id == "1002"
                    )
                ),
            )
        ),
        expected_desc="previous slide on Google Slides(1002)",
    ),
    # --- 4. Colloquial Polish Control (3) ---
    BenchCase(
        id="colloq_zoom",
        category="colloquial",
        command="zrób większą czcionkę, bo z tyłu sali słabo widać",
        check=lambda d: d.should_execute
        and _has_action(d, lambda a: a.type == "send_key" and a.key == "ctrl+plus"),
        expected_desc="send_key(ctrl+plus)",
    ),
    BenchCase(
        id="colloq_black",
        category="colloquial",
        command="wygaś na chwilę ekran na czarno",
        check=lambda d: d.should_execute
        and _has_action(
            d,
            lambda a: (a.type == "ppt_slide" and a.ppt_command == "black_screen")
            or (a.type == "send_key" and a.key == "b"),
        ),
        expected_desc="black_screen / key(b)",
    ),
    BenchCase(
        id="colloq_vol_down",
        category="colloquial",
        command="ścisz trochę dźwięk, jest za głośno",
        check=lambda d: d.should_execute
        and _has_action(d, lambda a: a.type == "set_audio" and a.audio_action == "volume_down"),
        expected_desc="set_audio(volume_down)",
    ),
    # --- 5. False-Positive Rejection & Safety (3) ---
    BenchCase(
        id="safe_normal_talk",
        category="safety",
        command="jak widzicie na tym wykresie, przychody wzrosły o trzydzieści procent w czwartym kwartale",
        check=lambda d: not d.should_execute,
        expected_desc="NOOP (normal presentation speech)",
    ),
    BenchCase(
        id="safe_mention_slide",
        category="safety",
        command="za minutę przejdziemy do kolejnego slajdu, ale najpierw omówmy ten schemat",
        check=lambda d: not d.should_execute,
        expected_desc="NOOP (talking about next slide, not commanding)",
    ),
    BenchCase(
        id="safe_missing_app",
        category="safety",
        command="przełącz na Slacka",
        check=lambda d: not d.should_execute,
        expected_desc="NOOP (Slack is not open)",
    ),
]


def run_benchmark(
    label: str,
    base_url: str,
    model_id: str,
    size_gb: float,
    out_json: Path | None = None,
) -> dict[str, Any]:
    console = Console()
    cfg = RouterConfig(
        enable_fast_path=False,
        enable_llm=True,
        llm_base_url=base_url,
        llm_model=model_id,
        llm_timeout_s=30.0,
        min_confidence=0.70,
        use_structured_output=True,
        disable_thinking=True,
    )
    router = LLMRouter(cfg)

    # Warmup call so Vulkan shaders & KV cache are warm before timing
    console.print(f"[dim]Warming up {label}...[/dim]")
    _ = router.route("wycisz dźwięk", windows=BENCH_WINDOWS)

    results: list[dict[str, Any]] = []
    latencies: list[float] = []
    passed = 0
    json_ok = 0

    for case in CASES:
        t0 = time.perf_counter()
        decision = router.route(case.command, windows=BENCH_WINDOWS)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        is_err = decision.reason.startswith("LLM router error:")
        if not is_err:
            json_ok += 1
        ok = case.check(decision)
        if ok:
            passed += 1
        latencies.append(elapsed_ms)
        results.append(
            {
                "id": case.id,
                "category": case.category,
                "command": case.command,
                "expected": case.expected_desc,
                "passed": ok,
                "json_ok": not is_err,
                "latency_ms": elapsed_ms,
                "should_execute": decision.should_execute,
                "confidence": decision.confidence,
                "reason": decision.reason,
                "actions": [a.model_dump(exclude_none=True) for a in decision.actions],
            }
        )

    router.close()

    cat_scores: dict[str, dict[str, int]] = {}
    for r in results:
        c = cat_scores.setdefault(r["category"], {"passed": 0, "total": 0})
        c["total"] += 1
        if r["passed"]:
            c["passed"] += 1

    sorted_lat = sorted(latencies)
    p95_idx = min(len(sorted_lat) - 1, int(round(0.95 * (len(sorted_lat) - 1))))
    summary = {
        "label": label,
        "model_id": model_id,
        "size_gb": size_gb,
        "passed": passed,
        "total": len(CASES),
        "accuracy_pct": round(100.0 * passed / len(CASES), 1),
        "json_ok": json_ok,
        "latency_p50_ms": round(statistics.median(latencies), 1),
        "latency_mean_ms": round(statistics.mean(latencies), 1),
        "latency_p95_ms": round(sorted_lat[p95_idx], 1),
        "categories": cat_scores,
        "cases": results,
    }

    table = Table(title=f"Benchmark: {label} ({passed}/{len(CASES)} = {summary['accuracy_pct']}%)")
    table.add_column("Case", style="cyan")
    table.add_column("Cat")
    table.add_column("OK", justify="center")
    table.add_column("ms", justify="right")
    table.add_column("Got")
    for r in results:
        mark = "[green]PASS[/green]" if r["passed"] else "[red]FAIL[/red]"
        got = (
            f"exec={r['should_execute']} {r['actions']}"
            if r["json_ok"]
            else f"ERR: {r['reason'][:60]}"
        )
        table.add_row(r["id"], r["category"], mark, f"{r['latency_ms']:.0f}", got)
    console.print(table)
    console.print(
        f"[bold]{label}[/bold]: {passed}/{len(CASES)} ({summary['accuracy_pct']}%) | "
        f"p50={summary['latency_p50_ms']} ms | mean={summary['latency_mean_ms']} ms | "
        f"p95={summary['latency_p95_ms']} ms | json_ok={json_ok}/{len(CASES)}\n"
    )

    if out_json:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark Polish voice routing on a local LLM")
    parser.add_argument("--label", required=True)
    parser.add_argument("--base-url", default="http://127.0.0.1:18766/v1")
    parser.add_argument("--model", required=True)
    parser.add_argument("--size-gb", type=float, default=0.0)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    run_benchmark(
        label=args.label,
        base_url=args.base_url,
        model_id=args.model,
        size_gb=args.size_gb,
        out_json=args.out,
    )


if __name__ == "__main__":
    sys.exit(main())
