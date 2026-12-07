"""Чтение локальных описаний OpenAPI и сопоставление потребителей."""

import csv
import json
import re
from collections import defaultdict
from io import StringIO
from urllib.parse import unquote

import yaml

METHODS = frozenset({"delete", "get", "head", "options", "patch", "post", "put", "trace"})
OPERATIONS_LIMIT = 400


class AnalysisLimit(ValueError):
    """Файл превышает лимит сложности локального анализа."""


def mapping(value, message):
    if not isinstance(value, dict):
        raise ValueError(message)
    return value


def unique_map(pairs):
    result = {}
    for key, value in pairs:
        if type(key) is int:
            key = str(key)
        if not isinstance(key, str):
            raise ValueError("Ключ объекта должен быть строкой.")
        if key in result:
            raise ValueError("Повторяющийся ключ в описании.")
        result[key] = value
    return result


class OpenApiYaml(yaml.SafeLoader):
    yaml_implicit_resolvers = {
        first: [(tag, pattern) for tag, pattern in rules
                if tag not in {"tag:yaml.org,2002:bool", "tag:yaml.org,2002:timestamp"}]
        for first, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise ValueError("Замените YAML-псевдонимы явными значениями или внутренними ссылками OpenAPI.")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        if not isinstance(node, yaml.MappingNode):
            raise ValueError("В YAML ожидался объект.")
        return unique_map(self.construct_pairs(node, deep=deep))


OpenApiYaml.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|false)$", re.I),
                                  list("tTfF"))


def bad_number(_):
    raise ValueError("Числа должны быть конечными.")


class Catalog:
    def __init__(self, source):
        data = source.lstrip("\ufeff").strip()
        try:
            if data.startswith("{"):
                self.root = json.loads(data, object_pairs_hook=unique_map, parse_constant=bad_number)
            else:
                self.root = yaml.load(data, Loader=OpenApiYaml)
        except (json.JSONDecodeError, yaml.YAMLError, RecursionError) as error:
            raise ValueError("Описание не читается. Проверьте синтаксис JSON или YAML.") from error
        mapping(self.root, "Корень описания OpenAPI должен быть объектом.")
        version = self.root.get("openapi")
        if not isinstance(version, str) or not re.fullmatch(r"3\.[01]\.\d+", version):
            raise ValueError("Поддерживаются описания OpenAPI 3.0 и 3.1.")
        self.version = version
        self.endpoints = self.operations()

    def resolve(self, value, links=()):
        value = mapping(value, "Ожидался объект OpenAPI.")
        while "$ref" in value:
            link = value["$ref"]
            if not isinstance(link, str) or not link.startswith("#/"):
                raise ValueError("Внешняя ссылка требует ручной проверки.")
            if set(value) - {"$ref", "description", "summary"}:
                raise ValueError("Ссылка с дополнительными ограничениями требует ручной проверки.")
            if link in links:
                raise ValueError("Обнаружена циклическая внутренняя ссылка.")
            links = (*links, link)
            if len(links) > 24:
                raise ValueError("Слишком длинная цепочка внутренних ссылок.")
            value = self.root
            for part in unquote(link[2:]).split("/"):
                key = part.replace("~1", "/").replace("~0", "~")
                value = mapping(value, "Ссылка указывает за пределы объекта.")
                if key not in value:
                    raise ValueError("Внутренняя ссылка не найдена в описании.")
                value = value[key]
            value = mapping(value, "Ссылка должна указывать на объект OpenAPI.")
        return value, links

    def operations(self):
        paths = mapping(self.root.get("paths"), "Добавьте объект paths с операциями API.")
        result = {}
        for path, raw in paths.items():
            if path.startswith("x-"):
                continue
            if not path.startswith("/") or len(path) > 300 or any(char.isspace() for char in path):
                raise ValueError("Пути должны начинаться с / и не содержать пробелы.")
            endpoint, _ = self.resolve(raw)
            for method in sorted(METHODS & endpoint.keys()):
                operation = mapping(endpoint[method], "Описание операции должно быть объектом.")
                result[(method.upper(), path)] = (endpoint, operation)
                if len(result) > OPERATIONS_LIMIT:
                    raise AnalysisLimit("В одном описании поддерживается до 400 операций.")
        return result

    def parameters(self, endpoint, operation):
        values = {}
        for level in (endpoint, operation):
            params = level.get("parameters", [])
            if not isinstance(params, list):
                raise ValueError("Параметры операции должны быть списком.")
            current = {}
            for raw in params:
                param, _ = self.resolve(raw)
                where, name = param.get("in"), param.get("name")
                if where not in ("path", "query", "header", "cookie") or not isinstance(name, str) or not name:
                    raise ValueError("Параметру нужны имя и расположение.")
                key = (where, name.lower() if where == "header" else name)
                if key in current:
                    raise ValueError("В операции повторяется один и тот же параметр.")
                current[key] = param
            values.update(current)
        return values


def consumers(source):
    index = defaultdict(set)
    if not source.strip():
        return index
    reader = csv.DictReader(StringIO(source.lstrip("\ufeff"), newline=""), strict=True)
    try:
        if reader.fieldnames != ["method", "path", "consumer"]:
            raise ValueError("В справочнике потребителей нужны столбцы method,path,consumer.")
        for raw in reader:
            if reader.line_num > 3001:
                raise AnalysisLimit("Справочник потребителей должен содержать до 3000 строк.")
            if None in raw or any(value is None for value in raw.values()):
                raise ValueError(f"В строке {reader.line_num} ожидаются три поля.")
            method, path, consumer = (raw[name].strip() for name in reader.fieldnames)
            if (method.lower() not in METHODS or not path.startswith("/") or len(path) > 300
                    or any(char.isspace() for char in path)
                    or not 1 <= len(consumer) <= 100 or any(ord(char) < 32 for char in consumer)):
                raise ValueError(f"Проверьте метод, путь и имя потребителя в строке {reader.line_num}.")
            index[method.upper(), path].add(consumer)
    except csv.Error as error:
        raise ValueError(f"Проверьте CSV рядом со строкой {reader.line_num}.") from error
    return index
