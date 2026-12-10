# bh-parse

Вывод текстом учёток **AS-REP Roastable** и **Kerberoastable** (SPN) напрямую из
Neo4j — back-end BloodHound (LE/CE). Файловые выгрузки (JSON/zip) не читает,
только живая база.

## Требования

```bash
pip install --break-system-packages neo4j requests  # neo4j — драйвер Bolt, requests — фолбэк на HTTP API
```

`requests` уже стоит в системе; без `neo4j` скрипт всё равно работает через
HTTP API Neo4j (4.x, порт 7474) — фолбэк автоматический.

## Использование

```bash
python3 bh_parse.py -u neo4j -p bloodhound --asrep --kerberos
python3 bh_parse.py -u neo4j -p bloodhound --kerberos --active-only --names-only
python3 bh_parse.py --uri bolt://10.0.0.5:7687 --db neo4j -u neo4j -p bloodhound --asrep --out asrep.txt
```

| Флаг                  | Назначение                                                                  |
| --------------------- | --------------------------------------------------------------------------- |
| `-u` / `--user`       | пользователь Neo4j (по умолчанию `neo4j`)                                   |
| `-p` / `--pass`       | пароль (иначе `NEO4J_PASSWORD` из env, затем запрос в консоли)              |
| `--uri`               | Bolt URI (по умолчанию `bolt://127.0.0.1:7687`)                             |
| `--db`                | имя БД (по умолчанию `neo4j`)                                               |
| `--asrep`             | вывести только AS-REP Roastable                                            |
| `--kerberos`          | вывести только Kerberoastable (SPN у пользовательских учёток)              |
|                       | без флагов выводятся обе секции                                             |
| `--include-machines`  | не исключать машинные учётки (SPN у компьютеров `$`)                        |
| `--active-only`       | только включённые (`enabled`) и не заблокированные (`lockedout`)            |
| `--names-only`        | только имена, по одному на строку (удобно в пайпах)                       |
| `--out <файл>`        | сохранить текст в файл вместо stdout                                        |

Свойства читаются без учёта регистра ключей (`dontreqpreauth` /
`doesnotrequirepreauth`, `Properties` / `properties`, и т.п.), так что формат
LE и CE разбираются одинаково.

## Пример вывода

```
=== AS-REP Roastable (не требуют предварительной аутентификации Kerberos) ===
  svc_app  (sid:S-1-5-21-9-9-9001)
  j.doe  [disabled]  (sid:S-1-5-21-1-2-1001)

=== Kerberoastable (SPN у пользовательских учёток) ===
  svc_sql
    SPN: MSSQLSvc/db1.corp.local:1433
  dc01$  (только с --include-machines)
    SPN: GC/dc01.corp.local
```

## Проверка (мок Neo4j HTTP API)

Без живой базы драйвер Bolt падает → срабатывает HTTP-фолбэк на `:7474`,
`/db/neo4j/tx/commit` (и legacy `/db/data/transaction/commit`). Сценарий
прогонен на моке: AS-REP — 2 записи, Kerberoastable — 2 (с `--include-machines`
в список попадает `dc01$`).

## Лицензия

MIT