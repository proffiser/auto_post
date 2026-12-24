# Автокреативы: просмотр сохранённых результатов запуска

## Аудит

Пользователь не видит найденные материалы при нуле готовых preview. Основная
проекция content оставляет VARIANT и некоторые recovery IDEA; обычные кандидаты,
метаданные, пропущенные/отклонённые проверки не попадают в карточки. Studio
медиатека скрывает quarantine assets, её общий file endpoint не допускает их
к использованию. Resource panel показывает только счётчики и причину остановки.

Сохранённые CreativeSearchRun.result_json.candidateIds, operation.seenProviderIds,
FlowItem и VideoSuitabilityAnalysis содержат сведения, достаточные для read-only
просмотра. Доступный локальный исходник не означает готовность монтажа или права
на публикацию. Просмотр не должен запускать повторный provider search/AI/download.

## Реализация

Добавлены owner-scoped GET endpoints списка кандидатов операции и просмотра её
сохранённого видеофайла. Membership берётся из снимков операции/SearchRun и ссылок
её FlowItem, дополнительно проверяется владелец кандидата и файла. Список включает
повторно найденные материалы с отметкой истории. История позднейших проверок не
выдаётся за новое решение этой операции; Video Gate выбирается по сохранённому
brief hash. Старые/удалённые файлы обозначаются как недоступные, не скачиваются.

В Resource panel раздел «Найденные материалы»: название, канал, длительность,
просмотры, статус, причины, ссылка на источник. Источник можно открыть в video
modal, если файл уже существует. Это отдельный read-only доступ для инспекции:
quarantine, решения Gate, approval, rights, ordinary Studio guards не меняются.
Файл отдаётся private/no-store, поддерживает Range. Нет новых publish, approve,
recovery или generation actions. Опрос списка выполняет только GET.

Изменены два backend модуля resource_views/resource_control и один frontend
ProductionOperationPanel поверх сверенного runtime. Backend base
nerra-recovery-review:20261224; frontend clean baseline из установленного routing-v2
с сохранёнными профилями production/staging. Другие workspace changes не выпускаются.

## Проверки

49 backend tests passed, один real_ffmpeg scenario deselected; container network
none, платные ключи пустые. Новые проверки: owner isolation, защита от чужого
кандидата даже при ошибочной ссылке, сохранение budget/usage/Gate/quarantine,
read-only file access, ordinary Studio guard, отсутствие файла, pagination,
историческая membership после обновления item. Оба TypeScript/Vite профиля собраны.

Staging установлен: backend nerra-candidate-results:20261225, frontend
nerra-candidate-results-stage-web:20261225; schema0047 и прежние503 media/4213
FlowItem/budget digests сохранены. Actual Chrome probe на временной нейтральной
fixture: две карточки, source Range206, video readyState>=1/duration2с, browser
errors0/mutations0, расходы/карантин не изменились. Fixture DB rows и её отдельный
silent video удалены после проверки. Bundled Playwright Chromium не поддержал
H264 (DEMUXER_ERROR_NO_SUPPORTED_STREAMS); channel=chrome на установленном
Google Chrome подтвердил просмотр. Это различие тестовых браузеров, не правка
кодека пользовательских исходников.

Первый production install прошёл проверки и записал installed receipt, затем
обрыв SSH при печати отчёта вызвал обработчик rollback. Фактические старые images
и healthy сервис проверены до повтора; нельзя считать первый receipt доказательством
установленной версии. Повтор выполняется отдельно от SSH-соединения, отчёт вынесен
из rollback block; используются отдельные backups ...candidate-results-20261225-retry1.

Финальная production установка подтверждена отдельно: backend/poster
nerra-candidate-results:20261225, frontend nerra-candidate-results-web:20261225.
Schema0047, 603 media, 7595 FlowItem и digest всех прежних budget limits/used
сохранены. Установка дождалась окончания фоновой телефонной задачи; работавшие
публикации и обработки не прерывались. Backup retry1 проверен pg_restore.

Actual production Chrome probe прошёл на существующем автопотоке: API возвращает
50 материалов, первая страница показывает20 карточек, сохранённый реальный
исходник открывается (235.45с), Range206, browser errors0/mutations0. Budget
snapshot до/после совпал, внешний поиск/AI/download probe не запускал. Quarantine
и отклонения не снимались. Скриншоты и квитанции только в ignored stage-deploy
и private server .deploy; аккаунтные данные/токены в документы не переносились.

Пользователю: обновить SPA, на «Обзоре» раскрыт блок «Найденные материалы» под
resource counters. Есть страницы, причины отсева, оригинальная ссылка и просмотр
скачанного исходника. Это наблюдаемость прежних запусков, не создание новых
готовых preview и не исправление тематического поиска/использования примеров.
