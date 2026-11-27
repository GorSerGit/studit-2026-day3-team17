import json
from collections import Counter, defaultdict
from pathlib import Path

from .explanations import ExplanationBuilder
from .telemetry import Telemetry
from .validation import FORECAST, read_samples, sha256


def write_event(handle, event, **data):
    handle.write(json.dumps(dict(event=event, **data), ensure_ascii=False, allow_nan=False) + "\n")
    handle.flush()


def errors_by_target(sums, n, scales):
    if n == 0:
        return None
    mae = {key: sums[key] / n for key in FORECAST}
    return {"n": n, "mae": mae,
            "normalized_mae": sum(mae[key] / scales[key] for key in FORECAST) / len(FORECAST)}


def replay(pipeline, registry, csv_path, journal_path, summary_path):
    if sha256(csv_path) != registry["fingerprints"]["csv_sha256"]:
        raise ValueError("The CSV has changed. Run validate to rebuild the registry.")
    samples = read_samples(csv_path, pipeline.routes)
    journal_path = Path(journal_path)
    summary_path = Path(summary_path)
    for parent in {journal_path.parent, summary_path.parent}:
        parent.mkdir(parents=True, exist_ok=True)

    audit = {key: route["selection_rows"] for key, route in registry["routes"].items()}
    scales = registry["selection_target_scales"]
    base_ids = sorted({model_id for route in pipeline.routes.values()
                       for model_id in (route["primary"], *route["fallbacks"])})
    mode_counts = Counter()
    model_counts = Counter()
    changes = []
    errors = Counter()
    detected = Counter()
    abs_errors = defaultdict(Counter)
    n_errors = Counter()
    previous_route = None
    explanations = ExplanationBuilder(pipeline.routes)
    correct = 0
    with journal_path.open("w", encoding="utf-8") as journal:
        for sample in samples:
            snapshot = pipeline.process(Telemetry(sample.raw["step_id"], sample.raw))
            mode_counts[sample.regime] += 1
            is_audit = mode_counts[sample.regime] > audit[sample.regime]
            if is_audit:
                correct += int(snapshot.regime == sample.regime)
            if snapshot.error:
                errors[snapshot.error] += 1
            for key, state in snapshot.sensors.items():
                if state["fault"]:
                    detected[key] += 1
                if state["restored"] is not None:
                    detected["restored_" + key] += 1
            model_counts[snapshot.active_model_id or "unavailable"] += 1
            route = (snapshot.regime, snapshot.active_model_id)
            if route != previous_route:
                changes.append({"step": snapshot.step, "regime": snapshot.regime, "model": snapshot.active_model_id})
                previous_route = route
            explanation = explanations.build(snapshot)
            write_event(journal, "replay_frame", **snapshot.to_dict(), true_regime=sample.regime,
                        split="audit" if is_audit else "selection",
                        explanation=explanation.local_view() if explanation else None)
            if is_audit and snapshot.forecast:
                forecasts = {"adaptive": snapshot.forecast}
                for model_id in base_ids:
                    forecasts[model_id] = pipeline.models[model_id].predict(sample.raw)
                for name, forecast in forecasts.items():
                    n_errors[name] += 1
                    for key in FORECAST:
                        abs_errors[name][key] += abs(forecast[key] - sample.truth[key])

    summary = {
        "rows": len(samples),
        "routes": dict(model_counts),
        "transitions": changes,
        "faults_and_restorations": dict(detected),
        "errors": dict(errors),
        "audit_rows": sum(mode_counts[key] - audit[key] for key in mode_counts),
        "audit_regime_correct": correct,
        "audit_accuracy": {name: errors_by_target(values, n_errors[name], scales)
                           for name, values in abs_errors.items()},
    }
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary
