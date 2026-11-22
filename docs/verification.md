# Инструкция для защиты «Погода в кадре»

Проект адаптирует [12 этапов курса](https://github.com/CodeHunterOfficial/ArabovMKDeep/tree/main/IIRSI/Project) к прогнозу погоды. Откройте главную, загрузите фото улицы, выберите город и прокрутите шкалу от +1 до +12 часов. Для дождливого часа нажмите «Сгенерировать вид улицы» и сравните фото с оригиналом. Покажите мокрый асфальт и отражения. Результат — иллюстрация прогноза, мелкие детали исходного кадра могут измениться.

## Подготовка

В корне проекта запустите:

```bash
poetry install
cp -n .env.example .env
poetry run python run.py
```

На [главной](http://127.0.0.1:8000/) зарегистрируйте автора и редактора. Назначьте роль командой `poetry run python -m scripts.weather_role editor@example.org editor`, подставив почту редактора, затем войдите заново. Для кабинета запустите `poetry run streamlit run streamlit_app/app.py --server.port 8501` в другом терминале и откройте [Streamlit](http://127.0.0.1:8501/). Для генерации фотографии заранее загрузите FLUX по [README](../README.md#бесплатное-нейросетевое-редактирование-на-mac). Прогноз использует Open-Meteo, редактирование снимка выполняется на Mac.

Для Docker остановите локальные API и Streamlit, чтобы освободить порты. Скопируйте `infrastructure/.env.example` в `infrastructure/.env` и замените шаблон `JWT_SECRET_KEY` на собственный случайный секрет. Например, его можно сгенерировать через `openssl rand -hex 32`. Значения секретов во время защиты не показывайте.

```bash
dc() { docker compose --env-file infrastructure/.env -f infrastructure/docker-compose.yml "$@"; }
dc up --build -d
dc ps
curl -fsS http://127.0.0.1:8080/health
```

## Три агента

```bash
poetry run python -m scripts.demo_weather_agents
```

1. [Validator](../backend/agents/validator.py) проверяет структуру черновика. В первом сценарии он находит слишком короткий ответ.
2. [Critic](../backend/agents/critic.py) оценивает текст от 0 до 10 и даёт рекомендации.
3. [Editor](../backend/agents/editor.py) исправляет текст по замечаниям.
4. [Supervisor](../backend/agents/supervisor.py) запускает повторную проверку. Первый сценарий заканчивается улучшением с 4 до 9. Во втором Critic также ставит 9, но Validator отклоняет короткую правку. Supervisor восстанавливает предыдущую версию и пишет `rollback_regression`.

Скрипт вызывает классы проекта с фиксированными ответами языковой модели, поэтому работает бесплатно и воспроизводимо. Для живого прогона выберите в кабинете «Сравнение режимов» → `huggingface` → `agents_only` → «Как получен результат». В `reasoning_log` видны вызванные агенты. Editor может пропуститься, если исправлений не требуется. Движок `rules` использует только Validator.

Открытую текстовую модель можно скачать отдельно:

```bash
HF_HUB_DISABLE_IMPLICIT_TOKEN=1 poetry run hf download Qwen/Qwen2.5-0.5B-Instruct
```

Установите `HF_MODEL=Qwen/Qwen2.5-0.5B-Instruct` и `WEATHER_HEALTH_LLM=huggingface` в локальном `.env` для проверки модели в `/health`. В Docker сначала скачайте модель в именованный том командой `dc exec app hf download Qwen/Qwen2.5-0.5B-Instruct`. Затем включите те же переменные в `infrastructure/.env` и примените конфигурацию через `dc up -d`. В режиме без текстовой модели оставьте `WEATHER_HEALTH_LLM=disabled`.

## Этапы

| № | Как показать | Результат |
|---|---|---|
| 1. Окружение | `poetry --version`, `poetry run python scripts/check_setup.py`, `git check-ignore .env infrastructure/.env` | Python 3.12, готовое окружение, оба файла секретов игнорируются. Покажите роли команды после их заполнения в README. |
| 2. Каркас | Откройте `/healthz` и `/docs`, покажите консоль и `logs/pyrag-mentor.log`. На отдельном запуске задайте `DEBUG=false JWT_SECRET_KEY=replace_with_a_long_random_string poetry run python run.py`. | Обычный запуск возвращает 200. Небезопасный секрет останавливает запуск. Файловый лог ротируется в полночь. |
| 3. БД | В тестовой сборке запомните пользователя, выполните `dc stop db`, откройте `/health`, затем `dc start db` и снова войдите. | 503 при остановке БД, 200 после её запуска, пользователь сохранён в томе PostgreSQL. |
| 4. Авторизация | Зарегистрируйтесь, выйдите, попробуйте неправильный пароль, войдите и откройте профиль. | Ошибочный вход отклоняется, правильный открывает профиль. |
| 5. Агенты | Запустите демо выше и покажите строки трёх агентов и итог Supervisor. | Видны успешная правка и откат правки, которую Validator отклонил. |
| 6. Данные | Дважды выполните `poetry run python -m scripts.weather_data import`. Покажите `eval_datasets/manifest.json`. Для генерации выборок используйте `poetry run python -m scripts.weather_data eval`. | 2 976 архивных наблюдений, 560 карточек, повторно `added=0`, 28 выборок для четырёх городов. |
| 7. RAG | В Docker выполните `dc exec app python -m scripts.weather_data import` и `dc exec app celery -A backend.worker.celery_app:app call weather.index`. Покажите контекст `tm_hybrid` в кабинете и `dc logs worker`. | Qdrant получает стабильные UUID. При недоступной Qdrant поиск остаётся на BM25, индексация пишет предупреждение. |
| 8. Модели | На Mac запустите генерацию фото через FLUX. Отдельно покажите локальный `huggingface` в кабинете и поле `llm` в `/health` при включённой проверке. | Фото изменяется локально без токена. Для текстовой модели `/health` возвращает 503, если необходимые веса отсутствуют. |
| 9. API и оценка | Покажите шкалу, «Прогнозы списком», повтор одинакового запроса и команду `poetry run python -m scripts.weather_eval eval_datasets/city_0_10.json`. | 12 часов, повтор даёт `cached: true`, отчёт содержит восемь режимов. Отдельный интеграционный сценарий проверяет пакет из 50 запросов и тайм-аут одного движка. |
| 10. Модерация | Отправьте фото, одобрите его под редактором, проверьте каталог и «Мои вклады». Для текстовой очереди используйте слабый прогноз или покажите сквозной тест ниже. | Одобренный кадр виден всем, автору начислено 10 баллов. Подтверждение добавляет правку в память, сбой записи откатывает обе операции. |
| 11. Celery | Выполните `dc exec app celery -A backend.worker.celery_app:app call weather.memory_stats`, затем `dc logs worker`. Покажите `beat` через `dc ps`. | Worker выполняет задачу. При `dc stop worker` лог содержит `Worker event loop closed`. После показа запустите worker обратно через `dc start worker`. |
| 12. Финальная сборка | Откройте [Nginx](http://127.0.0.1:8080/), [кабинет](http://127.0.0.1:8501/) и запустите сквозной тест. | Восемь сервисов в Compose, вход, прогноз и модерация. Как и локальная FLUX, этапные адаптации описаны в аудите. |

```bash
poetry run pytest
poetry run pytest tests/integration/test_end_to_end.py -v --no-cov
poetry run pytest tests/unit/test_tasks.py -v --no-cov
```

Тест сквозного сценария использует управляемые ответы погодного сервиса и модели. Это позволяет показать тайм-аут, ошибку транзакции и обработку точного часа независимо от погоды и сети. [Отклонения от учебного эталона](requirements-audit.md)
