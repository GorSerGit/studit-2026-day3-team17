import argparse
import getpass
import json
import math
import os
import sys
from pathlib import Path

from .live import SCENARIOS, error_details, probe_api, run_live
from .ornith import MODEL_ID, OrnithWorker, ask_ornith, validate_answer
from .pipeline import load_pipeline, pack_module
from .replay import replay
from .simulator import create_simulator_client
from .validation import inspect_pack, validate_pack

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PACK = ROOT / "Day3_Participant_Pack" / "Day3_Participant_Pack"


def credentials(ask):
    key = getpass.getpass("Competition API key: ") if ask else os.getenv("STUDIT_API_KEY", "")
    key = key.strip()
    if not key:
        raise ValueError("Set STUDIT_API_KEY or use --ask-key.")
    return key


def main():
    parser = argparse.ArgumentParser(description="Stud-IT Day 3 simulator forecast pipeline")
    parser.add_argument("command", choices=("inspect", "validate", "replay", "probe", "live", "gui"))
    parser.add_argument("--pack", type=Path, default=DEFAULT_PACK)
    parser.add_argument("--reports", type=Path, default=ROOT / "reports")
    parser.add_argument("--journal", type=Path)
    parser.add_argument("--scenario", choices=SCENARIOS)
    parser.add_argument("--ticks", type=int, default=30)
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--ornith", action="store_true")
    parser.add_argument("--ask-key", action="store_true")
    parser.add_argument("--simulator-interface", type=int, metavar="INDEX",
                        help="Windows interface index for simulator requests")
    parser.add_argument("--ornith-interface", type=int, metavar="INDEX",
                        help="Windows interface index for Ornith requests")
    args = parser.parse_args()
    if args.ticks <= 0 or not math.isfinite(args.interval) or args.interval < 0:
        parser.error("--ticks must be positive and --interval must be finite and nonnegative.")
    for option, index in (("--simulator-interface", args.simulator_interface),
                          ("--ornith-interface", args.ornith_interface)):
        if index is not None and (sys.platform != "win32" or not 0 < index <= 0xFFFFFFFF):
            parser.error(f"{option} requires a positive Windows interface index.")
    if args.command == "live" and args.dry_run and args.scenario:
        parser.error("--dry-run cannot be combined with --scenario.")

    pack_path, reports = args.pack.resolve(), args.reports.resolve()
    try:
        if args.command == "gui":
            from .desktop.window import launch

            return launch(pack_path, reports, args.simulator_interface, args.ornith_interface)
        if args.command in ("inspect", "validate"):
            pack = inspect_pack(pack_path)
            if args.command == "validate":
                validate_pack(pack, reports)
            return 0
        if args.command in ("replay", "live"):
            pipeline, registry = load_pipeline(pack_path, reports / "model_registry.json")
        if args.command == "replay":
            summary = replay(
                pipeline, registry, pack_path / "data/historical_regimes_validation.csv",
                args.journal or reports / "replay_frames.jsonl", reports / "replay_summary.json",
            )
            print(json.dumps({key: summary[key] for key in
                              ("rows", "routes", "faults_and_restorations", "errors", "audit_accuracy")},
                             ensure_ascii=False, indent=2))
            return 1 if summary["errors"] else 0

        if args.command == "probe" and args.ornith:
            key = credentials(args.ask_key)
            context = {
                "step": 0, "reason_id": "probe", "observed": "Получен тестовый срез симулятора.",
                "model_reason": "По итогам проверки выбрана стационарная модель.", "forecast_note": None,
            }
            answer = ask_ornith(key, context, interface_index=args.ornith_interface)
            validate_answer(answer, context)
            print(json.dumps({"model": MODEL_ID, "answer_received": True}))
            return 0

        key = credentials(args.ask_key)
        client_type = pack_module(pack_path, "npp_api_client").NPPAutomationClient
        client = create_simulator_client(client_type, key, args.simulator_interface)
        if args.command == "probe":
            status = probe_api(client)
            print(json.dumps(status, ensure_ascii=False, indent=2))
            return int(bool(status["missing_model_fields"]))

        worker = OrnithWorker(key, interface_index=args.ornith_interface) if args.ornith else None
        statistics = run_live(pipeline, client, args.journal or reports / "live.jsonl",
                              args.ticks, args.interval, args.scenario, args.dry_run, worker)
        print(json.dumps(statistics))
        expected = "valid_frames" if args.dry_run else "forecasts_acknowledged"
        return 0 if statistics.get(expected) else 1
    except (OSError, ValueError) as exc:
        print(json.dumps(error_details(exc, args.command), ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
