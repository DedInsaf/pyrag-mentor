"""Weather workspace backed by the FastAPI application."""

import base64
import os
from datetime import datetime

import httpx
import streamlit as st

API = os.getenv("WEATHER_API_URL", "http://127.0.0.1:8000")
MODE_LABELS = {
    "full": "Полный",
    "baseline": "Базовый",
    "glossary": "Глоссарий",
    "tm": "Архив · BM25",
    "tm_hybrid": "Архив · гибридный поиск",
    "tm_lora": "Архив · LoRA",
    "agents_only": "Только агенты",
    "tm_hybrid_critic": "Гибридный поиск и Critic",
    "tm_hybrid_editor": "Гибридный поиск и Editor",
}
ENGINES = {
    "rules": "Локальные правила · без ключа",
    "huggingface": "Hugging Face · локальная модель",
    "yandexgpt": "YandexGPT · настроенный API",
}
st.set_page_config(page_title="Погода в кадре", page_icon="🌦", layout="wide")


def call(method, path, **kwargs):
    headers = (
        {"Authorization": f"Bearer {st.session_state.token}"}
        if st.session_state.get("token")
        else {}
    )
    try:
        response = httpx.request(
            method, API + path, headers=headers, timeout=315, **kwargs
        )
        if not response.is_success:
            detail = response.json().get("detail", f"Ошибка {response.status_code}")
            st.error(detail if isinstance(detail, str) else "Проверьте значения полей.")
            return None
        if response.headers.get("content-type", "").startswith("image/"):
            return response.content
        return response.json()
    except (httpx.HTTPError, ValueError):
        st.error("Сервер временно недоступен.")
        return None


def coordinates(key="coordinates"):
    left, right = st.columns(2)
    return (
        left.number_input(
            "Широта", -90.0, 90.0, 55.7900, format="%.5f", key=f"{key}-lat"
        ),
        right.number_input(
            "Долгота", -180.0, 180.0, 49.1200, format="%.5f", key=f"{key}-lon"
        ),
    )


def forecast_options():
    if "forecast_options" not in st.session_state:
        options = call("GET", "/weather/options")
        if not options:
            st.stop()
        st.session_state["forecast_options"] = options
    return st.session_state["forecast_options"]


def city_options():
    return {
        row["name"]: {"latitude": row["latitude"], "longitude": row["longitude"]}
        for row in forecast_options()["cities"]
    }


def choose_location(key):
    cities = city_options()
    custom = "Другая локация"
    city = st.selectbox("Город", [*cities, custom], key=f"{key}-city")
    if city == custom:
        title = st.text_input(
            "Название места", value=custom, max_chars=120, key=f"{key}-title"
        )
        latitude, longitude = coordinates(key)
        point = {
            "title": title.strip() or custom,
            "latitude": latitude,
            "longitude": longitude,
        }
    else:
        point = {"title": city, **cities[city]}
    hours = st.slider("Через сколько часов", 1, 48, 3, key=f"{key}-hours")
    return {**point, "hours": hours}


def choose_mode(key):
    modes = forecast_options()["modes"]
    return st.selectbox(
        "Режим обработки",
        modes,
        format_func=lambda value: MODE_LABELS.get(value, value),
        key=f"{key}-mode",
    )


def choose_engine(key):
    return st.selectbox(
        "Модель или движок",
        list(ENGINES),
        format_func=ENGINES.__getitem__,
        key=f"{key}-engine",
    )


def show_explanation(result, *, show_log=True, expand_log=False):
    st.write(result["description"])
    mode, engine = result["mode"], result["engine_used"]
    st.caption(f"{MODE_LABELS.get(mode, mode)} · {ENGINES.get(engine, engine)}")
    if result.get("critic_score") is not None:
        st.metric("Оценка Critic", f"{result['critic_score']:g} / 10")
    if result.get("review_id"):
        st.warning("Ответ в очереди ручной проверки. Откройте раздел «Модерация».")
    if show_log:
        with st.expander("Журнал агентов и контекст", expanded=expand_log):
            st.json(
                {
                    key: result.get(key)
                    for key in ("reasoning_log", "context", "review_id")
                }
            )


def finish_review(review_id, message):
    demo = st.session_state.get("hitl_demo")
    if demo and demo["review_id"] == review_id:
        st.session_state["hitl_demo"] = {**demo, "review_id": None}
    st.session_state["review_notice"] = message
    st.rerun()


def file_part(photo):
    return (photo.name, photo.getvalue(), photo.type)


st.title("Погода в кадре")
if not st.session_state.get("token"):
    tab = st.radio("Аккаунт", ["Вход", "Регистрация"], horizontal=True)
    with st.form("account"):
        email = st.text_input("Почта")
        username = st.text_input("Имя пользователя") if tab == "Регистрация" else ""
        password = st.text_input("Пароль", type="password")
        if tab == "Регистрация":
            st.caption("Минимум 8 символов, заглавная буква и цифра.")
        if st.form_submit_button(tab):
            body = {"email": email, "password": password}
            if username:
                body["username"] = username
            result = call(
                "POST",
                "/auth/register" if tab == "Регистрация" else "/auth/login",
                json=body,
            )
            if result:
                st.session_state.token = result["access_token"]
                st.session_state.role = result["role"]
                st.rerun()
    st.stop()

if st.sidebar.button("Выйти"):
    st.session_state.clear()
    st.rerun()

page = st.sidebar.radio(
    "Раздел",
    [
        "Текстовый прогноз",
        "Прогнозы списком",
        "Ансамбль",
        "Модерация",
        "Глоссарий и TM",
        "Прогноз по фото",
        "Каталог мест",
        "Добавить фото",
        "Мои вклады",
        "Состояние системы",
    ],
)

if page == "Текстовый прогноз":
    st.header(page)
    point = choose_location("text")
    mode = choose_mode("text")
    engine = choose_engine("text")
    if st.button("Получить прогноз", type="primary"):
        payload = {**point, "mode": mode, "engine": engine}
        with st.spinner("Получаем прогноз и проверяем описание…"):
            result = call("POST", "/weather/explain", json=payload)
        st.session_state["text_result"] = (point, result) if result else None
    if saved := st.session_state.get("text_result"):
        point, result = saved
        st.subheader(f"{point['title']} · через {point['hours']} ч")
        show_explanation(result)

elif page == "Ансамбль":
    st.header(page)
    point = choose_location("ensemble")
    mode = choose_mode("ensemble")
    engines = st.multiselect(
        "Модели и движки",
        list(ENGINES),
        default=["rules", "huggingface"],
        format_func=ENGINES.__getitem__,
    )
    if st.button("Сравнить модели", type="primary", disabled=len(engines) < 2):
        payload = {**point, "mode": mode, "engines": engines}
        with st.spinner("Получаем варианты одного прогноза…"):
            result = call("POST", "/weather/ensemble", json=payload)
        st.session_state["ensemble_result"] = (point, mode, result) if result else None
    if saved := st.session_state.get("ensemble_result"):
        point, mode, result = saved
        st.subheader(f"{point['title']} · +{point['hours']} ч · {MODE_LABELS[mode]}")
        if result.get("warning"):
            st.info(result["warning"])
        if best := result.get("best"):
            title = (
                "Первый доступный вариант"
                if result.get("warning")
                else "Лучший вариант"
            )
            st.success(f"{title}: {best['engine_used']}")
        for variant in result["variants"]:
            engine = variant["engine_used"]
            with st.expander(ENGINES.get(engine, engine), expanded=True):
                if variant.get("error"):
                    st.warning(variant["error"])
                else:
                    show_explanation(variant)

elif page == "Прогноз по фото":
    st.header(page)
    places = call("GET", "/weather/places") or []
    by_id = {row["id"]: row["title"] for row in places}
    place = st.selectbox(
        "Место из каталога",
        [None, *by_id],
        format_func=lambda key: by_id.get(key, "Загрузить своё фото"),
    )
    photo = (
        st.file_uploader("Фото места", type=["jpeg", "jpg", "png", "webp"])
        if place is None
        else None
    )
    if place is None:
        point = choose_location("photo")
    else:
        hours = st.slider("Через сколько часов", 1, 48, 3)
        point = {"place_id": place, "hours": hours}
    mode = choose_mode("photo")
    engine = choose_engine("photo")
    ai = st.checkbox("AI-редактирование фото")
    if st.button("Показать прогноз", type="primary"):
        if not place and not photo:
            st.warning("Выберите место или загрузите фото.")
        else:
            data = {
                **point,
                "image_engine": "ai" if ai else "preview",
                "engine": engine,
                "mode": mode,
            }
            with st.spinner("Получаем прогноз и обрабатываем фото…"):
                result = call(
                    "POST",
                    "/weather/forecast",
                    data=data,
                    files={"file": file_part(photo)} if photo else None,
                )
            if result:
                left, right = st.columns(2)
                left.image(
                    base64.b64decode(result["original"]), caption="Исходное фото"
                )
                right.image(
                    base64.b64decode(result["image"]), caption="Визуализация прогноза"
                )
                data = result["forecast"]
                st.caption(
                    datetime.fromisoformat(data["time"])
                    .astimezone()
                    .strftime("%d.%m.%Y %H:%M %Z")
                )
                cols = st.columns(3)
                cols[0].metric("Температура", f"{data['temperature_2m']} °C")
                cols[1].metric(
                    "Вероятность осадков", f"{data['precipitation_probability']}%"
                )
                cols[2].metric("Облачность", f"{data['cloud_cover']}%")
                show_explanation(result)
elif page == "Каталог мест":
    q = st.text_input("Название места")
    places = call("GET", "/weather/places", params={"q": q}) or []
    if not places:
        st.info("Здесь появятся фотографии после модерации.")
    for place in places:
        st.subheader(place["title"])
        image = call("GET", f"/weather/places/{place['id']}/image")
        if image:
            st.image(image, width=340)
elif page == "Добавить фото":
    title = st.text_input("Название популярного места")
    lat, lon = coordinates()
    photo = st.file_uploader(
        "Фото, которое вы можете опубликовать", type=["jpg", "jpeg", "png", "webp"]
    )
    publish = st.checkbox("Разрешаю показывать это фото и координаты в общем каталоге")
    if st.button("Отправить на проверку", disabled=not (title and photo and publish)):
        if call(
            "POST",
            "/weather/places",
            data={"title": title, "latitude": lat, "longitude": lon, "publish": "true"},
            files={"file": file_part(photo)},
        ):
            st.success("Фото отправлено. После одобрения вы получите 10 баллов.")
elif page == "Мои вклады":
    data = call("GET", "/weather/contributions/me")
    if data:
        st.metric("Баллы", data["points"])
        labels = {
            "approved": "Опубликовано",
            "pending": "На проверке",
            "rejected": "Отклонено",
        }
        for photo in data["photos"]:
            st.write(f"{photo['title']} · {labels[photo['status']]}")
elif page == "Прогнозы списком":
    st.header("Пакетный прогноз")
    cities = city_options()
    selected = st.multiselect("Города", list(cities), default=list(cities)[:2])
    horizons = st.multiselect("Через сколько часов", list(range(1, 49)), default=[3])
    mode = choose_mode("batch")
    engine = choose_engine("batch")
    count = len(selected) * len(horizons)
    st.caption(f"Прогнозов в пакете: {count} из 50")
    if st.button("Получить прогнозы", type="primary", disabled=not 1 <= count <= 50):
        rows = [
            {
                **cities[city],
                "title": city,
                "hours": hours,
                "mode": mode,
                "engine": engine,
            }
            for city in selected
            for hours in horizons
        ]
        with st.spinner("Получаем прогнозы и готовим тексты…"):
            result = call("POST", "/weather/batch", json=rows)
        st.session_state["batch_result"] = (
            list(zip(rows, result, strict=True)) if result else None
        )
    for row, result in st.session_state.get("batch_result") or []:
        with st.expander(f"{row['title']} · +{row['hours']} ч", expanded=True):
            if result.get("error"):
                st.warning(result["error"])
            else:
                show_explanation(result, show_log=False)
elif page == "Глоссарий и TM":
    st.header(page)
    if st.session_state.role not in ("editor", "admin"):
        st.info("Для работы со справочниками войдите как редактор.")
        st.stop()
    library = st.radio(
        "Набор",
        ["glossary", "memory"],
        horizontal=True,
        format_func={
            "glossary": "Глоссарий",
            "memory": "Память прогнозов (TM)",
        }.__getitem__,
    )
    query = st.text_input("Поиск по записям", max_chars=120)
    records = call("GET", f"/weather-admin/{library}", params={"q": query})
    if records is not None:
        if records:
            st.dataframe(records)
        else:
            st.info("Подходящих записей нет.")
    if library == "memory":
        with st.expander("Сравнить поиск MiniLM и LoRA"):
            phrase = st.text_input(
                "Запрос к памяти", value="Казань снег", max_chars=200
            )
            if st.button("Сравнить MiniLM и LoRA", disabled=not phrase.strip()):
                for column, label, use_adapter in zip(
                    st.columns(2),
                    ("MiniLM", "MiniLM + LoRA"),
                    (False, True),
                    strict=True,
                ):
                    with column:
                        st.subheader(label)
                        hits = call(
                            "GET",
                            "/weather-admin/memory/search",
                            params={"q": phrase, "use_adapter": use_adapter},
                        )
                        if hits:
                            st.dataframe(hits)
                        elif hits == []:
                            st.info("В памяти нет записей с такими словами.")
    with st.expander("Добавить запись"):
        with st.form(f"new-entry-{library}"):
            title = st.text_input("Термин или вопрос", max_chars=500)
            entry = st.text_area("Объяснение или ответ", max_chars=4000)
            if st.form_submit_button("Сохранить запись"):
                if not title.strip() or not entry.strip():
                    st.warning("Заполните оба поля.")
                else:
                    result = call(
                        "POST",
                        f"/weather-admin/{library}",
                        json={
                            "title": title.strip(),
                            "text": entry.strip(),
                        },
                    )
                    if result:
                        st.success(
                            "Запись сохранена."
                            if result["added"]
                            else "Такая запись уже есть."
                        )
    csv_file = st.file_uploader("Импорт CSV UTF-8: title,text,source", type=["csv"])
    if st.button("Импортировать CSV", disabled=csv_file is None) and csv_file:
        imported = call(
            "POST",
            f"/weather-admin/{library}/import-csv",
            files={"file": file_part(csv_file)},
        )
        if imported:
            st.success(f"Добавлено записей: {imported['added']}")
elif page == "Модерация":
    if st.session_state.role not in ("editor", "admin"):
        st.info("Раздел доступен модераторам.")
        st.stop()
    st.header("Ручная проверка · HITL")
    with st.expander("Демо: две попытки правки и переход к человеку", expanded=True):
        st.caption(
            "У Editor в этом демо две заранее подготовленные ошибки. "
            "Validator и Critic проверяют обе правки по реальному прогнозу."
        )
        point = choose_location("hitl-demo")
        if st.button("Запустить демо HITL", type="primary"):
            result = call("POST", "/hitl/demo", json=point)
            st.session_state["hitl_demo"] = result
        if result := st.session_state.get("hitl_demo"):
            attempts = sum(
                step["agent"] == "Editor" for step in result["reasoning_log"]
            )
            st.metric("Попытки автоматической правки", attempts)
            show_explanation(result, expand_log=True)
    queue = call("GET", "/hitl/uncertain")
    if queue:
        for photo in queue["photos"]:
            key = photo["id"]
            st.subheader(photo["title"])
            image = call("GET", f"/hitl/photos/{key}/image")
            if image:
                st.image(image, width=360)
            for column, label, decision in zip(
                st.columns(2),
                ("Одобрить", "Отклонить"),
                ("approved", "rejected"),
                strict=True,
            ):
                if column.button(label, key=f"{key}-{decision}") and call(
                    "POST", f"/hitl/photos/{key}/{decision}"
                ):
                    st.rerun()
        for row in queue["forecasts"]:
            key = row["id"]
            text = st.text_area(row["question"], row["draft"], key=key)
            if st.button("Сохранить исправление", key=f"{key}-confirm"):
                if call("POST", f"/hitl/uncertain/{key}/confirm", json={"text": text}):
                    finish_review(key, "Ответ сохранён в архиве.")
            if st.button("Отклонить", key=f"{key}-reject") and call(
                "POST", f"/hitl/uncertain/{key}/reject"
            ):
                finish_review(key, "Черновик отклонён.")
        if not queue["photos"] and not queue["forecasts"]:
            st.info("Очередь пуста.")
    if notice := st.session_state.pop("review_notice", None):
        st.success(notice)
else:
    result = call("GET", "/health")
    if result:
        st.json(result)
    if st.session_state.role in ("editor", "admin"):
        st.subheader("Оценка режимов")
        if st.button("Рассчитать метрики"):
            st.session_state["evaluation"] = call(
                "POST", "/eval/run", json={"dataset": "city_0_10", "limit": 10}
            )
        if report := st.session_state.get("evaluation"):
            st.dataframe(
                [
                    {"Режим": MODE_LABELS.get(mode, mode), **scores}
                    for mode, scores in report.items()
                ]
            )
        cache = call("GET", "/weather-admin/cache/stats")
        if cache:
            st.metric("Записей в кэше", cache["entries"])
            st.metric("Обращений к кэшу", cache["hits"])
        if st.button("Очистить кэш") and call("DELETE", "/weather-admin/cache"):
            st.rerun()
