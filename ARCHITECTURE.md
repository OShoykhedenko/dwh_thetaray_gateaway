# Архитектура проекта: DWH -> ThetaRay Gateway

Этот документ объясняет, что реализовано, почему именно так, и какие решения были приняты осознанно.

---

## Общая схема

```
PostgreSQL (DWH)
  clients + transactions + devicelogins
              |
              v
     v_dailymonitoring          <- SQL VIEW
              |
              v
     Gateway Service (Python)
       main.py                  <- оркестратор (только вызовы модулей)
         |         |         |
     extract.py  sender.py  dwh_writeback.py
     fetch_batch  send_batch  writeback_with_checkpoint
         |                         |
    keyset pagination         single transaction:
    record_key > last_key     UPSERT results +
                              UPDATE checkpoint
```

---

## Модули и зачем каждый

### `main.py` — только оркестрация

Содержит один цикл: fetch → send → writeback+checkpoint → повтор.
Никакой бизнес-логики внутри — только вызовы функций из других модулей.

**Почему так:** main.py легко тестируется через mock. Каждый модуль тестируется отдельно.
Если логика в main — тестировать нечего без поднятия всей инфраструктуры.

---

### `extract.py` — чтение из БД

Функция `fetch_batch(target_date, last_key, batch_size)` читает из `v_dailymonitoring`.

Пагинация через `record_key > last_key ORDER BY record_key LIMIT N` — это keyset pagination.

**Почему не OFFSET:** OFFSET деградирует на больших таблицах (PostgreSQL всё равно читает все предыдущие строки).
Keyset pagination работает за O(log N) через индекс и не теряет строки если данные меняются между батчами.

`record_key` — составной ключ `"<clientid>:<YYYY-MM-DD>"`. Лексикографически упорядочен,
уникален в рамках дня, не меняется при повторных запусках — идеальный cursor.

Psycopg2 возвращает `date` и `Decimal` — они не сериализуются в JSON.
В `extract.py` явно конвертируем: `date -> str`, `Decimal -> float`.

---

### `sender.py` — HTTP клиент с retry

Функция `send_batch(rows, max_retries=3)` отправляет батч в ThetaRay API.

Логика retry:

- **5xx** → ретраится (сервер временно недоступен)
- **4xx** → fatal, без retry (наши данные некорректны, повторять бессмысленно)
- **network error** → ретраится
- **невалидный JSON / неожиданная структура** → fatal, без retry

Задержка между попытками: `sleep(1.0 * attempt)` — линейный backoff.

**Почему не экспоненциальный с jitter:** для одиночного процесса (один DAG запуск в сутки)
линейного достаточно. Jitter нужен при множестве параллельных инстансов чтобы не долбить
API одновременно (thundering herd). Здесь один процесс — проблемы нет.

---

### `dwh_writeback.py` — запись результатов + checkpoint

Содержит три публичные функции:

**`writeback(results)`** — обычный UPSERT в `thetaray_results`.
Используется в unit-тестах и `test_idempotency.py` для проверки идемпотентности.

**`writeback_with_checkpoint(results, last_key)`** — атомарный UPSERT + обновление `gateway_checkpoint`
в одной транзакции. Используется в `main.py` и всех E2E тестах.

**`load_checkpoint_db()`** — читает `last_key` из `gateway_checkpoint`.

**Почему один коммит для writeback и checkpoint:**

Если сохранять checkpoint после writeback (два отдельных IO):

```
writeback()          <- коммит 1: данные записаны
  ... crash here ... <- процесс упал
save_checkpoint()    <- не выполнился
```

При следующем запуске checkpoint указывает на старое место → API вызывается повторно
для уже записанных данных. `ON CONFLICT` защищает от дублей в БД, но API
получает лишние запросы.

С `writeback_with_checkpoint()`:

```
BEGIN
  INSERT INTO thetaray_results ... ON CONFLICT DO UPDATE
  INSERT INTO gateway_checkpoint ... ON CONFLICT DO UPDATE
COMMIT  <- либо оба, либо ни одного
```

Crash в любом месте оставляет систему в консистентном состоянии.

---

### `checkpoint.py` — файловый checkpoint (для тестов и local-запуска)

Атомарная запись через `tempfile → fsync → os.replace()`.

`os.replace()` на POSIX — атомарная операция на уровне ядра (переименование inode).
Невозможен частичный checkpoint: либо старый файл, либо новый, промежуточного состояния нет.

**Почему оставили файловый checkpoint если есть DB-версия:**

Файловый checkpoint используется в unit-тестах `test_checkpoint.py` и `test_idempotency.py`
(тесты на crash-recovery логику без реальной БД). В продакшене `main.py` использует DB-версию.

---

### `types.py` — TypedDicts вместо `Any`

```python
class MonitoringRow(TypedDict):
    record_key: str
    day: str
    client_id: int
    ...

class ApiResult(TypedDict, total=False):
    record_key: Required[str]
    status: Required[str]
    id: int
    external_id: int
```

**Почему TypedDict, не dataclass:**
TypedDict — это только type hint, без runtime overhead. Psycopg2 возвращает
обычные dict, ThetaRay API возвращает обычный dict из `response.json()`.
Не нужно конвертировать — TypedDict описывает структуру существующих dict.

**Почему не `Any`:**
`Any` отключает type checker. Ошибка типа (например, `r["clinet_id"]`) не поймается
статически. С TypedDict Pylance/mypy покажет ошибку до запуска.

---

### `config.py` — все env vars в одном месте

Каждая переменная — отдельная функция. Обязательные: `os.environ["KEY"]` (KeyError при старте если нет).
Опциональные: `os.getenv("KEY", default)`.

**Почему функции, не константы на уровне модуля:**
Константы вычисляются при импорте. В тестах нужно менять env vars через `monkeypatch`
до вызова функции — с константами это невозможно. Функции читают env в момент вызова.

---

### `db.py` — соединение с БД

`get_connection()` открывает новое соединение через psycopg2.

**Известное ограничение:** нет connection pooling. При высокой частоте вызовов
(не актуально для batch-процесса раз в сутки) это будет узким местом.
Для этого use-case (один запуск, последовательные батчи) — достаточно.

---

## SQL схема

### `v_dailymonitoring` — витрина данных

```sql
SELECT
    clientid || ':' || day AS record_key,
    ...
WHERE
    NOT (CAST(optime AS TIME) >= '08:00' AND CAST(optime AS TIME) < '10:00')
```

Фильтр техокна убирает транзакции с 08:00 до 10:00 — в это время идут технические операции,
которые не должны попадать в мониторинг ThetaRay.

`record_key` формируется в SQL — гарантированно одинаковый формат на всех уровнях.

### `thetaray_results` — результаты API

```sql
CREATE TABLE thetaray_results (
    record_key   TEXT PRIMARY KEY,
    ...
    raw_response JSONB
);
```

`record_key` как PRIMARY KEY обеспечивает `ON CONFLICT` — повторная запись
одного и того же результата обновляет строку, не создаёт дубль.

`raw_response JSONB` — сырой ответ API. Позволяет при необходимости
переобработать данные без повторного вызова API.

### `gateway_checkpoint` — checkpoint в БД

```sql
CREATE TABLE gateway_checkpoint (
    id       INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    last_key TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

`CHECK (id = 1)` гарантирует single-row таблицу на уровне БД.
Нет возможности случайно вставить вторую строку.

---

## Тестирование

### Пирамида тестов

```
           .
          / \
         /   \
        / E2E \          6 тестов  — полный pipeline от extract до DB
       /-------\
      /  Integr \       8 тестов  — idempotency, atomic checkpoint, retry
     /-----------\
    /     Unit    \    38 тестов  — каждый модуль отдельно, без БД
   /_______________\
```

### Изоляция тестовой БД

`db-test` — отдельный PostgreSQL контейнер на tmpfs (данные только в RAM).
`gateway-tests` hardcode-ом указывает `DB_HOST=db-test` — никогда не идёт в prod-БД.
Fixtures чистят данные с `clientid >= 9000` до и после каждого теста.

### Почему client_id >= 9000 как namespace

Seed-данные (Alice=1, Bob=2, Charlie=3) не трогаются тестами.
Тесты используют диапазоны 9000-9099, 9100-9124, 9200-9209, 9300-9399.
Каждый тест — свой непересекающийся диапазон → нет конфликтов при параллельном запуске.

---

## Airflow DAG

Расписание `"30 10 * * *"` — 10:30 UTC, после закрытия техокна (08:00-10:00).

Задачи:

1. `wait_for_data` — проверяет что view не пуста за нужную дату
2. `run_gateway` — запускает gateway через BashOperator
3. `verify_results` — проверяет что результаты записаны в `thetaray_results`

`max_active_runs=1` — не запускает параллельные DAG runs, исключает гонки checkpoint.

---

## Ответы на вопросы технического задания

### Часть 1 — SQL и подготовка данных

#### 1. Витрина `v_dailymonitoring` → `sql/01_view.sql`

Представление объединяет `clients`, `transactions`, `devicelogins` за каждый день.
Структура через CTE: `tx` (агрегат транзакций) + `lg` (агрегат логинов) + `days` (UNION дат из обоих источников) → JOIN с clients.

`record_key` формируется прямо в SQL: `clientid::text || ':' || day::text`.
Это гарантирует одинаковый формат ключа на всех уровнях системы без преобразований в Python.

#### 2. Фильтрация техокна → `sql/01_view.sql`

```sql
WHERE NOT (optime::time >= TIME '08:00:00' AND optime::time < TIME '10:00:00')
```

Применено к обеим таблицам — `transactions` и `devicelogins`.
Используется `NOT (>= AND <)` вместо `< OR >=` — читается как "исключить интервал",
семантически точнее и не допускает ошибку при граничных значениях.

#### 3. Индексы → `sql/02_indexes.sql`

```sql
CREATE INDEX idx_transactions_client_time  ON transactions (clientid, optime);
CREATE INDEX idx_devicelogins_client_time  ON devicelogins (clientid, logintime);
```

**Почему составные, не раздельные:**
View всегда фильтрует оба условия одновременно: `GROUP BY clientid` + `optime::time NOT IN window`.
Составной индекс `(clientid, optime)` покрывает JOIN по clientid и предикат по времени
за один index scan. Два раздельных индекса PostgreSQL использует только один из них,
второй применяется через bitmap scan — дороже.

**Почему не индекс на `optime::time`:**
`optime::time` — вычисляемое выражение. PostgreSQL не может использовать обычный индекс
на `optime` для предиката `optime::time >= '08:00'`. Нужен либо expression index
`CREATE INDEX ON transactions ((optime::time))`, либо — как здесь — составной по
`(clientid, optime)` где планировщик сам применяет условие по полному значению optime.

#### 4. Слепок (Snapshot) → `sql/20_snapshot.sql`

Таблица `daily_monitoring_snapshot` + INSERT из view с добавлением `NOW()` как `extraction_timestamp`:

```sql
INSERT INTO daily_monitoring_snapshot (extraction_timestamp, day, ...)
SELECT NOW(), day, client_id, ...
FROM v_dailymonitoring
WHERE day = CURRENT_DATE - INTERVAL '1 day';
```

`extraction_timestamp` в составе PRIMARY KEY позволяет хранить несколько слепков
за одну дату (например, при повторной выгрузке после инцидента) без конфликтов.

---

### Часть 2 — Python и интеграция

#### 1. Чтение из БД → `src/extract.py`

`fetch_batch(target_date, last_key, batch_size)` читает из `v_dailymonitoring`
с keyset пагинацией: `WHERE record_key > %s ORDER BY record_key LIMIT %s`.

При `last_key=None` читает с начала. Каждый следующий вызов продолжает с последнего
обработанного `record_key`. Параметризованные запросы — нет SQL-инъекций.

#### 2. Передача в API → `src/sender.py`

`send_batch(rows, max_retries=3)` отправляет POST на `API_URL` (из env).
Формат тела: `{"items": [...]}`. Ответ: `{"results": [...]}`.

#### 3. Отказоустойчивость / checkpoint → `src/dwh_writeback.py` + `sql/04_checkpoint_table.sql`

**Механизм:** `writeback_with_checkpoint(results, last_key)` — writeback и сохранение
checkpoint выполняются в **одной транзакции**:

```sql
BEGIN;
  INSERT INTO thetaray_results ... ON CONFLICT DO UPDATE;
  INSERT INTO gateway_checkpoint (id, last_key) VALUES (1, %s)
    ON CONFLICT (id) DO UPDATE SET last_key = EXCLUDED.last_key;
COMMIT;
```

При перезапуске: `load_checkpoint_db()` читает `last_key` → `fetch_batch` начинает
с `record_key > last_key` → уже обработанные записи не попадают в батч.
Даже если API получит повторный запрос — `ON CONFLICT (record_key) DO UPDATE`
в `thetaray_results` не создаст дубль.

#### 4. Обратная связь (writeback результатов) → `src/dwh_writeback.py`

Ответ API `{"record_key": "1:2026-02-25", "status": "flagged", "id": 123}`
сохраняется в `thetaray_results`:

```sql
INSERT INTO thetaray_results
    (record_key, clientid, day, status, external_id, updated_at, raw_response)
VALUES (...)
ON CONFLICT (record_key) DO UPDATE SET
    status = EXCLUDED.status,
    external_id = EXCLUDED.external_id,
    updated_at = EXCLUDED.updated_at,
    raw_response = EXCLUDED.raw_response;
```

`raw_response JSONB` — полный сырой ответ API, позволяет переобработать без повторного вызова.

---

### Часть 3 — Логирование и выбор хранилища checkpoint

#### Логирование → `src/logging_setup.py`

Каждый шаг логируется явно:

```
INFO  START target_date=2026-02-25 batch_size=100
INFO  CHECKPOINT loaded last_key=None
INFO  BATCH fetched n=50 first=1:2026-02-25 last=50:2026-02-25
INFO  BATCH sent results=50
INFO  WRITEBACK+CHECKPOINT ok n=50 last_key=50:2026-02-25
ERROR WRITEBACK+CHECKPOINT failed n=50 last_key=...  <- с traceback
INFO  FINISH
```

`RotatingFileHandler` — файл до 10 MB, 5 ротаций. Вывод одновременно в stdout и в файл.
Формат: `timestamp [LEVEL] [module:function:line] message` — достаточно для grep и отладки.

#### Выбор хранилища checkpoint

**Использовано: таблица в PostgreSQL (`gateway_checkpoint`)**

Главная причина — **атомарность**: writeback результатов и сохранение checkpoint
происходят в одном `COMMIT`. Невозможна ситуация "данные записаны, checkpoint не обновлён"
или наоборот. Файл и Redis не дают такой гарантии без дополнительной координации.

| Вариант                  | Плюсы                                                                | Минусы                                                         | Вердикт                                       |
| ------------------------ | -------------------------------------------------------------------- | -------------------------------------------------------------- | --------------------------------------------- |
| **DB таблица** (выбрано) | Атомарно с writeback, переживает рестарт контейнера, видно через SQL | Зависит от доступности БД                                      | ✅                                            |
| Файл JSON                | Нет зависимостей, легко inspect/reset                                | Отдельный IO, теряется без persistent volume, не атомарен с DB | Файл есть в коде как fallback для unit-тестов |
| Redis                    | Быстро, TTL                                                          | Лишняя инфраструктура, volatile по умолчанию                   | Избыточно для batch раз в сутки               |

#### Airflow DAG → `airflow/dag_dwh_thetaray_gateway.py`

Расписание `30 10 * * *` — 10:30, после закрытия техокна (08:00-10:00).

Три задачи в цепочке:

1. `wait_for_data` (PythonOperator) — SELECT COUNT из view, падает если данных нет
2. `run_gateway` (BashOperator) — запускает gateway контейнер с `TARGET_DATE={{ ds }}`
3. `verify_results` (PythonOperator) — проверяет что в `thetaray_results` есть записи за дату

`max_active_runs=1` — исключает параллельные запуски и гонки за checkpoint.
`retries=2, retry_delay=timedelta(minutes=5)` — автоматический повтор при сбое.

