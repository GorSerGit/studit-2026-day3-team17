import csv
import hashlib
import importlib
import json
import math
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from numbers import Real
from pathlib import Path
from statistics import mean, stdev

FORECAST = ("dnbr_10m", "core_temp_out_10m", "condenser_vacuum_10m")
VIRTUAL_TRUTH = {
    "primary_pressure_mpa_virtual": "true_primary_pressure_mpa",
    "sg_level_mm_virtual": "true_sg_level_mm",
}
TRUTH = {**{target: "true_" + target for target in FORECAST}, **VIRTUAL_TRUTH}
UNITS = dict(zip(TRUTH, ("ratio", "degC", "kPa", "MPa", "mm")))
RAW_FIELDS = (
    "step_id", "core_thermal_mw", "neutron_flux_pct", "rod_bank_pct", "xenon_osc_index",
    *(f"loop{i}_temp_{direction}_c" for direction in ("in", "out") for i in range(1, 5)),
    "mcp_speed_rpm", "mcp_vibration_mm_s", "primary_pressure_mpa_raw",
    "sg_level_mm_raw", "feedwater_flow_tph", "steam_flow_tph", "electric_power_mw",
    "grid_target_mw", "condenser_vacuum_kpa", "ambient_temp_c", "humidity_pct",
    "wind_speed_ms", "cooling_water_temp_c",
)
SENSOR_FIELDS = {
    "primary_pressure_mpa_virtual": "primary_pressure_mpa_raw",
    "sg_level_mm_virtual": "sg_level_mm_raw",
}
CLASSIFIER = "model_fault_classifier"
VIRTUAL = "model_virtual_sensor"
FULL = (
    "model_steady_core", "model_load_maneuver", "model_weather_condenser",
    "model_fast_boost_v1", "model_legacy_kalman",
)
REQUIRED = set(FULL) | {CLASSIFIER, VIRTUAL}
PANEL_FIELDS = (
    "split", "regime", "task", "model_id", "target", "unit", "n", "n_valid",
    "coverage", "invalid", "mae", "rmse", "bias", "pred_std", "max_abs_error",
    "score", "accuracy", "precision", "recall", "f1",
)


@dataclass
class Sample:
    raw: dict
    truth: dict
    regime: str
    sensor_fault: bool


def optional_number(value):
    return None if value.strip().lower() in ("", "nan", "null", "none") else float(value)


def read_samples(path, labels):
    required = set(RAW_FIELDS) | set(TRUTH.values()) | {"true_regime_label", "sensor_fault_flag"}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = required - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"Missing CSV fields: {sorted(missing)}")
        samples = []
        for row in reader:
            raw = {field: optional_number(row[field]) for field in RAW_FIELDS}
            step = raw["step_id"]
            if step is None or not math.isfinite(step) or step != int(step):
                raise ValueError(f"Invalid step_id at CSV line {reader.line_num}")
            raw["step_id"] = int(step)
            if samples and raw["step_id"] <= samples[-1].raw["step_id"]:
                raise ValueError(f"step_id is not increasing at CSV line {reader.line_num}")
            truth = {target: float(row[field]) for target, field in TRUTH.items()}
            if not all(math.isfinite(value) for value in truth.values()):
                raise ValueError(f"Non-finite target at CSV line {reader.line_num}")
            regime, fault = row["true_regime_label"], row["sensor_fault_flag"]
            if regime not in labels or fault not in ("0", "1"):
                raise ValueError(f"Invalid label at CSV line {reader.line_num}")
            samples.append(Sample(raw, truth, regime, fault == "1"))
    if {sample.regime for sample in samples} != set(labels):
        raise ValueError("The CSV must cover all six regime labels.")
    return samples


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inspect_pack(pack):
    sys.path.insert(0, str(pack))
    model_module = importlib.import_module("npp_models")
    numpy = importlib.import_module("numpy")
    labels = tuple(model_module.REGIME_LABELS.values())
    data = pack / "data" / "historical_regimes_validation.csv"
    samples = read_samples(data, labels)
    models, model_hashes = {}, {}
    for path in sorted((pack / "models").glob("*.joblib")):
        model = model_module.load_pretrained_model(path)
        model_id = model.model_id
        if model_id != path.stem or model_id in models:
            raise ValueError(f"Unexpected or duplicate model ID in {path.name}: {model_id}")
        example = model.predict(samples[0].raw)
        if model_id == CLASSIFIER:
            scores = model.predict_proba(samples[0].raw)
            probabilities = scores.get("probabilities", {})
            if example not in labels or scores.get("predicted_regime") != example:
                raise ValueError(f"{model_id} returned an inconsistent class label.")
            if set(probabilities) != set(labels):
                raise ValueError(f"{model_id} returned unexpected probability labels.")
            outputs = "regime, class scores"
        else:
            expected = set(FORECAST) if model_id != VIRTUAL else set(FORECAST[:2]) | set(VIRTUAL_TRUTH)
            if not isinstance(example, dict) or set(example) != expected:
                raise ValueError(f"{model_id} returned unexpected forecast fields.")
            outputs = ", ".join(example)
        models[model_id] = model
        model_hashes[model_id] = sha256(path)
        print(f"{model_id}: {outputs}")
    if set(models) != REQUIRED:
        raise ValueError(f"Unexpected model inventory: {sorted(models)}")
    print(f"Python {sys.version.split()[0]}, NumPy {numpy.__version__}")
    print(f"Rows: {len(samples)}. Regimes: {dict(Counter(s.regime for s in samples))}")
    print(f"Sensor fault rows: {sum(s.sensor_fault for s in samples)}")
    for field in SENSOR_FIELDS.values():
        print(f"Missing {field}: {sum(s.raw[field] is None for s in samples)}")
    return samples, labels, models, {"csv_sha256": sha256(data), "model_sha256": model_hashes}


def evaluate_numeric(samples, indices, predictions, target):
    values, errors = [], []
    positive = target in ("dnbr_10m", "condenser_vacuum_10m", "primary_pressure_mpa_virtual")
    for i in indices:
        value = predictions[i].get(target)
        if not isinstance(value, Real) or not math.isfinite(value):
            continue
        if (positive and value <= 0) or (target == "core_temp_out_10m" and value <= -273.15):
            continue
        values.append(float(value))
        errors.append(float(value) - samples[i].truth[target])
    n, n_valid = len(indices), len(values)
    result = {"n": n, "n_valid": n_valid, "invalid": n - n_valid, "coverage": n_valid / n}
    if errors:
        result.update(
            mae=mean(map(abs, errors)), rmse=math.sqrt(mean(e * e for e in errors)),
            bias=mean(errors), pred_std=stdev(values) if len(values) > 1 else 0.0,
            max_abs_error=max(map(abs, errors)),
        )
    return result


def normalized_mae(metrics, scales):
    if any(metrics[target]["invalid"] for target in FORECAST):
        return None
    return mean(metrics[target]["mae"] / scales[target] for target in FORECAST)


def classification_rows(samples, indices, predictions, labels, split):
    counts = Counter((samples[i].regime, predictions[i]) for i in indices)
    n = len(indices)
    accuracy = sum(counts[label, label] for label in labels) / n
    rows, confusion = [], []
    for label in labels:
        support = sum(counts[label, predicted] for predicted in labels)
        emitted = sum(counts[actual, label] for actual in labels)
        tp = counts[label, label]
        precision = tp / emitted if emitted else 0.0
        recall = tp / support
        f1 = 2 * precision * recall / (precision + recall) if tp else 0.0
        rows.append(dict(split=split, regime=label, task="classification", model_id=CLASSIFIER,
                         target=label, n=support, precision=precision, recall=recall, f1=f1))
        confusion.extend(dict(split=split, actual=label, predicted=pred, count=counts[label, pred])
                         for pred in labels)
    rows.append(dict(split=split, regime="ALL", task="classification", model_id=CLASSIFIER,
                     target="macro", n=n, accuracy=accuracy, f1=mean(row["f1"] for row in rows)))
    return rows, confusion


def write_csv(path, fields, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: round(value, 9) if isinstance(value, float) else value
                             for key, value in row.items()})


def evaluate_restored_inputs(samples, splits, models, scales, eligible_ids):
    from .pipeline import SENSOR, SoftSensor, corrected_readings
    from .telemetry import Telemetry

    model_module = importlib.import_module("npp_models")
    soft_sensor = SoftSensor(models[VIRTUAL])
    restored_inputs = []
    candidate_rows = set(splits["all"][SENSOR])
    restored_rows = set()
    for i, sample in enumerate(samples):
        frame = Telemetry(sample.raw["step_id"], sample.raw)
        observations = soft_sensor.observe(frame, model_module.compute_engineered_features(sample.raw))
        if i in candidate_rows and any(s["restored"] is not None for s in observations.values()):
            restored_rows.add(i)
        restored_inputs.append(corrected_readings(sample.raw, observations))

    predictions = {model_id: models[model_id].predict(restored_inputs) for model_id in eligible_ids}
    rows, scores, counts = [], {}, {}
    for split, groups in splits.items():
        indices = [i for i in groups[SENSOR] if i in restored_rows]
        counts[split] = len(indices)
        scores[split] = {}
        if not indices:
            continue
        for model_id, values in predictions.items():
            metrics = {}
            for target in FORECAST:
                metrics[target] = evaluate_numeric(samples, indices, values, target)
                rows.append(dict(split=split + "_restored", regime=SENSOR, task="forecast",
                                 model_id=model_id, target=target, unit=UNITS[target], **metrics[target]))
            scores[split][model_id] = normalized_mae(metrics, scales)

    usable = {model_id: score for model_id, score in scores["selection"].items() if score is not None}
    ordered = sorted(usable, key=lambda model_id: (usable[model_id], model_id))
    if not ordered or not counts["audit"]:
        raise ValueError("No complete forecast model could be validated after sensor replacement.")
    restored_route = {
        "primary": ordered[0], "fallbacks": ordered[1:],
        "selection_scores": usable, "audit_scores": scores["audit"],
        "selection_rows": counts["selection"], "audit_rows": counts["audit"],
    }
    return restored_route, rows


def validate_pack(pack, reports: Path):
    samples, labels, models, fingerprints = pack
    raw = [sample.raw for sample in samples]
    predictions = {model_id: model.predict(raw) for model_id, model in models.items()}
    for model_id, result in predictions.items():
        if not isinstance(result, list) or len(result) != len(samples):
            raise ValueError(f"Wrong batch shape for {model_id}")
        if model_id == CLASSIFIER and any(label not in labels for label in result):
            raise ValueError("The classifier emitted an unknown label.")
        if model_id != CLASSIFIER and any(not isinstance(row, dict) for row in result):
            raise ValueError(f"Invalid prediction type for {model_id}")

    by_regime = defaultdict(list)
    for i, sample in enumerate(samples):
        by_regime[sample.regime].append(i)
    splits = {"selection": {}, "audit": {}, "all": dict(by_regime)}
    for label, indices in by_regime.items():
        if len(indices) < 3:
            raise ValueError(f"Too few samples to split {label}")
        cut = int(len(indices) * 0.6)
        splits["selection"][label], splits["audit"][label] = indices[:cut], indices[cut:]
    selection = sorted(i for group in splits["selection"].values() for i in group)
    scales = {target: stdev(samples[i].truth[target] for i in selection) for target in FORECAST}
    if any(scale <= 0 for scale in scales.values()):
        raise ValueError("All forecast targets must vary in the selection split.")

    rows, confusion = [], []
    forecast_scores = {}
    for split, groups in splits.items():
        indices_for_split = sorted(i for group in groups.values() for i in group)
        class_rows, matrix = classification_rows(samples, indices_for_split, predictions[CLASSIFIER],
                                                 labels, split)
        rows.extend(class_rows)
        confusion.extend(matrix)
        for label, indices in groups.items():
            for model_id in (*FULL, VIRTUAL):
                results = predictions[model_id]
                targets = (*FORECAST[:2], *VIRTUAL_TRUTH) if model_id == VIRTUAL else FORECAST
                metrics = {}
                for target in targets:
                    metrics[target] = evaluate_numeric(samples, indices, results, target)
                    rows.append(dict(split=split, regime=label,
                                     task="virtual_sensor" if target in VIRTUAL_TRUTH else "forecast",
                                     model_id=model_id, target=target, unit=UNITS[target], **metrics[target]))
                if model_id in FULL:
                    score = normalized_mae(metrics, scales)
                    forecast_scores[split, label, model_id] = score
                    rows.append(dict(split=split, regime=label, task="forecast_score", model_id=model_id,
                                     target="normalized_mae", n=len(indices), score=score))

    for split, predicate in (
        ("startup", lambda s: s.raw["step_id"] <= 60),
        ("after_startup", lambda s: s.raw["step_id"] > 60),
    ):
        indices = [i for i in by_regime["NORMAL_OPERATION"] if predicate(samples[i])]
        if indices:
            for model_id in FULL:
                for target in FORECAST:
                    rows.append(dict(split=split, regime="NORMAL_OPERATION", task="forecast",
                                     model_id=model_id, target=target, unit=UNITS[target],
                                     **evaluate_numeric(samples, indices, predictions[model_id], target)))

    for target, field in SENSOR_FIELDS.items():
        for split, indices in (
            ("fault_present_value", [i for i, s in enumerate(samples) if s.sensor_fault and s.raw[field] is not None]),
            ("fault_missing_value", [i for i, s in enumerate(samples) if s.sensor_fault and s.raw[field] is None]),
        ):
            if indices:
                rows.append(dict(split=split, regime="SENSOR_DRIFT_OR_FREEZE", task="virtual_sensor",
                                 model_id=VIRTUAL, target=target, unit=UNITS[target],
                                 **evaluate_numeric(samples, indices, predictions[VIRTUAL], target)))

    excluded = {model_id: "marked as a trap by the supplied artifact; measured on all splits"
                for model_id in FULL if getattr(models[model_id], "is_trap", False)}
    routes = {}
    for label in labels:
        selection_scores = {}
        for model_id in FULL:
            score = forecast_scores["selection", label, model_id]
            if model_id not in excluded and score is not None:
                selection_scores[model_id] = score
        ordered = sorted(selection_scores, key=lambda model_id: (selection_scores[model_id], model_id))
        if not ordered:
            raise ValueError(f"No complete forecast model passed selection for {label}")
        audit = {model_id: forecast_scores["audit", label, model_id] for model_id in FULL}
        routes[label] = {
            "primary": ordered[0], "fallbacks": ordered[1:], "selection_scores": selection_scores,
            "audit_scores": audit, "selection_rows": len(splits["selection"][label]),
            "audit_rows": len(splits["audit"][label]),
        }
        audit_score = audit[ordered[0]]
        audit_text = "invalid" if audit_score is None else f"{audit_score:.6f}"
        print(f"{label}: {ordered[0]}, audit score {audit_text}")

    restored_route, restored_rows = evaluate_restored_inputs(
        samples, splits, models, scales, [model_id for model_id in FULL if model_id not in excluded]
    )
    routes["SENSOR_DRIFT_OR_FREEZE"]["with_virtual_sensor"] = restored_route
    rows.extend(restored_rows)
    print(f"SENSOR_DRIFT_OR_FREEZE after restoration: {restored_route['primary']}")

    registry = {
        "selection_method": "First 60% of each regime by step_id; audit on the remaining 40%.",
        "score_method": "Mean of the three MAEs divided by their selection target standard deviations; lower is better.",
        "fingerprints": fingerprints, "selection_target_scales": scales,
        "excluded_from_routing": excluded, "routes": routes,
        "auxiliary_models": {
            "classifier": {"id": CLASSIFIER, "outputs": list(labels)},
            "virtual_sensor": {"id": VIRTUAL, "outputs": [*FORECAST[:2], *VIRTUAL_TRUTH]},
        },
    }
    reports.mkdir(parents=True, exist_ok=True)
    write_csv(reports / "model_validation_report.csv", PANEL_FIELDS, rows)
    write_csv(reports / "classifier_confusion.csv", ("split", "actual", "predicted", "count"), confusion)
    (reports / "model_registry.json").write_text(json.dumps(registry, indent=2) + "\n", encoding="utf-8")
    print(f"Reports: {reports}")
