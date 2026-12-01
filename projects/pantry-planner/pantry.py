from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
import sqlite3


UNITS = {"g", "ml", "pcs"}
MAX_AMOUNT = 1_000_000


class Invalid(ValueError):
    pass


class Conflict(ValueError):
    pass


def text(value, label, limit=80):
    if not isinstance(value, str) or not 1 <= len(cleaned := " ".join(value.split())) <= limit:
        raise Invalid(f"{label}. Введите от 1 до {limit} символов.")
    return cleaned


def integer(value, label, ceiling=MAX_AMOUNT):
    if type(value) is not int or not 1 <= value <= ceiling:
        raise Invalid(f"{label}. Укажите целое число от 1 до {ceiling}.")
    return value


def calendar_date(value, label, optional=False):
    if optional and value in ("", None):
        return None
    try:
        if isinstance(value, str) and len(value) == 10:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value:
                return value
    except ValueError:
        pass
    raise Invalid(f"{label}. Выберите дату в календаре.")


SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    normalized TEXT NOT NULL UNIQUE,
    unit TEXT NOT NULL CHECK(unit IN ('g', 'ml', 'pcs'))
);
CREATE TABLE IF NOT EXISTS lots (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    qty INTEGER NOT NULL CHECK(qty >= 0),
    expires TEXT
);
CREATE TABLE IF NOT EXISTS meals (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    day TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'planned' CHECK(status IN ('planned','cooked','cancelled')),
    cooked_on TEXT
);
CREATE TABLE IF NOT EXISTS ingredients (
    meal_id INTEGER NOT NULL REFERENCES meals(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    qty INTEGER NOT NULL CHECK(qty > 0),
    PRIMARY KEY (meal_id, product_id)
);
CREATE TABLE IF NOT EXISTS usage (
    meal_id INTEGER NOT NULL REFERENCES meals(id),
    lot_id INTEGER NOT NULL REFERENCES lots(id),
    qty INTEGER NOT NULL CHECK(qty > 0),
    PRIMARY KEY (meal_id, lot_id)
);
"""


@contextmanager
def database(path, write=False):
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with database(path) as connection:
        connection.executescript(SCHEMA)


def add_lot(connection, payload):
    name = text(payload.get("name"), "Название продукта")
    unit = payload.get("unit")
    if not isinstance(unit, str) or unit not in UNITS:
        raise Invalid("Выберите единицу измерения.")
    raw_qty = payload.get("qty")
    qty = 0 if type(raw_qty) is int and raw_qty == 0 else integer(raw_qty, "Количество")
    expires = calendar_date(payload.get("expires"), "Дата на упаковке", optional=True)
    product = connection.execute("SELECT id, unit FROM products WHERE normalized = ?",
                                 (name.casefold(),)).fetchone()
    if product is None:
        product_id = connection.execute("INSERT INTO products(name, normalized, unit) VALUES (?,?,?)",
                                        (name, name.casefold(), unit)).lastrowid
    elif product["unit"] != unit:
        raise Invalid("Продукт уже есть в другой единице измерения.")
    else:
        product_id = product["id"]
    if qty == 0:
        return None
    return connection.execute("INSERT INTO lots(product_id, qty, expires) VALUES (?,?,?)",
                              (product_id, qty, expires)).lastrowid


def add_meal(connection, payload, today):
    name = text(payload.get("name"), "Название блюда")
    day = calendar_date(payload.get("day"), "Дата приготовления")
    if day < today:
        raise Invalid("Выберите сегодняшнюю или будущую дату.")
    ingredients = payload.get("ingredients")
    if not isinstance(ingredients, list) or not 1 <= len(ingredients) <= 20:
        raise Invalid("Добавьте от 1 до 20 ингредиентов.")
    valid = {}
    for item in ingredients:
        if not isinstance(item, dict):
            raise Invalid("Проверьте ингредиенты.")
        product = integer(item.get("product_id"), "Продукт", 2**53 - 1)
        if product in valid:
            raise Invalid("Один продукт можно указать один раз на блюдо.")
        if connection.execute("SELECT 1 FROM products WHERE id = ?", (product,)).fetchone() is None:
            raise Invalid("Добавьте продукт в запасы, чтобы он появился в списке.")
        valid[product] = integer(item.get("qty"), "Количество ингредиента")
    meal = connection.execute("INSERT INTO meals(name, day) VALUES (?,?)", (name, day)).lastrowid
    connection.executemany("INSERT INTO ingredients(meal_id, product_id, qty) VALUES (?,?,?)",
                           [(meal, product, amount) for product, amount in valid.items()])
    return meal


def fetch_lots(connection):
    rows = connection.execute("""
        SELECT l.id, l.product_id, l.qty, l.expires, p.name, p.unit
        FROM lots l JOIN products p ON p.id = l.product_id
        WHERE l.qty > 0 ORDER BY l.expires IS NULL, l.expires, l.id
    """)
    return [dict(row) for row in rows]


def fetch_meals(connection):
    meals = {row["id"]: dict(row) | {"ingredients": [], "usage": []}
             for row in connection.execute("SELECT * FROM meals ORDER BY day, id")}
    for row in connection.execute("""
        SELECT i.meal_id, i.product_id, i.qty, p.name, p.unit
        FROM ingredients i JOIN products p ON p.id = i.product_id ORDER BY p.name, p.id
    """):
        meals[row["meal_id"]]["ingredients"].append(dict(row))
    for row in connection.execute("""
        SELECT u.meal_id, u.lot_id, u.qty, l.expires, p.name, p.unit
        FROM usage u JOIN lots l ON l.id = u.lot_id JOIN products p ON p.id = l.product_id
        ORDER BY l.expires IS NULL, l.expires, l.id
    """):
        meals[row["meal_id"]]["usage"].append(dict(row))
    return list(meals.values())


def stock_index(lots):
    groups = {}
    for lot in lots:
        groups.setdefault(lot["product_id"], []).append(lot.copy())
    return groups


def allocate(ingredients, inventory, day):
    result = []
    for item in ingredients:
        missing = item["qty"]
        used = []
        for lot in inventory.get(item["product_id"], ()):
            if not missing:
                break
            if not lot["qty"] or (lot["expires"] and lot["expires"] < day):
                continue
            amount = min(missing, lot["qty"])
            missing -= amount
            lot["qty"] -= amount
            used.append({"lot_id": lot["id"], "expires": lot["expires"], "qty": amount})
        result.append(item | {"used": used, "missing": missing})
    return result


def view(connection, today):
    lots = fetch_lots(connection)
    meals = fetch_meals(connection)
    inventory = stock_index(lots)
    shopping = {}
    for meal in meals:
        if meal["status"] != "planned" or meal["day"] < today:
            continue
        meal["allocation"] = allocate(meal["ingredients"], inventory, meal["day"])
        for item in meal["allocation"]:
            if item["missing"]:
                entry = shopping.setdefault(item["product_id"], {"name": item["name"],
                    "unit": item["unit"], "qty": 0})
                entry["qty"] += item["missing"]
    products = [dict(row) for row in connection.execute("SELECT id, name, unit FROM products ORDER BY name, id")]
    return {"today": today, "products": products, "lots": lots, "meals": meals,
            "shopping": sorted(shopping.values(), key=lambda row: row["name"].casefold())}


def cook(connection, meal_id, today):
    meal = next((row for row in fetch_meals(connection) if row["id"] == meal_id), None)
    if meal is None or meal["status"] == "cancelled":
        raise Invalid("Блюдо не найдено или отменено.")
    if meal["status"] == "cooked":
        return False
    if meal["day"] > today:
        raise Invalid("Будущее блюдо можно подтвердить в день приготовления или перенести на сегодня.")
    allocation = allocate(meal["ingredients"], stock_index(fetch_lots(connection)), today)
    lacking = [item["name"] for item in allocation if item["missing"]]
    if lacking:
        raise Conflict("Не хватает для списания. Добавьте в запасы: " + ", ".join(lacking) + ".")
    for item in allocation:
        for use in item["used"]:
            connection.execute("UPDATE lots SET qty = qty - ? WHERE id = ?", (use["qty"], use["lot_id"]))
            connection.execute("INSERT INTO usage(meal_id, lot_id, qty) VALUES (?,?,?)",
                               (meal_id, use["lot_id"], use["qty"]))
    connection.execute("UPDATE meals SET status = 'cooked', cooked_on = ? WHERE id = ?", (today, meal_id))
    return True


def reschedule(connection, meal_id, value, today):
    day = calendar_date(value, "Новая дата")
    if day < today:
        raise Invalid("Выберите сегодняшнюю или будущую дату.")
    row = connection.execute("UPDATE meals SET day = ? WHERE id = ? AND status = 'planned'",
                             (day, meal_id))
    if not row.rowcount:
        raise Conflict("Блюдо уже закрыто или отсутствует.")


def cancel(connection, meal_id):
    row = connection.execute("UPDATE meals SET status = 'cancelled' WHERE id = ? AND status = 'planned'",
                             (meal_id,))
    if not row.rowcount:
        raise Conflict("Блюдо уже закрыто или отсутствует.")


def discard(connection, lot_id):
    row = connection.execute("UPDATE lots SET qty = 0 WHERE id = ? AND qty > 0", (lot_id,))
    if not row.rowcount:
        raise Conflict("Запас уже убран или полностью израсходован.")


def seed(connection, today):
    if connection.execute("SELECT 1 FROM products LIMIT 1").fetchone():
        raise Conflict("Пример можно загрузить в пустую базу. Ваши записи уже сохранены.")
    tomorrow = (date.fromisoformat(today) + timedelta(days=1)).isoformat()
    after = (date.fromisoformat(today) + timedelta(days=5)).isoformat()
    add_lot(connection, {"name": "Рис", "unit": "g", "qty": 200, "expires": today})
    add_lot(connection, {"name": "Рис", "unit": "g", "qty": 300, "expires": after})
    add_lot(connection, {"name": "Перец", "unit": "pcs", "qty": 1, "expires": after})
    products = {row["name"]: row["id"] for row in connection.execute("SELECT id, name FROM products")}
    add_meal(connection, {"name": "Рис с перцем", "day": today, "ingredients": [
        {"product_id": products["Рис"], "qty": 150}, {"product_id": products["Перец"], "qty": 1},
    ]}, today)
    add_meal(connection, {"name": "Рисовый гарнир", "day": tomorrow, "ingredients": [
        {"product_id": products["Рис"], "qty": 350},
    ]}, today)
