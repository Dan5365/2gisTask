# routers/places.py
from fastapi import APIRouter
import requests
import os
import pandas as pd
import json
import math
from dotenv import load_dotenv

load_dotenv()
router = APIRouter(prefix="/api/places", tags=["Places"])

API_KEY = os.getenv("2GIS_API_KEY", "e4aaa3f3-b746-4fb9-9cdf-80cf98e1435f")

DATA_DIR = "data/raw"
META_DIR = "data/meta"
FILE_PATH = os.path.join(DATA_DIR, "places.csv")

os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(META_DIR, exist_ok=True)


# --- Utility functions ---
def safe_float(v):
    try:
        v = float(v)
        if math.isnan(v) or math.isinf(v):
            return None
        return round(v, 6)
    except:
        return None


def extract_contacts(contact_groups):
    """
    Извлекает телефоны, сайты и соцсети из блока contacts
    """
    if not contact_groups:
        return "", ""

    phones, socials = [], []
    for group in contact_groups:
        for contact in group.get("contacts", []):
            ctype = contact.get("type", "")
            value = contact.get("value", "")

            if ctype == "phone" and value:
                phones.append(value)

            elif ctype == "website" and value:
                socials.append(value)

            elif ctype == "link" and value:
                lower = value.lower()
                if any(net in lower for net in ["instagram", "facebook", "vk", "t.me", "telegram", "whatsapp"]):
                    socials.append(value)

    return ", ".join(phones), ", ".join(socials)

def fetch_contacts_by_id(item_id):
    """Дополнительный запрос, если contact_groups пустой"""
    url = "https://catalog.api.2gis.com/3.0/items/byid"
    params = {"id": item_id, "key": API_KEY, "fields": "items.contact_groups"}
    resp = requests.get(url, params=params).json()
    items = resp.get("result", {}).get("items", [])
    if not items:
        return "", ""
    return extract_contacts(items[0].get("contact_groups"))


def extract_coords(point):
    if not point:
        return "", None, None
    lat, lon = safe_float(point.get("lat")), safe_float(point.get("lon"))
    coords = f"{lat}, {lon}" if lat and lon else ""
    return coords, lat, lon


def extract_schedule(item):
    s = item.get("schedule")
    if not s:
        return ""
    try:
        return json.dumps(s, ensure_ascii=False)
    except:
        return str(s)


def get_region_id(city: str):
    """Определяем регион через Regions API (только Казахстан)"""
    url = "https://catalog.api.2gis.com/2.0/region/search"
    params = {"q": city, "key": API_KEY}
    resp = requests.get(url, params=params).json()

    items = resp.get("result", {}).get("items", [])
    for i in items:
        # Ищем только в Казахстане
        if "Казахстан" in i.get("full_name", "") or "Kazakhstan" in i.get("full_name", ""):
            return i.get("id")
    # Если не нашли — fallback
    return items[0]["id"] if items else None


@router.get("/")
def get_places(query: str = "Магазин", city: str = "Астана", max_results: int = 50):
    """Поиск компаний/мест в 2GIS по названию и городу (с автоматическим region_id)"""

    region_id = get_region_id(city)
    if not region_id:
        return {"error": f"❌ Не найден регион для города '{city}'"}

    print(f"🌍 Найден регион '{city}' → ID: {region_id}")

    url = "https://catalog.api.2gis.com/3.0/items"

    all_items = []
    seen_ids = set()  # Для отслеживания дубликатов
    max_page = 5  # Максимум 5 страниц

    for page in range(1, max_page + 1):
        params = {
            "q": query,
            "region_id": region_id,
            "key": API_KEY,
            "page": page,
            "page_size": 10,
            "locale": "ru_KZ",
            "sort": "relevance",  # или "distance" если есть координаты
            "fields": "items.contact_groups,items.address_name,items.rubrics,items.point,items.schedule,items.id"
        }

        print(f"📄 Загрузка страницы {page}/5...")
        resp = requests.get(url, params=params).json()

        if resp.get("meta", {}).get("code") != 200:
            return {"error": "Ошибка при обращении к Places API", "details": resp.get("meta")}

        items = resp.get("result", {}).get("items", [])
        if not items:
            print(f"⚠️ Больше нет результатов на странице {page}")
            break

        # Фильтрация дубликатов
        new_items = []
        for item in items:
            item_id = item.get("id")
            if item_id and item_id not in seen_ids:
                seen_ids.add(item_id)
                new_items.append(item)

        if not new_items:
            print(f"⚠️ Все результаты на странице {page} уже были получены (циклическая пагинация)")
            break

        all_items.extend(new_items)
        print(f"   Уникальных: {len(new_items)}, Всего: {len(all_items)}")

    if not all_items:
        return {"status": "no_results", "query": query, "city": city}

    print(f"📊 Всего получено уникальных записей: {len(all_items)}")

    results = []
    for item in all_items:
        if item.get("type") not in ["branch", "firm"]:
            continue
        coords, lat, lon = extract_coords(item.get("point"))
        phones, socials = extract_contacts(item.get("contact_groups"))
        results.append({
            "name": item.get("name", ""),
            "address": item.get("address_name", ""),
            "contacts": phones,
            "social": socials,
            "coords": coords,
            "category": item.get("rubrics")[0]["name"] if item.get("rubrics") else "",
            "lat": lat,
            "lon": lon,
            "schedule": extract_schedule(item),
            "query": query,
            "city": city
        })

    # --- merge and save ---
    new_df = pd.DataFrame(results)
    if os.path.exists(FILE_PATH):
        try:
            old_df = pd.read_csv(FILE_PATH)
        except:
            old_df = pd.DataFrame()
        combined = pd.concat([old_df, new_df], ignore_index=True).drop_duplicates(subset=["name", "address"])
    else:
        combined = new_df

    combined.replace([float("inf"), -float("inf"), None], "", inplace=True)
    combined.to_csv(FILE_PATH, index=False, encoding="utf-8")

    # --- save meta ---
    with open(os.path.join(META_DIR, "last_query.txt"), "w", encoding="utf-8") as f:
        f.write(query)
    with open(os.path.join(META_DIR, "last_city.txt"), "w", encoding="utf-8") as f:
        f.write(city)

    # --- filter sample for current request ---
    filtered_sample = combined[
        (combined["query"] == query) & (combined["city"] == city)
        ].tail(3)

    print(f"✅ {len(new_df)} новых объектов ({city})")

    return {
        "status": "success",
        "query": query,
        "city": city,
        "region_id": region_id,
        "count_new": len(new_df),
        "total_saved": len(combined),
        "unique_fetched": len(all_items),
        "file": FILE_PATH,
        "sample": filtered_sample.to_dict(orient="records")
    }


@router.get("/bulk")
def get_places_bulk(city: str = "Астана"):
    """Массовый сбор ресторанов через разные поисковые запросы"""

    # Более специфичные запросы для избежания дубликатов
    queries = [
        # Основные категории
        "Ресторан",
        "Кафе",
        "Бар",
        "Паб",

        # Кухни
        "Итальянский ресторан",
        "Японский ресторан",
        "Китайский ресторан",
        "Корейский ресторан",
        "Европейская кухня",
        "Восточная кухня",
        "Казахская кухня",

        # Типы заведений
        "Фастфуд",
        "Пиццерия",
        "Суши бар",
        "Бургерная",
        "Стейк-хаус",
        "Кофейня",
        "Столовая",
        "Закусочная",

        # Формат
        "Ночной клуб",
        "Караоке",
        "Банкетный зал",
        "Доставка еды",
    ]

    total_collected = 0
    all_results = []

    for query in queries:
        print(f"\n🔍 Поиск: {query}")
        result = get_places(query=query, city=city, max_results=50)

        if result.get("status") == "success":
            count = result.get("count_new", 0)
            total_collected += count
            all_results.append({
                "query": query,
                "count": count
            })
            print(f"✅ Добавлено: {count} из '{query}'")

    # Финальная дедупликация
    if os.path.exists(FILE_PATH):
        df = pd.read_csv(FILE_PATH)
        df = df.drop_duplicates(subset=["name", "address"])
        df.to_csv(FILE_PATH, index=False, encoding="utf-8")
        final_count = len(df[df["city"].str.lower() == city.lower()])
    else:
        final_count = 0

    return {
        "status": "success",
        "total_collected": total_collected,
        "final_unique": final_count,
        "queries_used": len(queries),
        "city": city,
        "details": all_results
    }