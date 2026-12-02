import { initializeWeather } from "./weather.js";

export const $ = (selector, root = document) => root.querySelector(selector);

const TOKEN_KEY = "pyrag_access_token";
const auth = $("#auth-dialog");
let token = sessionStorage.getItem(TOKEN_KEY);
let account = null;
let register = false;
let authRequest;
const listeners = [];

const authMessages = new Map([
  ["Incorrect email or password", "Проверьте почту и пароль."],
  ["Invalid credentials", "Проверьте почту и пароль."],
  ["Email already registered", "Эта почта уже зарегистрирована."],
  ["Username already taken", "Это имя пользователя уже занято."],
  ["User already exists", "Аккаунт с такими данными уже существует."],
  ["Inactive user", "Этот аккаунт отключён."],
]);

export function feedback(element, message = "", kind = "error") {
  element.textContent = message;
  element.dataset.kind = kind;
  element.hidden = !message;
}

export async function request(path, options = {}) {
  const headers = new Headers(options.headers);
  if (token) headers.set("Authorization", "Bearer " + token);
  let response;
  try {
    response = await fetch(path, { ...options, headers });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new Error("Нет связи с приложением. Проверьте подключение и попробуйте снова.");
  }
  const data = await response.json().catch(() => ({}));
  if (response.ok) return data;
  const detail = data.detail;
  const error = new Error(
    (typeof detail === "string" && (authMessages.get(detail) || detail)) ||
    (response.status === 422 ? "Проверьте значения полей." : "Запрос не выполнен. Попробуйте ещё раз.")
  );
  error.status = response.status;
  throw error;
}

function refreshAccount() {
  $("#sign-in").hidden = Boolean(account);
  $("#account-menu").hidden = !account;
  $("#account-name").textContent = account?.username || "";
  $("#account-email").textContent = account?.email || "";
  listeners.forEach(listener => listener(account));
}

function showAuthForm() {
  $("#login-form").hidden = register;
  $("#register-form").hidden = !register;
  $("#auth-title").textContent = register ? "Создать аккаунт" : "Войти";
  $("#switch-auth").textContent = register ? "Уже есть аккаунт? Войти" : "Создать аккаунт";
  feedback($("#auth-message"));
}

function openAuth(context = "") {
  register = false;
  showAuthForm();
  feedback($("#auth-context"), context, "status");
  if (!auth.open) auth.showModal();
}

function signOut() {
  token = null;
  account = null;
  sessionStorage.removeItem(TOKEN_KEY);
  $("#account-menu").open = false;
  refreshAccount();
}

$("#sign-in").addEventListener("click", () => openAuth());
$("#sign-out").addEventListener("click", signOut);
$("#contributions-sign-in").addEventListener("click", () => openAuth("Войдите, чтобы добавить фото."));
$(".dialog-close", auth).addEventListener("click", () => auth.close());
auth.addEventListener("close", () => {
  authRequest?.abort();
  auth.querySelectorAll("form").forEach(form => form.reset());
});
$("#switch-auth").addEventListener("click", () => {
  if (authRequest) return;
  register = !register;
  showAuthForm();
  $(register ? "#register-form input" : "#login-form input").focus();
});

for (const [form, path] of [
  [$("#login-form"), "/auth/login"],
  [$("#register-form"), "/auth/register"],
]) {
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (authRequest) return;
    const button = $("button[type=submit]", form);
    button.disabled = true;
    authRequest = new AbortController();
    const body = Object.fromEntries(new FormData(form));
    if (path === "/auth/register" && (!/\p{Lu}/u.test(body.password) || !/\p{Nd}/u.test(body.password) || new TextEncoder().encode(body.password).length > 72)) {
      feedback($("#auth-message"), "Добавьте заглавную букву и цифру. Пароль должен занимать до 72 байт.");
      authRequest = null;
      button.disabled = false;
      return;
    }
    try {
      const data = await request(path, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body),
        signal: authRequest.signal,
      });
      token = data.access_token;
      account = data;
      sessionStorage.setItem(TOKEN_KEY, token);
      refreshAccount();
      auth.close();
    } catch (error) {
      if (error.name !== "AbortError") feedback($("#auth-message"), error.message);
    } finally {
      authRequest = null;
      button.disabled = false;
    }
  });
}

const pages = new Set(["forecast", "catalog", "contributions"]);
let activePage;
function navigate() {
  const hash = location.hash.slice(1);
  const next = pages.has(hash) ? hash : "forecast";
  if (next === activePage) return;
  activePage = next;
  document.querySelectorAll("[data-page]").forEach(section => {
    section.hidden = section.dataset.page !== next;
  });
  document.querySelectorAll("[data-nav]").forEach(link => {
    if (link.dataset.nav === next) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  document.dispatchEvent(new CustomEvent("weather:page", { detail: next }));
  window.scrollTo(0, 0);
}

initializeWeather({
  requireAccount(context = "Войдите, чтобы получить прогноз по фото.") {
    if (account) return true;
    openAuth(context);
    return false;
  },
  sessionExpired() {
    signOut();
    openAuth("Сеанс завершился. Войдите снова.");
  },
  onAccount(listener) { listeners.push(listener); },
});
window.addEventListener("hashchange", navigate);
navigate();
if (token) {
  request("/auth/me").then(user => {
    account = user;
    refreshAccount();
  }).catch(error => {
    if (error.status === 401 || error.status === 404) signOut();
  });
}
