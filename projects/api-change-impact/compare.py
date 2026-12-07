"""Правила совместимости OpenAPI для уже существующих потребителей."""

from collections import Counter
import json

from specs import AnalysisLimit, Catalog, consumers, mapping

TYPES = frozenset({"array", "boolean", "integer", "number", "null", "object", "string"})
COMPOSITION = {"allOf", "anyOf", "oneOf", "not", "$id", "$dynamicRef", "$schema", "if", "then", "else", "patternProperties"}
ANNOTATIONS = {"title", "description", "examples", "example", "deprecated", "externalDocs", "xml", "readOnly", "writeOnly"}
MODELED = {"$ref", "type", "nullable", "enum", "required", "properties", "items", "additionalProperties"}


def types(schema):
    raw = schema.get("type")
    if raw is None:
        return TYPES
    labels = raw if isinstance(raw, list) else [raw]
    if not labels or any(not isinstance(item, str) or item not in TYPES for item in labels):
        raise ValueError("Тип схемы выходит за поддерживаемые варианты.")
    domains = set(labels)
    if "number" in domains:
        domains.add("integer")
    if schema.get("nullable") is True:
        domains.add("null")
    return domains


def enum(schema):
    if "enum" not in schema:
        return None
    values = schema["enum"]
    if not isinstance(values, list) or not values:
        raise ValueError("Перечисление должно быть непустым массивом.")
    try:
        return {json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False) for value in values}
    except (TypeError, ValueError) as error:
        raise ValueError("В перечислении ожидаются значения JSON с конечными числами.") from error


def required(schema):
    result = schema.get("required", [])
    if not isinstance(result, list) or any(not isinstance(value, str) for value in result):
        raise ValueError("Список обязательных свойств должен содержать имена.")
    return set(result)


class Comparison:
    def __init__(self, old, new, registry):
        self.old = old
        self.new = new
        self.registry = registry
        self.changes = []
        self.visits = 0

    def add(self, operation, level, area, message, acceptance):
        if len(self.changes) >= 1800:
            raise AnalysisLimit("Слишком много изменений. Сравните меньшие части контракта.")
        self.changes.append({"method": operation[0], "path": operation[1], "level": level,
                             "area": area, "message": message, "acceptance": acceptance,
                             "consumers": sorted(self.registry.get(operation, ()), key=str.casefold)})

    def review(self, operation, area, message):
        self.add(operation, "review", area, message,
                 "Согласовать ожидаемое поведение с владельцем операции и проверить на примере потребителя.")

    def domain(self, operation, area, old, new, name, request):
        if old is None:
            removed, added = new is not None, False
        elif new is None:
            removed, added = False, True
        else:
            removed, added = bool(old - new), bool(new - old)
        if not (removed or added):
            return
        broken = removed if request else added
        text = f"Изменились допустимые {name}." if removed and added else (
            f"Сократился набор допустимых значений ({name})." if removed else f"Расширился набор допустимых значений ({name}).")
        if old is not None and new is not None:
            labels = []
            for label, values in (("убраны", old - new), ("добавлены", new - old)):
                if values:
                    sample = ", ".join(value[:100] for value in sorted(values)[:4])
                    labels.append(f"{label} {sample}" + ("…" if len(values) > 4 else ""))
            text = text.rstrip(".") + " · " + ", ".join(labels) + "."
        criterion = ("Проверить, что прежние запросы потребителя принимаются по новому контракту." if request else
                     "Проверить, что потребитель обрабатывает значения, разрешённые в новом ответе.")
        self.add(operation, "breaking" if broken else "compatible", area, text, criterion)

    def schema(self, operation, old, new, area, request, before=(), after=(), depth=0):
        self.visits += 1
        if self.visits > 12_000:
            raise AnalysisLimit("В контракте слишком много вложенных схем для одного отчёта.")
        if depth > 16:
            self.review(operation, area, "Достигнут предел глубины анализа схемы.")
            return
        try:
            left, before = self.old.resolve(old, before)
            right, after = self.new.resolve(new, after)
            if COMPOSITION & (left.keys() | right.keys()):
                self.review(operation, area, "Составные схемы и особые правила ссылок требуют ручной проверки.")
                return
            self.domain(operation, area, types(left), types(right), "типы", request)
            self.domain(operation, area, enum(left), enum(right), "enum", request)
            extras = (left.keys() | right.keys()) - MODELED - ANNOTATIONS
            if any(not key.startswith("x-") and left.get(key) != right.get(key) for key in extras):
                self.review(operation, area, "Изменились дополнительные ограничения схемы.")
            self.properties(operation, left, right, area, request, before, after, depth)

            if left.get("additionalProperties", True) != right.get("additionalProperties", True):
                self.review(operation, area, "Изменилось правило об остальных свойствах объекта.")
            if "items" in left or "items" in right:
                self.schema(operation, left.get("items", {}), right.get("items", {}), area + " · элементы массива",
                            request, before, after, depth + 1)
        except AnalysisLimit:
            raise
        except ValueError as error:
            self.review(operation, area, str(error))

    def properties(self, operation, left, right, area, request, before, after, depth):
        old = mapping(left.get("properties", {}), "Свойства схемы должны быть объектом.")
        new = mapping(right.get("properties", {}), "Свойства схемы должны быть объектом.")
        skip = "readOnly" if request else "writeOnly"
        old = {key: value for key, value in old.items() if not isinstance(value, dict) or value.get(skip) is not True}
        new = {key: value for key, value in new.items() if not isinstance(value, dict) or value.get(skip) is not True}
        old_required = required(left) - (set(left.get("properties", {})) - old.keys())
        new_required = required(right) - (set(right.get("properties", {})) - new.keys())
        for key in sorted(old.keys() | new.keys() | old_required | new_required):
            field = area + " · " + key
            if key not in new and key in old:
                level = "breaking" if request or key in old_required else "review"
                self.add(operation, level, field, "Поле удалено.",
                         "Проверить обработку запросов со старым полем." if request else "Проверить работу потребителя без этого поля.")
            elif key not in old and key in new:
                level = ("breaking" if key in new_required else "compatible") if request else (
                    "breaking" if left.get("additionalProperties") is False else "compatible")
                self.add(operation, level, field, "Поле добавлено.",
                         "Проверить запрос с новым полем и без него." if request else "Проверить разбор ответа с новым полем.")
            else:
                if (key in old_required) != (key in new_required):
                    now = key in new_required
                    self.add(operation, "breaking" if now == request else "compatible", field,
                             "Поле стало обязательным." if now else "Поле стало необязательным.",
                             "Проверить сценарий, в котором поле отсутствует.")
                if key in old and key in new:
                    self.schema(operation, old[key], new[key], field, request, before, after, depth + 1)

    def parameters(self, operation, left, right):
        old, new = self.old.parameters(*left), self.new.parameters(*right)
        for key in sorted(old.keys() | new.keys()):
            area = "Параметр · " + " / ".join(key)
            if key not in new:
                self.add(operation, "breaking", area, "Параметр удалён.", "Проверить потребителей, которые его передают.")
            elif key not in old:
                mandatory = new[key].get("required") is True or key[0] == "path"
                self.add(operation, "breaking" if mandatory else "compatible", area, "Параметр добавлен.",
                         "Проверить старый запрос и запрос с новым параметром.")
            else:
                a, b = old[key], new[key]
                if (a.get("required") is True) != (b.get("required") is True):
                    mandatory = b.get("required") is True
                    self.add(operation, "breaking" if mandatory else "compatible", area,
                             "Параметр стал обязательным." if mandatory else "Параметр стал необязательным.",
                             "Отправить запрос без параметра и сверить ожидаемый результат.")
                if any(a.get(key) != b.get(key) for key in ("style", "explode", "content", "allowReserved")):
                    self.review(operation, area, "Изменился формат передачи параметра.")
                self.schema(operation, a.get("schema", {}), b.get("schema", {}), area, True)

    def content(self, operation, left, right, area, request):
        a = mapping(left.get("content", {}), "Форматы содержимого должны быть объектом.")
        b = mapping(right.get("content", {}), "Форматы содержимого должны быть объектом.")
        for media in sorted(a.keys() | b.keys()):
            key = area + " · " + media
            if media not in b:
                self.add(operation, "breaking", key, "Формат удалён.", "Проверить согласование формата у потребителя.")
            elif media not in a:
                self.add(operation, "compatible" if request else "review", key, "Формат добавлен.",
                         "Проверить, какой формат получает или отправляет потребитель.")
            else:
                left_media = mapping(a[media], "Описание формата должно быть объектом.")
                right_media = mapping(b[media], "Описание формата должно быть объектом.")
                if left_media.get("encoding") != right_media.get("encoding"):
                    self.review(operation, key, "Изменились правила кодирования содержимого.")
                self.schema(operation, left_media.get("schema", {}), right_media.get("schema", {}), key, request)

    def body(self, operation, left, right):
        a = left.get("requestBody")
        b = right.get("requestBody")
        area = "Тело запроса"
        if a is None and b is None:
            return
        old, _ = self.old.resolve(a) if a is not None else ({}, ())
        new, _ = self.new.resolve(b) if b is not None else ({}, ())
        if a is not None and b is None:
            self.add(operation, "breaking", area, "Тело запроса удалено.", "Проверить, как передать прежние данные.")
            return
        if a is None:
            self.add(operation, "breaking" if new.get("required") is True else "compatible", area, "Тело запроса добавлено.",
                     "Проверить работу клиента с прежним запросом.")
            return
        if (old.get("required") is True) != (new.get("required") is True):
            mandatory = new.get("required") is True
            self.add(operation, "breaking" if mandatory else "compatible", area,
                     "Тело стало обязательным." if mandatory else "Тело стало необязательным.",
                     "Проверить отправку запроса без тела.")
        self.content(operation, old, new, area, True)

    def responses(self, operation, left, right):
        old = mapping(left.get("responses", {}), "Ответы операции должны быть объектом.")
        new = mapping(right.get("responses", {}), "Ответы операции должны быть объектом.")
        for code in sorted(old.keys() | new.keys()):
            area = "Ответ " + code
            if code not in new:
                self.add(operation, "breaking" if code.startswith("2") else "review", area, "Код ответа удалён.",
                         "Проверить ветку обработки этого статуса у потребителя.")
            elif code not in old:
                self.review(operation, area, "Добавлен код ответа, который потребитель мог не учитывать.")
            else:
                try:
                    a, _ = self.old.resolve(old[code])
                    b, _ = self.new.resolve(new[code])
                    if a.get("headers") != b.get("headers"):
                        self.review(operation, area, "Изменилось описание заголовков ответа.")
                    self.content(operation, a, b, area, False)
                except AnalysisLimit:
                    raise
                except ValueError as error:
                    self.review(operation, area, str(error))

    def run(self):
        old, new = self.old.endpoints, self.new.endpoints
        for key in sorted(old.keys() | new.keys()):
            if key not in new:
                self.add(key, "breaking", "Операция", "Операция удалена.", "Согласовать замену и проверить миграцию каждого потребителя.")
            elif key not in old:
                self.add(key, "compatible", "Операция", "Операция добавлена.", "Проверить новый сценарий и отсутствие изменений для существующих операций.")
            else:
                left, right = old[key][1], new[key][1]
                for label in ("operationId", "security", "servers", "callbacks"):
                    a = left.get(label, self.old.root.get(label) if label in {"security", "servers"} else None)
                    b = right.get(label, self.new.root.get(label) if label in {"security", "servers"} else None)
                    if a != b:
                        self.review(key, "Операция", f"Изменилось описание {label}.")
                tasks = [
                    ("Параметры", self.parameters, old[key], new[key]),
                    ("Тело запроса", self.body, left, right),
                    ("Ответы", self.responses, left, right),
                ]
                for area, task, a, b in tasks:
                    try:
                        task(key, a, b)
                    except AnalysisLimit:
                        raise
                    except ValueError as error:
                        self.review(key, area, str(error))
        return {
            "versions": [self.old.version, self.new.version], "operations": [len(old), len(new)],
            "changes": self.changes, "counts": dict(Counter(change["level"] for change in self.changes)),
            "unmatched": [{"method": method, "path": path, "consumers": sorted(self.registry[method, path])}
                          for method, path in sorted(self.registry.keys() - old.keys() - new.keys())],
        }


def compare(old, new, registry):
    versions = []
    for label, source in (("Исходное описание", old), ("Новое описание", new)):
        try:
            versions.append(Catalog(source))
        except ValueError as error:
            raise ValueError(f"{label} · {error}") from error
    return Comparison(*versions, consumers(registry)).run()
