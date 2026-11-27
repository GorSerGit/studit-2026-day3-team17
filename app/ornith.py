import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from functools import partial

from .simulator import request_json_on_interface

BASE_URL = "http://94.29.36.30:8066/v1"
MODEL_ID = "Ornith-1.5-9B"
RESPONSE_TIMEOUT = 60
SYSTEM_PROMPT = (
    "Кратко поясни данные учебного симулятора по-русски. Объедини observed, model_reason "
    "и forecast_note в 1–2 предложения. Пропусти forecast_note, если он null. "
    "Используй только переданные факты, без новых чисел и рекомендаций. "
    'Верни один JSON-объект без Markdown: {"step":0,"reason_id":"код","text":"пояснение"}. '
    "Скопируй step и reason_id из входа. Каждое поле укажи ровно один раз."
)


DETAIL_PROMPT = (
    "Поясни конкретный кадр учебного симулятора по-русски. Одним абзацем напиши, "
    "что изменилось, чем это подтверждают данные из details, почему выбрана модель "
    "и что важно в прогнозе, если есть forecast_note. Достаточно 3–4 коротких предложений. "
    "Цифры уже показаны оператору рядом, поэтому не повторяй их и не добавляй новых фактов. "
    "Управляющие команды не предлагай. "
    'Верни один JSON без Markdown: {"step":0,"reason_id":"код","text":"пояснение"}. '
    "Скопируй step и reason_id, каждое поле укажи один раз."
)
MAX_BRIEF_TEXT = 350
MAX_DETAIL_TEXT = 850


def ask_ornith(key, context, timeout=RESPONSE_TIMEOUT, interface_index=None, detailed=False):
    payload = {
        "model": MODEL_ID,
        "temperature": 0,
        "max_tokens": 320 if detailed else 160,
        "messages": [
            {"role": "system", "content": DETAIL_PROMPT if detailed else SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False, allow_nan=False,
                                                  separators=(",", ":"))},
        ],
    }
    url = BASE_URL + "/chat/completions"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    if interface_index is None:
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(request, timeout=timeout) as response:
            envelope = json.load(response)
    else:
        envelope = request_json_on_interface(url, "POST", data, headers, timeout, interface_index)
    try:
        answer = envelope["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("Ornith returned an invalid response.") from exc
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("Ornith returned an empty answer.")
    return answer


def unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Ornith returned duplicate JSON fields.")
    return result


def validate_answer(raw, context, max_chars=MAX_BRIEF_TEXT):
    raw_limit = 1024 if max_chars == MAX_BRIEF_TEXT else max_chars * 6 + 256
    if not isinstance(raw, str) or len(raw) > raw_limit:
        raise ValueError("Ornith returned an invalid response length.")
    answer = json.loads(raw, object_pairs_hook=unique_keys)
    if not isinstance(answer, dict) or set(answer) != {"step", "reason_id", "text"}:
        raise ValueError("Ornith returned unexpected JSON fields.")
    if type(answer["step"]) is not int or answer["step"] != context["step"]:
        raise ValueError("Ornith returned an unexpected step.")
    if answer["reason_id"] != context["reason_id"]:
        raise ValueError("Ornith returned an unexpected reason ID.")
    text = answer["text"].strip() if isinstance(answer["text"], str) else ""
    if not 0 < len(text) <= max_chars:
        raise ValueError("Ornith returned an invalid explanation text length.")
    if max_chars > MAX_BRIEF_TEXT:
        text = " ".join(text.split())
    has_russian = any("а" <= char.lower() <= "я" or char in "ёЁ" for char in text)
    has_invalid_chars = any(char.isdigit() or not char.isprintable() or char in "<>`" for char in text)
    if not has_russian or has_invalid_chars:
        raise ValueError("Ornith returned unexpected explanation text.")
    return text


class OrnithWorker:
    def __init__(self, api_key, explain=ask_ornith, interface_index=None, detailed=False):
        self.api_key = api_key
        options = {}
        if interface_index is not None:
            options["interface_index"] = interface_index
        if detailed:
            options["detailed"] = True
        self.explain = partial(explain, **options) if options else explain
        self.detailed = detailed
        self.max_chars = MAX_DETAIL_TEXT if detailed else MAX_BRIEF_TEXT
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ornith")
        self.pending = None
        self.queued = None
        self.current_event = None

    def start_queued(self):
        if self.pending is None and self.queued is not None:
            explanation = self.queued
            self.queued = None
            future = self.executor.submit(self.explain, self.api_key, explanation.context())
            self.pending = explanation, future

    def request_key(self, explanation):
        if explanation is None:
            return None
        if self.detailed:
            return explanation.event_id, explanation.step
        return explanation.event_id

    def offer(self, explanation):
        key = self.request_key(explanation)
        if key == self.current_event:
            return
        self.current_event = key
        if self.pending and key == self.request_key(self.pending[0]):
            self.queued = None
        else:
            self.queued = explanation if explanation and explanation.wants_ornith else None
        self.start_queued()

    def poll(self):
        if self.pending is None or not self.pending[1].done():
            return None
        explanation, future = self.pending
        self.pending = None
        identity = {
            "step": explanation.step,
            "event_id": explanation.event_id,
            "reason_id": explanation.reason_id,
        }
        if self.request_key(explanation) != self.current_event:
            message = dict(event="ornith_discarded", **identity)
        else:
            try:
                text = validate_answer(future.result(), explanation.context(), self.max_chars)
            except Exception as exc:
                message = dict(event="ornith_error", **identity, error=type(exc).__name__,
                               http_code=getattr(exc, "code", None))
            else:
                message = dict(event="ornith_explanation", **identity, text=text)
        self.start_queued()
        return message

    def close(self, wait=True):
        self.queued = None
        self.executor.shutdown(wait=wait, cancel_futures=not wait)
        return self.poll() if wait else None
