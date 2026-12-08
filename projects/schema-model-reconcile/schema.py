"""Чтение согласованной модели и снимка PostgreSQL."""
from dataclasses import dataclass, field
import json
import re

from pglast import ast, enums, parse_sql
from pglast.parser import ParseError
from pglast.stream import RawStream


IDENTIFIER = re.compile(r'(?:[A-Za-z_\u0080-\uffff][\w$\u0080-\uffff]*|"(?:[^"\x00-\x1f]|"")+")')
TYPE_TEXT = re.compile(r'[\w\s.,()"\[\]+-]{1,160}')
KNOWN_TYPES = set("""int2 int4 int8 smallint integer bigint numeric decimal float4 float8 real
bool boolean money text varchar bpchar char name bytea date time timetz timestamp timestamptz
interval uuid inet cidr macaddr macaddr8 json jsonb xml bit varbit oid""".split())


@dataclass(frozen=True, order=True)
class ForeignKey:
    columns: tuple
    table: tuple
    references: tuple


@dataclass
class Table:
    columns: dict = field(default_factory=dict)
    primary: tuple = ()
    unique: set = field(default_factory=set)
    foreign: set = field(default_factory=set)

    def effective(self, column):
        kind, nullable = self.columns[column]
        return kind, nullable and column not in self.primary


def display(parts):
    return ".".join(part if re.fullmatch(r"[a-z_][a-z0-9_$]*", part)
                    else '"' + part.replace('"', '""') + '"' for part in parts)


def identifier(value, size=1, default="public"):
    if not isinstance(value, str):
        raise ValueError("Имя объекта должно быть строкой.")
    parts, end = [], 0
    for match in IDENTIFIER.finditer(value.strip()):
        raw = match.group()
        gap = value.strip()[end:match.start()].strip()
        if gap != ("." if parts else ""):
            raise ValueError(f"Недопустимое имя объекта: {value}.")
        name = raw[1:-1].replace('""', '"') if raw.startswith('"') else raw.translate(str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"))
        if len(name.encode("utf-8")) > 63:
            raise ValueError(f"Имя длиннее 63 байт: {value}.")
        parts.append(name)
        end = match.end()
    if not parts or len(parts) > size or value.strip()[end:]:
        raise ValueError(f"Недопустимое имя объекта: {value}.")
    if size == 2 and len(parts) == 1:
        parts.insert(0, default)
    return tuple(parts)


def parse_type(node):
    names = [name.sval for name in node.names]
    if (node.setof or node.pct_type or names[-1] not in KNOWN_TYPES
            or len(names) > 2 or (len(names) == 2 and names[0] != "pg_catalog")):
        raise ValueError("Тип требует ручной проверки.")
    # PostgreSQL хранит один тип массива независимо от объявленных границ.
    normalized = ast.TypeName(**{key: getattr(node, key) for key in node
                                if key not in {"arrayBounds", "location"}})
    aliases = {"int2": "smallint", "int4": "integer", "int8": "bigint", "bool": "boolean",
               "float4": "real", "float8": "double precision", "bpchar": "character"}
    base = aliases.get(names[-1], names[-1])
    if base == "interval":
        kind = re.sub(r"\s+", " ", RawStream()(normalized))
    else:
        modifiers = ", ".join(RawStream()(item) for item in (node.typmods or ()))
        kind = f"{base}({modifiers})" if modifiers else base
    return kind + ("[]" if node.arrayBounds else "")

def model_type(value):
    if not isinstance(value, str) or not TYPE_TEXT.fullmatch(value):
        raise ValueError("В поле type ожидается один тип PostgreSQL.")
    try:
        # Используется тот же синтаксический разбор для обеих сторон.
        statements = parse_sql(f"CREATE TABLE probe (value {value})")
        table = statements[0].stmt
        column, = table.tableElts
        if len(statements) != 1 or not isinstance(column, ast.ColumnDef) or column.constraints or column.collClause:
            raise ValueError()
        if table.inhRelations or table.partspec or table.options or table.tablespacename or table.accessMethod:
            raise ValueError()
        return parse_type(column.typeName)
    except (ParseError, TypeError, AttributeError, IndexError, ValueError) as error:
        raise ValueError(f"Укажите поддерживаемый тип PostgreSQL: {value}.") from error


def fields(node, required, optional=()):
    if not isinstance(node, dict) or set(required) - node.keys() or node.keys() - set(required) - set(optional):
        raise ValueError("Проверьте поля модели по примеру JSON. Обязательные поля: " + ", ".join(required) + ".")
    return node


def array(value):
    if not isinstance(value, list):
        raise ValueError("В модели ожидается массив.")
    return value


def no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"В JSON повторяется ключ: {key}.")
        result[key] = value
    return result


def key(value):
    columns = tuple(identifier(item)[0] for item in array(value))
    if not columns or len(columns) != len(set(columns)):
        raise ValueError("Ключ должен состоять из уникальных имён столбцов.")
    return columns


def read_model(raw):
    try:
        payload = json.loads(raw, object_pairs_hook=no_duplicates)
    except (json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Модель должна содержать корректный JSON.") from error
    tables = {}
    for definition in array(fields(payload, ("tables",))["tables"]):
        fields(definition, ("name", "columns"), ("primary_key", "unique", "foreign_keys"))
        name = identifier(definition["name"], 2)
        if name in tables:
            raise ValueError(f"Таблица {display(name)} описана дважды.")
        if not isinstance(definition["columns"], dict) or not definition["columns"]:
            raise ValueError(f"В таблице {display(name)} нужен хотя бы один столбец.")
        table = Table()
        for raw_column, column in definition["columns"].items():
            fields(column, ("type", "nullable"))
            normalized, = identifier(raw_column)
            if normalized in table.columns or type(column["nullable"]) is not bool:
                raise ValueError(f"Для {raw_column} проверьте уникальность имени и значение nullable.")
            table.columns[normalized] = (model_type(column["type"]), column["nullable"])
        if "primary_key" in definition:
            table.primary = key(definition["primary_key"])
            if any(col in table.columns and table.columns[col][1] for col in table.primary):
                raise ValueError(f"Столбцы первичного ключа {display(name)} должны иметь nullable: false.")
        table.unique = {key(value) for value in array(definition.get("unique", []))}
        for relation in array(definition.get("foreign_keys", [])):
            fields(relation, ("columns", "table", "references"))
            relation = ForeignKey(key(relation["columns"]), identifier(relation["table"], 2),
                                  key(relation["references"]))
            if relation in table.foreign:
                raise ValueError(f"Связь в таблице {display(name)} указана дважды.")
            table.foreign.add(relation)
        tables[name] = table
    if not tables:
        raise ValueError("Добавьте хотя бы одну таблицу в модель.")
    error = next(catalog_errors(tables), None)
    if error:
        raise ValueError("Ошибка модели. " + error)
    return tables


def catalog_errors(tables):
    for name, table in tables.items():
        for group in [table.primary, *sorted(table.unique), *(rel.columns for rel in sorted(table.foreign))]:
            if len(group) != len(set(group)) or any(col not in table.columns for col in group):
                yield f"Ключ таблицы {display(name)} содержит отсутствующий или повторяющийся столбец."
        for rel in sorted(table.foreign):
            target = tables.get(rel.table)
            if (not target or len(rel.references) != len(rel.columns)
                    or len(rel.references) != len(set(rel.references))
                    or not any(set(rel.references) == set(group)
                               for group in {target.primary, *target.unique})):
                yield f"Связь {display(name)} → {display(rel.table)} не указывает на известный уникальный ключ."


def names(nodes):
    return tuple(node.sval for node in (nodes or ()))


def relation_name(node):
    return node.schemaname or "public", node.relname


def add_constraint(table, constraint, notes, context, column=None):
    kind = constraint.contype
    C = enums.ConstrType
    if kind == C.CONSTR_NOTNULL:
        identifiers = (column,) if column else names(constraint.keys)
        for label in identifiers:
            if label in table.columns:
                value, _ = table.columns[label]
                table.columns[label] = value, False
            else:
                notes.append(context + " — NOT NULL для отсутствующего столбца.")
        if not identifiers:
            notes.append(context + " — нет имени столбца в NOT NULL.")
        if not constraint.is_enforced or constraint.skip_validation or constraint.is_no_inherit:
            notes.append(context + " — дополнительные условия NOT NULL требуют проверки.")
    elif kind in {C.CONSTR_PRIMARY, C.CONSTR_UNIQUE}:
        group = (column,) if column else names(constraint.keys)
        if not group or constraint.indexname or constraint.without_overlaps:
            notes.append(context + " — расширенная форма ключа.")
        elif kind == C.CONSTR_PRIMARY:
            if table.primary:
                notes.append(context + " — повторное объявление первичного ключа.")
            table.primary = group
        else:
            table.unique.add(group)
        if constraint.nulls_not_distinct or constraint.deferrable:
            notes.append(context + " — дополнительные условия ключа требуют проверки.")
    elif kind == C.CONSTR_FOREIGN:
        source = (column,) if column else names(constraint.fk_attrs)
        table.foreign.add(ForeignKey(source, relation_name(constraint.pktable), names(constraint.pk_attrs)))
        if (constraint.skip_validation or not constraint.is_enforced or constraint.deferrable
                or constraint.fk_del_action != "a" or constraint.fk_upd_action != "a"
                or constraint.fk_matchtype != "s" or constraint.fk_with_period or constraint.pk_with_period):
            notes.append(context + " — дополнительные условия внешнего ключа требуют проверки.")
    elif kind != C.CONSTR_NULL:
        notes.append(context + f" — свойство {kind.name.removeprefix('CONSTR_')} требует проверки.")


def create_table(statement, tables, notes, context):
    name = relation_name(statement.relation)
    if name in tables:
        notes.append(context + " — повторное объявление таблицы.")
        return
    table = tables[name] = Table()
    if (statement.inhRelations or statement.partbound or statement.partspec or statement.ofTypename
            or statement.relation.relpersistence != "p" or statement.if_not_exists):
        notes.append(context + " — наследование, секционирование или условное создание.")
    columns, constraints = [], []
    for element in statement.tableElts or ():
        if isinstance(element, ast.ColumnDef):
            columns.append(element)
        elif isinstance(element, ast.Constraint):
            constraints.append(element)
        else:
            notes.append(context + " — часть определения таблицы требует проверки.")
    for column in columns:
        if column.colname in table.columns:
            notes.append(context + " — столбец объявлен повторно.")
        try:
            kind = parse_type(column.typeName)
        except (ValueError, AttributeError, IndexError):
            kind = "Не определён"
            notes.append(context + " — тип столбца " + display((column.colname,)) + " требует проверки.")
        table.columns[column.colname] = kind, not column.is_not_null
        if column.collClause:
            notes.append(context + " — правило сортировки столбца требует проверки.")
    for column in columns:
        for constraint in column.constraints or ():
            add_constraint(table, constraint, notes, context, column.colname)
    for constraint in constraints:
        add_constraint(table, constraint, notes, context)


def alter_table(statement, tables, notes, context):
    table = tables.get(relation_name(statement.relation))
    if not table or statement.missing_ok:
        notes.append(context + " — условное изменение или неизвестная таблица.")
        return
    for command in statement.cmds:
        if command.subtype == enums.AlterTableType.AT_AddConstraint and isinstance(command.def_, ast.Constraint):
            add_constraint(table, command.def_, notes, context)
        else:
            kind = command.subtype.name.removeprefix("AT_")
            notes.append(context + f" — ALTER TABLE {kind} требует проверки.")


def read_sql(raw):
    try:
        statements = parse_sql(raw)
    except ParseError as error:
        position = error.args[1] if len(error.args) > 1 else None
        location = f" в строке {raw.count(chr(10), 0, position) + 1}" if isinstance(position, int) and position >= 0 else ""
        raise ValueError(f"SQL содержит синтаксическую ошибку{location}.") from error
    if not statements:
        raise ValueError("Добавьте SQL-описание схемы.")
    tables, notes = {}, []
    for index, record in enumerate(statements, 1):
        statement = record.stmt
        context = f"SQL-команда №{index}"
        if isinstance(statement, ast.CreateStmt):
            create_table(statement, tables, notes, context)
        elif isinstance(statement, ast.AlterTableStmt):
            alter_table(statement, tables, notes, context)
        elif isinstance(statement, ast.CreateSchemaStmt) and not statement.schemaElts:
            continue
        else:
            notes.append(context + f" — {type(statement).__name__} выходит за рамки сравнения.")
    for table in tables.values():
        for rel in sorted(table.foreign):
            if not rel.references and rel.table in tables and tables[rel.table].primary:
                table.foreign.remove(rel)
                table.foreign.add(ForeignKey(rel.columns, rel.table, tables[rel.table].primary))
    return tables, list(dict.fromkeys([*notes, *catalog_errors(tables)]))
