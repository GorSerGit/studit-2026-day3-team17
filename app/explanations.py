from dataclasses import dataclass, replace

from .pipeline import (
    CAVITATION, CRISIS, CRITICAL_DNBR, MANEUVER, NORMAL, NORMAL_VACUUM_LIMIT_KPA,
    SECONDARY_LEVEL_LIMIT_MM, SENSOR, WARNING_DNBR, WEATHER, triggered_thresholds,
)

REGIME_LABELS = {
    NORMAL: "штатная работа",
    MANEUVER: "манёвр мощности",
    WEATHER: "погодная нагрузка",
    SENSOR: "отказ датчиков",
    CAVITATION: "кавитация или асимметрия петель",
    CRISIS: "предаварийный режим",
}
OBSERVATIONS = {
    "current_dnbr_below_limit": "Текущий DNBR ниже предаварийного порога симулятора.",
    "loop_asymmetry_or_pump_vibration": "Выявлено отклонение в параметрах циркуляции первого контура.",
    "sensor_status_or_balance": "Выявлена недостоверность показаний датчиков.",
    "weather_index_or_air_temperature": "Погода повышает нагрузку на систему охлаждения.",
    "dispatch_gap_or_xenon": "Телеметрия показывает признаки изменения нагрузки энергоблока.",
    "normal": "По телеметрии определён штатный режим.",
}
MODEL_LABELS = {
    "model_steady_core": "стационарная модель",
    "model_load_maneuver": "модель манёвра мощности",
    "model_weather_condenser": "модель конденсатора",
}
CHANNEL_LABELS = {"pressure_primary": "давления первого контура", "pg_level": "уровня парогенератора"}
SENSOR_FAULT_LABELS = {"drift": "Дрейф", "freeze": "Залипание", "missing": "Пропуск",
                       "server_fault": "Сигнал отказа"}


@dataclass(frozen=True)
class Explanation:
    step: int
    event_id: int
    reason_id: str
    observed: str
    model_reason: str
    forecast_note: str | None
    historical_evidence: dict
    wants_ornith: bool
    details: dict | None = None

    def context(self):
        payload = {
            "step": self.step,
            "reason_id": self.reason_id,
            "observed": self.observed,
            "model_reason": self.model_reason,
            "forecast_note": self.forecast_note,
        }
        if self.details is not None:
            payload["details"] = self.details["ornith_context"]
        return payload

    def local_view(self):
        return {
            **self.context(),
            "event_id": self.event_id,
            "text": self.local_text(),
            "historical_evidence": self.historical_evidence,
            "ornith_candidate": self.wants_ornith,
        }

    def local_text(self):
        parts = (self.observed, self.model_reason, self.forecast_note)
        return " ".join(part for part in parts if part)


def forecast_note(values):
    if values["dnbr_10m"] < CRITICAL_DNBR:
        return "По прогнозу DNBR ниже предаварийного порога симулятора."
    if values["dnbr_10m"] < WARNING_DNBR:
        return "По прогнозу DNBR в диапазоне предупреждения."
    if values["condenser_vacuum_10m"] > NORMAL_VACUUM_LIMIT_KPA:
        return "По прогнозу показатель вакуума вне нормального диапазона."
    return None


def detail_number(value, unit="", places=2):
    if value is None:
        return "нет показания"
    result = f"{value:.{places}f}".replace(".", ",")
    return f"{result} {unit}".strip()


EXPLAINED_MEASUREMENTS = {
    "loop_asymmetry_c": ("Разброс температур по петлям", "°C"),
    "mcp_vibration_mm_s": ("Вибрация ГЦН", "мм/с"),
    "weather_load_index": ("Индекс метеонагрузки", ""),
    "ambient_temp_c": ("Температура воздуха", "°C"),
    "grid_load_delta_mw": ("Отклонение мощности от задания", "МВт"),
    "xenon_osc_index": ("Модуль ксенонового индекса", ""),
}
SENSOR_MEASUREMENTS = {
    "pressure_primary": ("Давление первого контура", "МПа", 3),
    "pg_level": ("Уровень парогенератора", "мм", 1),
}


def expand_explanation(snapshot, explanation):
    signals = []
    observations = []
    for regime in (CAVITATION, WEATHER, MANEUVER):
        if regime not in snapshot.flags:
            continue
        for field, value, limit in triggered_thresholds(snapshot.features, regime):
            title, unit = EXPLAINED_MEASUREMENTS[field]
            signals.append(f"{title} {detail_number(value, unit)} при пороге {detail_number(limit, unit)}.")
            observations.append(f"{title} достиг порогового значения.")

    assessment = snapshot.assessment
    current_dnbr = assessment.get("current_dnbr")
    if current_dnbr is not None and current_dnbr < WARNING_DNBR:
        signals.append(f"Текущий DNBR {detail_number(current_dnbr, places=3)}.")
        observations.append("Текущий DNBR в диапазоне предупреждения или ниже.")
    vacuum = snapshot.features.get("condenser_vacuum_kpa")
    if vacuum is not None and vacuum > NORMAL_VACUUM_LIMIT_KPA:
        signals.append(f"Текущий вакуум {detail_number(vacuum, 'кПа')} при верхней границе "
                       f"{detail_number(NORMAL_VACUUM_LIMIT_KPA, 'кПа')}.")
        observations.append("Текущий показатель вакуума вышел за верхнюю границу нормы.")
    if assessment.get("secondary") == "warning":
        level = snapshot.sensors.get("pg_level", {})
        value = level.get("restored") if level.get("fault") else level.get("raw")
        signals.append(f"Уровень парогенератора {detail_number(value, 'мм', 1)} "
                       f"при допустимом отклонении ±{SECONDARY_LEVEL_LIMIT_MM} мм.")
        observations.append("Уровень парогенератора вышел за допустимый диапазон.")

    for channel, state in snapshot.sensors.items():
        if not state["fault"]:
            continue
        title, unit, places = SENSOR_MEASUREMENTS[channel]
        fault = SENSOR_FAULT_LABELS.get(state["fault"], "Недостоверный канал").lower()
        raw = detail_number(state["raw"], unit, places)
        restored = detail_number(state["restored"], unit, places)
        signals.append(f"{title} ({fault}). Физический датчик — {raw}, виртуальная оценка — {restored}.")
        if state["restored"] is None:
            comparison = "Виртуальная оценка для этого канала недоступна."
        elif state["raw"] is None:
            comparison = "Система рассчитала виртуальную оценку для пропущенного показания."
        else:
            direction = ("выше" if state["raw"] > state["restored"]
                         else "ниже" if state["raw"] < state["restored"] else "на уровне")
            comparison = f"Физическое показание {direction} виртуальной оценки."
        observations.append(f"{title} ({fault}). {comparison}")
    if SENSOR in snapshot.flags and not any(state["fault"] for state in snapshot.sensors.values()):
        text = "Есть признак недостоверности, конкретный канал по этому кадру не установлен."
        signals.append(text)
        observations.append(text)
    if snapshot.classifier_regime and snapshot.classifier_regime != snapshot.regime:
        text = (f"Классификатор распознал «{REGIME_LABELS[snapshot.classifier_regime]}». "
                f"С учётом признаков более высокого приоритета выбран «{REGIME_LABELS[snapshot.regime]}».")
        signals.append(text)
        observations.append(text)

    historical = explanation.historical_evidence
    score = historical.get("audit_score")
    count = historical.get("audit_rows")
    validation = None
    if score is not None and count:
        validation = f"Контрольная выборка — {count} кадров. Нормированная MAE — {detail_number(score, places=5)}."
    forecast = snapshot.forecast or {}
    output = [
        f"DNBR  {detail_number(forecast.get('dnbr_10m'), places=3)}",
        f"Температура  {detail_number(forecast.get('core_temp_out_10m'), '°C', 1)}",
        f"Вакуум  {detail_number(forecast.get('condenser_vacuum_10m'), 'кПа')}",
    ]
    return replace(explanation, details={
        "signals": signals, "validation": validation, "forecast": output,
        "ornith_context": {"signals": observations},
    })


class ExplanationBuilder:
    def __init__(self, routes):
        self.routes = routes
        self.current = None
        self.previous_regime = None
        self.transition = None
        self.event_id = 0
        self.wants_ornith = False

    def build(self, snapshot):
        if snapshot.error or not snapshot.forecast:
            if snapshot.error != "stale_or_duplicate_step":
                self.current = None
            return None

        regime = snapshot.regime
        model_id = snapshot.active_model_id
        reason_id = snapshot.flags.get(regime, "normal" if regime == NORMAL else "classifier_regime")
        restored = tuple(channel for channel, state in snapshot.sensors.items() if state["restored"] is not None)
        note = forecast_note(snapshot.forecast)
        previous_regime = self.previous_regime
        warnings = tuple(section for section in ("primary", "secondary", "turbine", "sensors")
                         if snapshot.assessment.get(section) in ("warning", "critical"))
        signature = regime, model_id, reason_id, restored, note, warnings
        if signature != self.current:
            self.event_id += 1
            self.current = signature
            if previous_regime is not None and previous_regime != regime:
                self.transition = previous_regime, regime
            else:
                self.transition = None
            self.wants_ornith = (
                previous_regime is not None or regime != NORMAL or note is not None or bool(warnings)
            )
        self.previous_regime = regime

        observed = OBSERVATIONS.get(reason_id, f"Классификатор определил режим «{REGIME_LABELS[regime]}».")
        if self.transition:
            before, after = self.transition
            observed = f"Режим сменился с «{REGIME_LABELS[before]}» на «{REGIME_LABELS[after]}». {observed}"
        if restored:
            names = " и ".join(CHANNEL_LABELS[channel] for channel in restored)
            observed += f" Восстановлены показания {names}."

        restored_route = "route:validated_after_sensor_restoration" in snapshot.route_reason
        route = self.routes[regime]
        if restored_route:
            route = route["with_virtual_sensor"]
        label = MODEL_LABELS.get(model_id, model_id)
        if model_id == route["primary"]:
            criterion = "после восстановления показаний" if restored_route else "для этого режима"
            model_reason = (f"Выбрана {label}. Она показала наименьшую ошибку {criterion} "
                            "на историческом участке выбора.")
        else:
            model_reason = f"Выбрана {label} как проверенная резервная модель."

        evidence = {
            "model_id": model_id,
            "metric": "normalized_mae",
            "selection_score": route.get("selection_scores", {}).get(model_id),
            "audit_score": route.get("audit_scores", {}).get(model_id),
            "audit_rows": route.get("audit_rows"),
            "after_sensor_restoration": restored_route,
        }
        return Explanation(snapshot.step, self.event_id, reason_id, observed, model_reason,
                           note, evidence, self.wants_ornith)
