"""
FaultForge — Root-Cause Evaluation Benchmark CLI (Phase 8)

Evaluates the autonomous diagnostic agent against known deterministic fault scenarios.

Execution Modes:
1. Automated / Mock Mode (Default):
   Uses deterministic mock LLM provider. Fast, reproducible, and makes ZERO external API calls.
   Usage:
     python scripts/run_benchmark.py --mode=mock

2. Live Benchmark Mode:
   Evaluates against the live Google Gemini API and running microservice environment.
   WARNING: This mode consumes Google Gemini API quota and may incur usage costs.
   Usage:
     # PowerShell
     $env:GEMINI_API_KEY = "your-api-key"
     python scripts/run_benchmark.py --mode=live

     # Bash
     export GEMINI_API_KEY="your-api-key"
     python scripts/run_benchmark.py --mode=live
"""

import argparse
import os
import sys
from pathlib import Path

# Add incident-engine to sys.path
incident_engine_dir = Path(__file__).resolve().parent.parent / "incident-engine"
sys.path.insert(0, str(incident_engine_dir))

from dotenv import load_dotenv
repo_root = Path(__file__).resolve().parent.parent
load_dotenv(incident_engine_dir / ".env")
load_dotenv(repo_root / ".env")
load_dotenv()
if not os.getenv("GEMINI_API_KEY"):
    load_dotenv(repo_root / ".env.example")
if not os.getenv("GEMINI_API_KEY"):
    load_dotenv(incident_engine_dir / ".env.example")

from app.evaluation import (
    BenchmarkRunner,
    list_scenarios,
    get_scenario,
)


def main():
    parser = argparse.ArgumentParser(
        description="FaultForge Root-Cause Evaluation Benchmark (Phase 8)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--mode",
        choices=["mock", "live"],
        default="mock",
        help="Benchmark execution mode: 'mock' (default, automated/deterministic) or 'live' (invokes Gemini API).",
    )
    parser.add_argument(
        "--scenarios",
        type=str,
        default="all",
        help="Comma-separated list of scenario IDs to run, or 'all'. Default: all",
    )
    parser.add_argument(
        "--output",
        type=str,
        default=None,
        help="Custom output file path for saving benchmark results JSON (default: evaluation/reports/benchmark_report_<mode>_<timestamp>.json)",
    )
    parser.add_argument(
        "--max-turns",
        type=int,
        default=4,
        help="Maximum diagnostic turns allowed per scenario investigation. Default: 4",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Target Gemini model identifier (default: reads GEMINI_MODEL from env, fallback: gemini-3.5-flash-lite)",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        default=True,
        help="Enforce strict evidence grounding validation (reject fabricated evidence). Default: True",
    )
    parser.add_argument(
        "--list-scenarios",
        action="store_true",
        help="List all registered benchmark scenarios and exit",
    )

    args = parser.parse_args()

    if args.list_scenarios:
        scenarios = list_scenarios()
        print("\nRegistered Benchmark Scenarios:")
        print("=" * 70)
        for s in scenarios:
            print(f"- {s.scenario_id}: {s.name} ({s.affected_service})")
            print(f"  Alert: {s.expected_alert}")
            print(f"  Expected RCA: {s.expected_root_cause[:80]}...")
            print()
        sys.exit(0)

    print("=" * 75)
    print("FaultForge — Autonomous Diagnostic Agent Root-Cause Evaluation Benchmark")
    print("=" * 75)

    if args.mode == "live":
        print("\n" + "!" * 75)
        print("WARNING: LIVE BENCHMARK MODE SELECTED")
        print("This mode invokes the live Google Gemini API and requires real microservice telemetry.")
        print("Executing this benchmark WILL CONSUME API QUOTA and MAY INCUR USAGE COSTS.")
        print("!" * 75 + "\n")

        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            print("[ERROR] GEMINI_API_KEY environment variable is not set!")
            print("To run in live mode, export your API key:")
            print("  PowerShell: $env:GEMINI_API_KEY = 'your_key'")
            print("  Bash:       export GEMINI_API_KEY='your_key'")
            sys.exit(1)
        print(f"[*] API Key detected: {api_key[:6]}...{api_key[-4:]}")

    # Determine output directory
    output_dir = repo_root / "evaluation" / "reports"
    if args.output:
        output_path = Path(args.output)
        if not output_path.is_absolute():
            output_path = repo_root / output_path
        output_dir = output_path.parent
    else:
        output_path = None

    runner = BenchmarkRunner(
        mode=args.mode,
        model_name=args.model,
        max_turns=args.max_turns,
        strict=args.strict,
        output_dir=output_dir,
    )
    if args.mode == "live":
        print(f"[*] Target Model:     {runner.model_name}")

    sids = None if args.scenarios == "all" else [s.strip() for s in args.scenarios.split(",")]
    report = runner.run_benchmark(scenario_ids=sids, save_results=True)

    print("\n" + report.to_markdown_summary())

    if output_path:
        saved_file = report.save_to_file(output_path)
        print(f"\n[+] Results saved to: {saved_file}")

    print("=" * 75)
    print(f"BENCHMARK COMPLETED: Overall Root-Cause Accuracy = {report.overall_accuracy * 100:.1f}%")
    print(f"HIGH-Confidence Correctness Rate = {report.high_confidence_correctness_rate * 100:.1f}%")
    print(f"Evidence Validation Success Rate = {report.evidence_validation_success_rate * 100:.1f}%")
    print("=" * 75)


if __name__ == "__main__":
    main()
