# Общие лимиты поисковых циклов — аудит 24.12

Пользователь уточнил общую задачу: увеличить число циклов для разных потоков. Проверен фактический production runtime: resource_profiles overrides пусты; preview ограничен одним циклом, production — двумя во всех режимах качества. Бюджет цикла независим от оставшихся provider requests, поэтому после первого preview-цикла repair блокируется, даже когда остались два API-запроса.

Карта: resource_policy.limits_for → production_operations.start (снимок трёх бюджетов в БД) → resource_search_repair.repair (проверяет cycles/queries/provider до AI) → resource_discovery (резервирует цикл и каждый запрос). Одна явная попытка repair и остановки FILTER_COLLAPSE/NO_PROGRESS независимы от default max_search_cycles.

План общего изменения: новые preview-операции получают два цикла; production — три. Лимиты запросов YouTube, quota units, AI, стоимости и обработки сохраняются. Preview после исходных 2 search + 1 metadata может потратить остаток только на 1 search + 1 metadata; backend уже сужает repair до оставшегося бюджета. Дополнительный цикл не означает автоматическое повторение неудачного плана.

Существующие бюджеты — сохранённые снимки; их не менять и не обнулять массово. Действующие/остановленные операции не возобновлять. Тесты использовать на нейтральных fixtures без сети и платного AI: новые defaults, явные overrides, сохранение прежних бюджетов/расхода, допуск одного ограниченного repair, отказ после исчерпания общего API-бюджета.

## Реализация и проверки

В resource_policy.py изменены только два default значения: preview max_search_cycles 1→2, non-preview 2→3. Общие caps остались 4 поисковых/5 provider requests для preview и 8 поисковых/12 provider requests для non-preview. AI/стоимость/processing без изменений. Явные ограничения операции либо настроенного profile имеют прежний приоритет; нулевой или меньший cap не обходится.

Восемь выбранных локальных тестов (новый модуль и прежняя проверка hard cap) после исправления нейтральной fixture прошли отдельными прогонами: семь исходных PASS и исправленный integration PASS. Полный isolated candidate image: 80 passed, network none, платные ключи пустые. Проверяется реальный SQL budget ledger: после первого цикла с тремя API calls repair выбирает одну новую query, второй цикл расходует оставшиеся два calls; шестой блокируется до I/O. Тест прежнего исчерпанного cap теперь явно задаёт max_search_cycles=1 и продолжает запрещать AI repair до его оплаты.

Проверены реальные production defaults перед изменением: overrides пусты, schema 0047; workspace resource_policy.py совпадал с runtime. Выпускается только этот один модуль поверх nerra-legacy-resource-guard:20261224; frontend и схемы не меняются. Тесты не создавали реальных creative/search операций на production.

## Установка

Backend nerra-search-cycles:20261224 установлен на app/poster staging и production. В обоих окружениях actual smoke подтвердил preview=2 и non-preview=3 для ECONOMY/BALANCED/MAX_QUALITY, прежние caps 5/12 provider requests и preview AI cost 0.5. Внешних вызовов smoke — 0. На staging AI/scheduler остались выключены.

Перед обслуживанием проверены schema 0047, отсутствие активных публикаций/рендеров/jobs и телефонных задач; production phone locks удерживались на время установки. Резервные копии DB проверены pg_restore --list вне репозиториев в /var/backups/nerra/search-cycles-20261224/{stage,prod}. Сверены runtime hashes и только один source file.

После установки совпали дайджесты существующих budget limits/used JSON — старые операции не изменены. Stage: 503 media, 4213 FlowItem; production: 598 media, 7434 FlowItem сохранены. Frontend/ключи/аккаунты/прокси/approval policy без изменений. Операции не запускались, лимиты API/AI/стоимости не повышались, прежняя одна ручная попытка repair и остановки без прогресса сохранены. Общие новые defaults не следует выдавать за изменение budget snapshot уже созданной операции.
