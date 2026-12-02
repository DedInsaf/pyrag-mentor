import { $, feedback, request } from "./app.js";

const json = (body, signal) => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
  signal,
});

function logItem(title, message) {
  const item = document.createElement("article");
  const heading = document.createElement("strong");
  const detail = document.createElement("p");
  heading.textContent = title;
  detail.textContent = message;
  item.append(heading, detail);
  return item;
}

function stepText(step) {
  if (step.agent === "Validator") {
    return [step.passed ? "Проверка пройдена." : "Обнаружена ошибка.", ...step.errors, ...step.warnings].join(" ");
  }
  if (step.agent === "Critic") {
    return step.failed ? "Оценка недоступна." : ["Оценка " + step.score + " из 10.", ...(step.suggestions || [])].join(" ");
  }
  if (step.agent === "Editor") {
    return step.failed ? "Ошибка редактирования." : step.changed ? "Текст исправлен." : "Правка не применена.";
  }
  if (step.agent === "Supervisor") {
    const state = step.editor_rolled_back ? "Правка отменена." : step.final_passed ? "Проверка завершена." : "Требуется проверка.";
    return state + " Итераций: " + step.iterations + " · " + step.stopped_reason;
  }
  return JSON.stringify(step);
}

export function initializeDefense({ readForecast, requireAccount, sessionExpired, onAccount }) {
  const log = $("#agent-log");
  const runButton = $("#run-text");
  const draftForm = $("#draft-form");
  const draft = $("#forecast-draft");
  const runStatus = $("#text-run-status");
  const summary = $("#text-run-summary");
  const result = $("#text-result");
  const reviewList = $("#review-list");
  const reviewStatus = $("#review-status");
  const reload = $("#reload-reviews");
  let textRequest;
  let reviewRequest;
  let moderator = false;

  function showResult(data, point) {
    summary.textContent = data.mode + " · " + data.engine_used + (data.cached ? " · из кэша" : "");
    summary.hidden = false;
    result.textContent = data.description;
    result.hidden = false;
    const entries = [
      logItem("Входные данные", point.title + ", через " + point.hours + " ч · " + data.mode),
      logItem("Контекст", data.context.length ? "Материалов найдено: " + data.context.length : "Для этого запроса контекст не найден или отключён."),
      ...data.reasoning_log.map(step => logItem(step.agent, stepText(step))),
    ];
    if (!data.reasoning_log.length) entries.push(logItem("Проверка", "В этом режиме агенты отключены."));
    if (data.review_id) entries.push(logItem("HITL", "Прогноз отправлен в очередь ручной проверки."));
    log.replaceChildren(...entries);
    log.scrollTop = 0;
    $("#agent-log-raw").textContent = JSON.stringify(data.reasoning_log, null, 2);
    $("#raw-log-detail").hidden = !data.reasoning_log.length;
    $("#context-detail").hidden = !data.context.length;
    $("#agent-context").replaceChildren(...data.context.map(source => {
      const item = document.createElement("li");
      item.textContent = source;
      return item;
    }));
  }

  async function run(draftText, showLog = false) {
    if (textRequest || !requireAccount("Войдите, чтобы проверить прогноз и увидеть журнал.")) return;
    const point = readForecast();
    if (!point) return;
    const controller = new AbortController();
    textRequest = controller;
    const draftButton = $("button[type=submit]", draftForm);
    runButton.disabled = draftButton.disabled = true;
    feedback(runStatus, "Получаем прогноз и проверяем текст…", "status");
    if (showLog) $("#agent-workspace").scrollIntoView({ block: "start" });
    try {
      const data = await request("/weather/explain", json({
        ...point,
        mode: $("#forecast-mode").value,
        engine: $("#forecast-engine").value,
        draft: draftText,
      }, controller.signal));
      if (controller.signal.aborted) return;
      showResult(data, point);
      feedback(runStatus, "Текст и журнал готовы.", "status");
      if (data.review_id) loadReviews();
    } catch (error) {
      if (error.status === 401) sessionExpired();
      else if (error.name !== "AbortError") feedback(runStatus, error.message);
    } finally {
      textRequest = null;
      runButton.disabled = draftButton.disabled = false;
    }
  }

  function reviewCard(review) {
    const form = document.createElement("form");
    form.className = "review-card stack";
    const heading = document.createElement("h3");
    const original = document.createElement("p");
    const label = document.createElement("label");
    const input = document.createElement("textarea");
    const buttons = document.createElement("div");
    const submit = document.createElement("button");
    const reject = document.createElement("button");
    const errorNote = document.createElement("p");
    heading.textContent = review.question;
    original.className = "review-original";
    original.textContent = "Черновик: " + review.draft;
    label.textContent = "Ручной ответ";
    input.rows = 3;
    input.minLength = 5;
    input.maxLength = 4000;
    input.required = true;
    label.append(input);
    buttons.className = "defense-actions";
    submit.className = "button primary small";
    submit.type = "submit";
    submit.textContent = "Сохранить ответ";
    reject.className = "button secondary small";
    reject.type = "button";
    reject.textContent = "Отклонить";
    errorNote.className = "feedback";
    errorNote.setAttribute("role", "status");
    errorNote.hidden = true;
    buttons.append(submit, reject);
    form.append(heading, original, label, buttons, errorNote);

    async function decide(action) {
      if (!moderator || submit.disabled) return;
      const text = input.value.trim();
      if (action === "confirm" && text.length < 5) {
        feedback(errorNote, "Напишите хотя бы 5 символов.");
        return;
      }
      submit.disabled = reject.disabled = true;
      try {
        const path = "/hitl/uncertain/" + encodeURIComponent(review.id) + "/" + action;
        await request(path, action === "confirm" ? json({ text }) : { method: "POST" });
        await loadReviews(action === "confirm" ? "Ответ сохранён в архиве." : "Черновик отклонён.");
      } catch (error) {
        if (error.status === 401) sessionExpired();
        else feedback(errorNote, error.status === 404 ? "Черновик уже обработан. Обновите очередь." : error.message);
      } finally {
        submit.disabled = reject.disabled = false;
      }
    }
    form.addEventListener("submit", event => { event.preventDefault(); decide("confirm"); });
    reject.addEventListener("click", () => decide("reject"));
    return form;
  }

  async function loadReviews(message = "") {
    if (!moderator) return;
    reviewRequest?.abort();
    const controller = new AbortController();
    reviewRequest = controller;
    reload.disabled = true;
    feedback(reviewStatus, "Загружаем очередь…", "status");
    try {
      const data = await request("/hitl/uncertain", { signal: controller.signal });
      if (controller.signal.aborted) return;
      reviewList.replaceChildren(...data.forecasts.map(reviewCard));
      const count = data.forecasts.length;
      feedback(reviewStatus, [message, count ? "Черновиков на проверке: " + count : "Очередь пуста."].filter(Boolean).join(" "), "status");
    } catch (error) {
      if (error.status === 401) sessionExpired();
      else if (error.name !== "AbortError") feedback(reviewStatus, error.message);
    } finally {
      if (reviewRequest === controller) reload.disabled = false;
    }
  }

  $("#sample-draft").addEventListener("click", () => {
    $("#forecast-mode").value = "tm_hybrid_critic";
    $("#forecast-engine").value = "rules";
    draft.value = "Погода хорошая.";
    draft.focus();
  });
  draftForm.addEventListener("submit", event => {
    event.preventDefault();
    if (draft.value.trim()) run(draft.value.trim());
  });
  runButton.addEventListener("click", () => run(undefined, true));
  reload.addEventListener("click", () => loadReviews());
  onAccount(account => {
    moderator = account?.role === "editor" || account?.role === "admin";
    reload.hidden = !moderator;
    if (moderator) loadReviews();
    else {
      reviewRequest?.abort();
      reviewList.replaceChildren();
      feedback(reviewStatus, "Войдите под аккаунтом редактора, чтобы проверить прогнозы.", "status");
    }
    if (!account) {
      textRequest?.abort();
      log.replaceChildren(logItem("Журнал пуст", "Войдите и запустите прогноз."));
      summary.hidden = result.hidden = $("#raw-log-detail").hidden = $("#context-detail").hidden = true;
      feedback(runStatus);
    }
  });
  return { run };
}
