"""
Геокодирование адресов ООО "Экосити" через Nominatim (OpenStreetMap)
--------------------------------------------------------------------
Логика:
  1. Читает файл со всеми адресами из БРИС
  2. Дедуплицирует до уникальных зданий (убирает номера квартир)
  3. Геокодирует только уникальные здания (~2 838 запросов ≈ 47 мин)
  4. Сохраняет промежуточный чекпоинт — при обрыве можно продолжить
  5. Присоединяет координаты обратно ко всем строкам и сохраняет итог

Требования: pip install pandas requests tqdm
"""

import re
import time
import os
import pandas as pd
import requests
from tqdm import tqdm

# ───────────────────────── НАСТРОЙКИ ─────────────────────────
INPUT_FILE   = "экосити_все_адреса_из_брис.csv"   # входной файл
CHECKPOINT   = "checkpoint_buildings.csv"           # промежуточный файл
OUTPUT_FILE  = "addresses_with_coordinates.csv"     # итоговый файл
DELAY        = 1.1    # секунд между запросами (политика Nominatim: ≥1 с)
REGION_HINT  = ", Новгородская область, Россия"
# ─────────────────────────────────────────────────────────────


def strip_flat(addr: str) -> str:
    """Убирает номер квартиры/помещения из адреса."""
    cleaned = re.sub(r'\s+кв\.?\s*\d+.*$', '', addr.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r'\s+пом\.?\s*\d+.*$', cleaned, flags=re.IGNORECASE)
    # убираем почтовый индекс в начале
    cleaned = re.sub(r'^\d{6},?\s*', '', cleaned).strip()
    return cleaned


def geocode(address: str, session: requests.Session):
    """Возвращает (lat, lon) или (None, None)."""
    try:
        resp = session.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": address + REGION_HINT, "format": "json", "limit": 1},
            timeout=10
        )
        data = resp.json()
        if data:
            return float(data[0]["lat"]), float(data[0]["lon"])
    except Exception as e:
        print(f"\n  ⚠ Ошибка запроса: {e}")
    return None, None


def load_checkpoint() -> dict:
    """Загружает уже геокодированные здания из чекпоинта."""
    if not os.path.exists(CHECKPOINT):
        return {}
    df = pd.read_csv(CHECKPOINT, sep=";")
    cache = {}
    for _, row in df.iterrows():
        cache[row["здание"]] = (row["широта"], row["долгота"])
    print(f"  Чекпоинт: загружено {len(cache)} зданий")
    return cache


def main():
    # 1. Читаем исходный файл
    print("Читаем файл...")
    df = pd.read_csv(
        INPUT_FILE,
        header=None, names=["адрес"],
        encoding="utf-8-sig",
        on_bad_lines="skip",
        engine="python"
    )
    print(f"  Строк: {len(df)}")

    # 2. Получаем уникальные здания
    df["здание"] = df["адрес"].apply(lambda x: strip_flat(str(x)))
    unique = df["здание"].dropna().unique()
    print(f"  Уникальных зданий: {len(unique)}")

    # 3. Загружаем чекпоинт
    cache = load_checkpoint()
    todo  = [b for b in unique if b not in cache]
    print(f"  Осталось геокодировать: {len(todo)}")

    if not todo:
        print("  Всё уже геокодировано, переходим к сборке результата.")
    else:
        # 4. Геокодируем
        session = requests.Session()
        session.headers["User-Agent"] = "ecositi-geocoder/1.0"

        checkpoint_rows = list(cache.items())  # [(здание, (lat, lon)), ...]

        for building in tqdm(todo, desc="Геокодирование"):
            lat, lon = geocode(building, session)
            cache[building] = (lat, lon)
            checkpoint_rows.append((building, lat, lon))
            time.sleep(DELAY)

            # Сохраняем чекпоинт каждые 50 запросов
            if len(checkpoint_rows) % 50 == 0:
                ck = pd.DataFrame(
                    [(b, lat, lon) for b, (lat, lon) in cache.items()],
                    columns=["здание", "широта", "долгота"]
                )
                ck.to_csv(CHECKPOINT, sep=";", index=False, encoding="utf-8-sig")

        # Финальный чекпоинт
        ck = pd.DataFrame(
            [(b, lat, lon) for b, (lat, lon) in cache.items()],
            columns=["здание", "широта", "долгота"]
        )
        ck.to_csv(CHECKPOINT, sep=";", index=False, encoding="utf-8-sig")
        print(f"\n  Чекпоинт сохранён: {CHECKPOINT}")

    # 5. Собираем итоговый файл
    print("Собираем итоговый файл...")
    coord_df = pd.DataFrame(
        [(b, lat, lon) for b, (lat, lon) in cache.items()],
        columns=["здание", "широта", "долгота"]
    )
    result = df.merge(coord_df, on="здание", how="left")
    result = result[["адрес", "здание", "широта", "долгота"]]

    found = result["широта"].notna().sum()
    total = len(result)
    print(f"  Найдено координат: {found} из {total} ({found/total*100:.1f}%)")

    result.to_csv(OUTPUT_FILE, sep=";", index=False, encoding="utf-8-sig")
    print(f"  Сохранено: {OUTPUT_FILE}")
    print("Готово.")


if __name__ == "__main__":
    main()
