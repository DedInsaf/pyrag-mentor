import { $, feedback, request } from "./app.js";
import { initializeDefense } from "./defense.js";
import { createScene } from "./scene.js";

function makeLocation(mount) {
  mount.append($("#location-template").content.cloneNode(true));
  const city = $("[data-city]", mount);
  const presets = $("[data-city-preset]", mount);
  const results = $(".city-results", mount);
  const note = $(".location-note", mount);
  const fields = $(".coordinate-fields", mount);
  const latitude = $("[name=latitude]", mount);
  const longitude = $("[name=longitude]", mount);
  const coordinates = $("[data-coords]", mount);
  let selected = "";
  let search;
  let timer;
  let revision = 0;
  let presetCities = [];

  function choose(label, lat, lon) {
    selected = label;
    presets.value = presetCities.some(place => place.name === label) ? label : "";
    city.value = label;
    latitude.value = lat;
    longitude.value = lon;
    results.replaceChildren();
    results.hidden = true;
    feedback(note, label === "Моя геопозиция" ? "Геопозиция определена." : "", "status");
  }

  presets.addEventListener("change", () => {
    const place = presetCities.find(item => item.name === presets.value);
    if (!place) return;
    revision += 1;
    search?.abort();
    clearTimeout(timer);
    choose(place.name, place.latitude, place.longitude);
  });

  city.addEventListener("input", () => {
    revision += 1;
    selected = "";
    presets.value = "";
    latitude.value = longitude.value = "";
    feedback(note);
    search?.abort();
    clearTimeout(timer);
    results.hidden = true;
    const query = city.value.trim();
    if (query.length < 2) return;
    timer = setTimeout(async () => {
      search = new AbortController();
      try {
        const places = await request("/weather/geocode?q=" + encodeURIComponent(query), { signal: search.signal });
        results.replaceChildren();
        for (const place of places) {
          const row = document.createElement("li");
          const button = document.createElement("button");
          button.type = "button";
          button.textContent = [...new Set([place.name, place.region, place.country].filter(Boolean))].join(", ");
          button.addEventListener("click", () => choose(place.name, place.latitude, place.longitude));
          row.append(button);
          results.append(row);
        }
        results.hidden = !places.length;
        if (!places.length) feedback(note, "Город не найден. Уточните название или введите координаты.", "status");
      } catch (error) {
        if (error.name !== "AbortError") feedback(note, error.message);
      }
    }, 260);
  });

  $("[data-locate]", mount).addEventListener("click", () => {
    if (!navigator.geolocation) {
      feedback(note, "Геопозиция недоступна. Введите город или координаты.");
      return;
    }
    const current = ++revision;
    search?.abort();
    clearTimeout(timer);
    results.hidden = true;
    feedback(note, "Определяем геопозицию…", "status");
    navigator.geolocation.getCurrentPosition(({ coords }) => {
      if (current === revision) choose("Моя геопозиция", coords.latitude, coords.longitude);
    }, () => {
      if (current === revision) feedback(note, "Не удалось определить геопозицию. Введите город или координаты.");
    }, { timeout: 10000 });
  });
  coordinates.addEventListener("click", () => {
    fields.hidden = !fields.hidden;
    coordinates.setAttribute("aria-expanded", String(!fields.hidden));
    if (!fields.hidden) latitude.focus();
  });
  fields.addEventListener("input", () => {
    revision += 1;
    if (selected) {
      city.value = "";
      selected = "";
      presets.value = "";
    }
    feedback(note);
  });

  return {
    setCities(cities) {
      presetCities = cities;
      presets.replaceChildren(new Option("Выберите город", ""), ...cities.map(place => new Option(place.name, place.name)));
    },
    read() {
      if (!latitude.value || !longitude.value || !latitude.validity.valid || !longitude.validity.valid) {
        feedback(note, "Выберите город из списка, подставьте геопозицию или введите координаты.");
        (fields.hidden ? city : latitude).focus();
        return null;
      }
      return { latitude: latitude.value, longitude: longitude.value, title: selected || "Место съёмки" };
    },
    reset() {
      revision += 1;
      search?.abort();
      clearTimeout(timer);
      city.value = latitude.value = longitude.value = selected = "";
      presets.value = "";
      results.hidden = true;
      feedback(note);
    },
  };
}

function validFile(file) {
  return file?.size > 0 && file.size <= 8 * 1024 * 1024 &&
    ["image/jpeg", "image/png", "image/webp", ""].includes(file.type);
}

export function initializeWeather({ requireAccount, sessionExpired, onAccount }) {
  const form = $("#forecast-form");
  const contributionForm = $("#contribution-form");
  const location = makeLocation($("#forecast-location"));
  const contributionLocation = makeLocation($("#contribution-location"));
  const placeChoice = $("#place-choice");
  const file = $("#forecast-file");
  const note = $("#forecast-message");
  const hourSlider = $("#timeline-hour");
  const hourPicker = $("#requested-hour");
  const playButton = $("#play-timeline");
  const stage = $("#weather-stage");
  const image = $("#result-image");
  const scene = createScene(stage, image, $("#weather-effects"));
  const motion = $("#scene-motion");
  const foliageButton = $("#pick-foliage");
  const aiButton = $("#render-ai");
  const aiMessage = $("#ai-message");
  const number = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 });
  const compass = ["С", "СВ", "В", "ЮВ", "Ю", "ЮЗ", "З", "СЗ"];
  const searchBox = $("#catalog-search");
  let places = [];
  let catalogRequest;
  let catalogTimer;
  let forecastRequest;
  let contributionRequest;
  let contributionsRequest;
  let result = null;
  let sourceData;
  let aiRequest;
  let playback = 0;
  let picture = "projection";
  let pickFoliage = false;
  let foliageMarked = false;
  const aiFrames = new Map();
  let authenticated = false;
  request("/weather/options").then(({ cities }) => {
    location.setCities(cities);
    contributionLocation.setCities(cities);
  }).catch(error => feedback(note, error.message));

  const defense = initializeDefense({
    requireAccount,
    sessionExpired,
    onAccount,
    readForecast() {
      if (form.elements.source.value === "catalog") {
        const place = places.find(item => item.id === placeChoice.value);
        if (!place) {
          feedback(note, "Выберите место из каталога.");
          placeChoice.focus();
          return null;
        }
        return { latitude: place.latitude, longitude: place.longitude, title: place.title, hours: Number(hourPicker.value) };
      }
      const point = location.read();
      return point ? { ...point, hours: Number(hourPicker.value) } : null;
    },
  });

  function refreshHours(selected = "3") {
    const now = Math.floor(Date.now() / 3600000) * 3600000;
    const clock = new Intl.DateTimeFormat("ru-RU", { hour: "2-digit", minute: "2-digit" });
    hourPicker.replaceChildren(...Array.from({ length: 12 }, (_, index) => {
      const hour = index + 1;
      const time = clock.format(now + hour * 3600000);
      return new Option(time + " · через " + hour + " ч", String(hour), hour === 3);
    }));
    hourPicker.value = selected;
  }
  refreshHours();
  hourPicker.addEventListener("focus", () => refreshHours(hourPicker.value));

  motion.checked = !matchMedia("(prefers-reduced-motion: reduce)").matches;
  scene.setMotion(motion.checked);
  motion.addEventListener("change", () => scene.setMotion(motion.checked));

  function syncSource() {
    const fromCatalog = form.elements.source.value === "catalog";
    $("#upload-fields").hidden = fromCatalog;
    $("#forecast-location").hidden = fromCatalog;
    $("#catalog-field").hidden = !fromCatalog;
    feedback(note);
    if (fromCatalog && !places.length) loadPlaces();
  }
  form.querySelectorAll("[name=source]").forEach(radio => radio.addEventListener("change", syncSource));
  file.addEventListener("change", () => {
    $("#file-label").textContent = file.files[0]?.name || "Загрузить фото";
    feedback(note);
  });

  function updatePlaceOptions() {
    const previous = placeChoice.value;
    placeChoice.replaceChildren(new Option(places.length ? "Выберите место" : "В каталоге пока нет фото", ""));
    places.forEach(place => placeChoice.add(new Option(place.title, place.id)));
    if (places.some(place => place.id === previous)) placeChoice.value = previous;
  }

  async function loadPlaces() {
    try {
      places = await request("/weather/places");
      updatePlaceOptions();
    } catch (error) {
      feedback(note, error.message);
    }
  }

  async function loadCatalog() {
    catalogRequest?.abort();
    catalogRequest = new AbortController();
    const grid = $("#catalog-grid");
    const status = $("#catalog-status");
    grid.replaceChildren();
    feedback(status, "Загружаем места…", "status");
    try {
      const items = await request("/weather/places?q=" + encodeURIComponent(searchBox.value.trim()), { signal: catalogRequest.signal });
      feedback(status, items.length ? "" : searchBox.value.trim() ? "По этому названию ничего не найдено." : "После модерации снимки появятся здесь.", "status");
      for (const place of items) {
        const card = document.createElement("article");
        card.className = "place-card";
        const photo = document.createElement("img");
        photo.src = "/weather/places/" + encodeURIComponent(place.id) + "/image";
        photo.alt = "";
        photo.loading = "lazy";
        const title = document.createElement("h3");
        title.textContent = place.title;
        const button = document.createElement("button");
        button.type = "button";
        button.className = "button secondary";
        button.textContent = "Прогноз для места";
        button.addEventListener("click", () => {
          if (!places.some(item => item.id === place.id)) places.push(place);
          updatePlaceOptions();
          form.elements.source.value = "catalog";
          placeChoice.value = place.id;
          syncSource();
          window.location.hash = "forecast";
        });
        card.append(photo, title, button);
        grid.append(card);
      }
    } catch (error) {
      if (error.name !== "AbortError") feedback(status, error.message);
    }
  }
  searchBox.addEventListener("input", () => {
    catalogRequest?.abort();
    clearTimeout(catalogTimer);
    catalogTimer = setTimeout(loadCatalog, 250);
  });

  function selectedFrame() {
    return result.frames[Number(hourSlider.value) - 1];
  }

  function showFrame() {
    if (!result) return;
    const frame = selectedFrame();
    const forecast = frame.forecast;
    const { rain_mm: rain, snow_cm: snow } = frame.scene;
    const aiFrame = aiFrames.get(forecast.time);
    if (picture === "ai" && !aiFrame) picture = "projection";
    const source = "data:image/jpeg;base64," + (picture === "ai" ? aiFrame : result.original);
    if (image.getAttribute("src") !== source) image.src = source;
    image.alt = picture === "original" ? "Исходный снимок места" : "Визуализация погоды по прогнозу";
    scene.show(picture === "projection" ? frame : null);
    $("#show-original").setAttribute("aria-pressed", String(picture === "original"));
    $("#show-projection").setAttribute("aria-pressed", String(picture === "projection"));
    $("#result-engine").textContent = {
      original: "Исходный снимок", projection: "Модель погоды", ai: "AI-кадр",
    }[picture];
    $("#result-place").textContent = result.title;
    $("#result-time").textContent = new Date(forecast.time).toLocaleString("ru-RU", { dateStyle: "long", timeStyle: "short" });
    $("#result-temperature").textContent = number.format(forecast.temperature_2m) + " °C";
    $("#result-condition").textContent = frame.condition;
    const precipitation = [rain && "Дождь " + number.format(rain) + " мм", snow && "Снег " + number.format(snow) + " см"].filter(Boolean);
    $("#result-precipitation").textContent = precipitation.join(" · ") || "0 мм";
    const direction = forecast.wind_direction_10m == null ? "" :
      " " + compass[Math.round(forecast.wind_direction_10m / 45) % compass.length];
    $("#result-wind").textContent = forecast.wind_speed_10m == null ? "Нет данных" :
      number.format(forecast.wind_speed_10m) + " км/ч" + direction +
      (forecast.wind_gusts_10m > forecast.wind_speed_10m + 2 ? " · порывы " + number.format(forecast.wind_gusts_10m) : "");
    $("#timeline-offset").textContent = frame.hours + " ч";
    hourSlider.setAttribute("aria-valuetext", "+" + frame.hours + " ч, " + frame.condition);
    aiButton.textContent = aiFrame ? "Показать AI-кадр" : "Сгенерировать AI-кадр";
    aiButton.setAttribute("aria-pressed", String(picture === "ai"));
  }

  function stopPlayback() {
    clearInterval(playback);
    playback = 0;
    playButton.textContent = "Проиграть";
  }

  function setPicking(value) {
    pickFoliage = value;
    stage.classList.toggle("picking", value);
    foliageButton.setAttribute("aria-pressed", String(value));
    foliageButton.textContent = value ? "Отменить выбор" : foliageMarked ? "Убрать отметку дерева" : "Указать дерево для эффекта ветра";
  }

  function setPicture(value) {
    stopPlayback();
    if (pickFoliage) {
      setPicking(false);
      feedback($("#scene-note"));
    }
    picture = value;
    showFrame();
  }

  $("#show-original").addEventListener("click", () => setPicture("original"));
  $("#show-projection").addEventListener("click", () => setPicture("projection"));
  hourSlider.addEventListener("input", () => {
    feedback(aiMessage);
    setPicture("projection");
  });
  playButton.addEventListener("click", () => {
    if (playback) {
      stopPlayback();
      return;
    }
    setPicture("projection");
    if (Number(hourSlider.value) === result.frames.length) {
      hourSlider.value = "1";
      showFrame();
    }
    playButton.textContent = "Пауза";
    playback = setInterval(() => {
      hourSlider.value = String(Number(hourSlider.value) + 1);
      showFrame();
      if (Number(hourSlider.value) === result.frames.length) stopPlayback();
    }, 1150);
  });
  foliageButton.addEventListener("click", () => {
    if (pickFoliage || foliageMarked) {
      foliageMarked = false;
      setPicking(false);
      scene.setFoliage(null);
      feedback($("#scene-note"));
      return;
    }
    setPicture("projection");
    setPicking(true);
    feedback($("#scene-note"), "Нажмите на крону дерева на фото. Движение приблизительное.", "status");
  });
  stage.addEventListener("click", event => {
    if (!pickFoliage || !image.naturalWidth) return;
    const bounds = image.getBoundingClientRect();
    const x = (event.clientX - bounds.left) / bounds.width;
    const y = (event.clientY - bounds.top) / bounds.height;
    if (x < 0 || x > 1 || y < 0 || y > 1) return;
    foliageMarked = true;
    setPicking(false);
    scene.setFoliage({ x, y });
    feedback($("#scene-note"), "Дерево отмечено. Движение зависит от силы ветра и настройки анимации.", "status");
  });

  async function generateFrame() {
    if (!result || !sourceData || aiRequest) return;
    const frame = selectedFrame();
    if (aiFrames.has(frame.forecast.time)) {
      setPicture("ai");
      return;
    }
    stopPlayback();
    const data = new FormData();
    for (const [key, value] of sourceData) data.set(key, value);
    data.set("hours", frame.hours);
    data.set("expected_time", frame.forecast.time);
    data.set("image_engine", "ai");
    aiRequest = new AbortController();
    aiButton.disabled = true;
    feedback(aiMessage, "Генерируем кадр для +" + frame.hours + " ч…", "status");
    try {
      const response = await request("/weather/forecast", { method: "POST", body: data, signal: aiRequest.signal });
      aiFrames.set(frame.forecast.time, response.image);
      if (selectedFrame() === frame) setPicture("ai");
      feedback(aiMessage, "Кадр для +" + frame.hours + " ч готов.", "status");
    } catch (error) {
      if (error.status === 401) sessionExpired();
      else if (error.name !== "AbortError") feedback(aiMessage, error.message);
    } finally {
      aiRequest = null;
      aiButton.disabled = false;
    }
  }
  aiButton.addEventListener("click", generateFrame);

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (forecastRequest) return;
    feedback(note);
    const data = new FormData();
    const requestedHour = hourPicker.value;
    if (form.elements.source.value === "catalog") {
      if (!placeChoice.value) {
        feedback(note, "Выберите место из каталога.");
        placeChoice.focus();
        return;
      }
      data.set("place_id", placeChoice.value);
    } else {
      const photo = file.files[0];
      if (!validFile(photo)) {
        feedback(note, "Выберите JPEG, PNG или WebP до 8 МБ.");
        file.focus();
        return;
      }
      const point = location.read();
      if (!point) return;
      Object.entries(point).forEach(([key, value]) => data.set(key, value));
      data.set("file", photo);
    }
    if (!requireAccount()) return;
    aiRequest?.abort();
    stopPlayback();
    const button = $("#forecast-submit");
    button.disabled = true;
    feedback(note, "Получаем почасовой прогноз…", "status");
    forecastRequest = new AbortController();
    try {
      result = await request("/weather/timeline", { method: "POST", body: data, signal: forecastRequest.signal });
      sourceData = data;
      aiFrames.clear();
      feedback(aiMessage);
      foliageMarked = false;
      setPicking(false);
      scene.setFoliage(null);
      feedback($("#scene-note"));
      hourSlider.value = requestedHour;
      $("#result-engine").hidden = false;
      $("#result-empty").hidden = true;
      $("#result-content").hidden = false;
      setPicture("original");
      feedback(note);
      if (matchMedia("(max-width: 790px)").matches) $("#result-heading").scrollIntoView({ block: "start" });
      await Promise.all([generateFrame(), defense.run()]);
    } catch (error) {
      if (error.status === 401) sessionExpired();
      else if (error.name !== "AbortError") {
        feedback(note, error.message);
      }
    } finally {
      forecastRequest = null;
      button.disabled = false;
    }
  });

  async function loadContributions() {
    if (!authenticated) return;
    contributionsRequest?.abort();
    contributionsRequest = new AbortController();
    const list = $("#contribution-list");
    const status = $("#contributions-status");
    const labels = { pending: "На проверке", approved: "Опубликовано", rejected: "Отклонено" };
    try {
      const data = await request("/weather/contributions/me", { signal: contributionsRequest.signal });
      $("#contribution-points").textContent = data.points + " баллов";
      list.replaceChildren();
      feedback(status, data.photos.length ? "" : "Вы ещё не отправляли фото.", "status");
      for (const photo of data.photos) {
        const row = document.createElement("li");
        const title = document.createElement("strong");
        title.textContent = photo.title;
        const tag = document.createElement("span");
        tag.className = "tag";
        tag.textContent = labels[photo.status] || photo.status;
        row.append(title, tag);
        list.append(row);
      }
    } catch (error) {
      if (error.status === 401) sessionExpired();
      else if (error.name !== "AbortError") feedback(status, error.message);
    }
  }

  contributionForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (contributionRequest || !authenticated) return;
    const message = $("#contribution-message");
    const point = contributionLocation.read();
    if (!point) return;
    const data = new FormData(contributionForm);
    if (!validFile(data.get("file"))) {
      feedback(message, "Выберите JPEG, PNG или WebP до 8 МБ.");
      return;
    }
    data.set("latitude", point.latitude);
    data.set("longitude", point.longitude);
    const button = $("button[type=submit]", contributionForm);
    button.disabled = true;
    contributionRequest = new AbortController();
    feedback(message, "Отправляем фото…", "status");
    try {
      const photo = await request("/weather/places", { method: "POST", body: data, signal: contributionRequest.signal });
      contributionForm.reset();
      contributionLocation.reset();
      feedback(message, photo.status === "approved" ? "Фото уже опубликовано." : "Фото отправлено на проверку.", "status");
      loadContributions();
    } catch (error) {
      if (error.status === 401) sessionExpired();
      else if (error.name !== "AbortError") feedback(message, error.message);
    } finally {
      contributionRequest = null;
      button.disabled = false;
    }
  });

  onAccount(account => {
    authenticated = Boolean(account);
    $("#contributions-guest").hidden = authenticated;
    $("#contributions-workspace").hidden = !authenticated;
    if (authenticated && window.location.hash === "#contributions") loadContributions();
    if (!authenticated) {
      forecastRequest?.abort();
      aiRequest?.abort();
      stopPlayback();
      scene.show(null);
      sourceData = null;
      aiFrames.clear();
      contributionRequest?.abort();
      contributionsRequest?.abort();
      result = null;
      $("#result-content").hidden = true;
      $("#result-empty").hidden = false;
      $("#result-engine").hidden = true;
      $("#result-image").removeAttribute("src");
      $("#contribution-list").replaceChildren();
      $("#contribution-points").textContent = "";
      form.reset();
      contributionForm.reset();
      location.reset();
      contributionLocation.reset();
      $("#file-label").textContent = "Загрузить фото";
      syncSource();
      feedback($("#contribution-message"));
    }
  });
  document.addEventListener("weather:page", ({ detail }) => {
    scene.setVisible(detail === "forecast");
    if (detail !== "forecast") stopPlayback();
    if (detail === "catalog") loadCatalog();
    if (detail === "contributions") loadContributions();
  });
}
