#!/usr/bin/env python3
"""Геокодирование адресов Экосити с привязкой к дороге через OSRM.

Вход:  экосити все адреса из брис.csv (один адрес в строке)
Выход: ecosity_addresses_with_coordinates.csv в формате:
       адрес;Широта;Долгота

Алгоритм:
1) Нормализация адреса до уровня здания (без квартиры/помещения)
2) Геокодирование здания через Nominatim OSM
3) Уточнение координаты через OSRM /nearest (snapping к дорожной сети)
4) Кэш уникальных зданий + восстановление из чекпоинта
"""

from __future__ import annotations

import csv
import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

INPUT_FILE = Path("экосити все адреса из брис.csv")
CACHE_FILE = Path("checkpoint_buildings_osrm.csv")
OUTPUT_FILE = Path("ecosity_addresses_with_coordinates.csv")

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OSRM_NEAREST_URL = "https://router.project-osrm.org/nearest/v1/driving/{lon},{lat}"
USER_AGENT = "geoecocity-osrm-geocoder/1.0 (contact: local-script)"
REGION_HINT = ", Новгородская область, Россия"

REQUEST_TIMEOUT = 20
NOMINATIM_DELAY_SEC = 1.05  # политика публичного Nominatim
OSRM_DELAY_SEC = 0.1
SAVE_EVERY = 25
OSRM_MAX_SNAP_METERS = 300


def clean_address(raw: str) -> str:
    s = (raw or "").strip().replace("ё", "е").replace("Ё", "Е")
    s = re.sub(r"^\s*\d{6}\s*,?\s*", "", s)
    s = re.sub(r"\s+кв\.?\s*[^,;]+$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+пом\.?\s*[^,;]+$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+к\.?\s*\d+[а-яА-Яa-zA-Z]?$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip(" ,")
    return s


def http_get_json(url: str, params: Optional[dict] = None, timeout: int = REQUEST_TIMEOUT) -> Optional[dict]:
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body)
    except Exception:
        return None


def geocode_nominatim(address: str) -> Tuple[Optional[float], Optional[float], Optional[str]]:
    query = f"{address}{REGION_HINT}"
    data = http_get_json(
        NOMINATIM_URL,
        {
            "q": query,
            "format": "jsonv2",
            "limit": 1,
            "addressdetails": 0,
        },
    )
    if not data or not isinstance(data, list):
        return None, None, None
    item = data[0]
    try:
        lat = float(item["lat"])
        lon = float(item["lon"])
    except Exception:
        return None, None, None
    return lat, lon, item.get("display_name")


def snap_with_osrm(lat: float, lon: float) -> Tuple[float, float, Optional[float]]:
    url = OSRM_NEAREST_URL.format(lat=lat, lon=lon)
    data = http_get_json(url, {"number": 1})
    if not data or data.get("code") != "Ok" or not data.get("waypoints"):
        return lat, lon, None

    wp = data["waypoints"][0]
    snapped_lon, snapped_lat = wp["location"][0], wp["location"][1]
    distance = wp.get("distance")

    if isinstance(distance, (int, float)) and distance <= OSRM_MAX_SNAP_METERS:
        return float(snapped_lat), float(snapped_lon), float(distance)
    return lat, lon, float(distance) if isinstance(distance, (int, float)) else None


def load_addresses() -> List[str]:
    addresses: List[str] = []
    with INPUT_FILE.open("r", encoding="utf-8-sig", newline="") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            addresses.append(line)
    return addresses


def load_cache() -> Dict[str, Tuple[Optional[float], Optional[float]]]:
    cache: Dict[str, Tuple[Optional[float], Optional[float]]] = {}
    if not CACHE_FILE.exists():
        return cache

    with CACHE_FILE.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter=";")
        for row in reader:
            b = (row.get("здание") or "").strip()
            if not b:
                continue
            lat = row.get("широта")
            lon = row.get("долгота")
            cache[b] = (float(lat), float(lon)) if lat and lon else (None, None)
    return cache


def save_cache(cache: Dict[str, Tuple[Optional[float], Optional[float]]]) -> None:
    with CACHE_FILE.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["здание", "широта", "долгота"])
        for building, (lat, lon) in cache.items():
            w.writerow([building, "" if lat is None else lat, "" if lon is None else lon])


def save_result(rows: List[Tuple[str, Optional[float], Optional[float]]]) -> None:
    with OUTPUT_FILE.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["адрес", "Широта", "Долгота"])
        for address, lat, lon in rows:
            w.writerow([address, "" if lat is None else lat, "" if lon is None else lon])


def main() -> None:
    addresses = load_addresses()
    buildings = [clean_address(a) for a in addresses]
    unique_buildings = []
    seen = set()
    for b in buildings:
        if b and b not in seen:
            seen.add(b)
            unique_buildings.append(b)

    cache = load_cache()
    todo = [b for b in unique_buildings if b not in cache]

    print(f"Всего адресов: {len(addresses)}")
    print(f"Уникальных зданий: {len(unique_buildings)}")
    print(f"Уже в кеше: {len(cache)}")
    print(f"К геокодированию: {len(todo)}")

    done_since_save = 0
    for idx, building in enumerate(todo, start=1):
        lat, lon, _ = geocode_nominatim(building)
        time.sleep(NOMINATIM_DELAY_SEC)

        if lat is not None and lon is not None:
            lat, lon, _ = snap_with_osrm(lat, lon)
            time.sleep(OSRM_DELAY_SEC)

        cache[building] = (lat, lon)
        done_since_save += 1

        if done_since_save >= SAVE_EVERY:
            save_cache(cache)
            done_since_save = 0

        if idx % 20 == 0 or idx == len(todo):
            ok = sum(1 for v in cache.values() if v[0] is not None and v[1] is not None)
            print(f"[{idx}/{len(todo)}] найдено координат для зданий: {ok}/{len(cache)}")

    save_cache(cache)

    output_rows: List[Tuple[str, Optional[float], Optional[float]]] = []
    for address, building in zip(addresses, buildings):
        lat, lon = cache.get(building, (None, None))
        output_rows.append((address, lat, lon))

    save_result(output_rows)

    found = sum(1 for _, lat, lon in output_rows if lat is not None and lon is not None)
    print(f"Готово. Координаты найдены: {found}/{len(output_rows)}")
    print(f"Результат: {OUTPUT_FILE}")
    print(f"Чекпоинт: {CACHE_FILE}")


if __name__ == "__main__":
    main()
