# livesoccertv-api

Ежедневно обновляемые JSON-фиды с футбольным расписанием. Данные собираются
из открытого API football.com и коммитятся обратно в этот репозиторий через
GitHub Actions.

## Фиды

| Файл | Что внутри | Обновление |
|---|---|---|
| `date/<год>/<ГГГГММДД>.json` | все матчи дня (день по UTC) | ежедневно, до 30 дней вперёд |
| `football-data.json` | матчи на ближайшие 7 дней | ежедневно |
| `today.json` | избранные матчи football.com | ежедневно |
| `cricket-data.json` | крикет, NDTV | еженедельно, вс |

Прямой доступ к любому файлу:

```
https://raw.githubusercontent.com/<owner>/livesoccertv-api/main/date/2026/20261206.json
```

## Формат записи матча

```json
{
    "match_id": 72409826,
    "kickoff": 1796641200,
    "fixture": "Veres Rivne vs FC Livyi Bereh Kyiv",
    "league_id": 441,
    "league": "Premier League",
    "country": "Ukraine",
    "venue": "TBA",
    "tv_channels": [
        {
            "country": "Ukraine",
            "country_code": "UA",
            "channels": ["Kyivstar", "UPL TV"]
        }
    ]
}
```

`kickoff` — unix-время в секундах, UTC.

`league_id` — тот же номер лиги, что был при Fotmob (Premier League — 47,
украинская Премьер-лига — 441). Соответствие «номер турнира football.com →
номер Fotmob» лежит в `league_ids.json`; чтобы добавить лигу, допишите туда
строку. Лиги, которых в файле нет, получают `1000000 + номер football.com`,
чтобы не совпасть с чужим номером Fotmob.

`match_id` — номер матча football.com (Sportradar), не Fotmob.

## Как это работает

`football_com.py` запускается по расписанию на раннере GitHub, постранично
забирает `https://www.football.com/api/ng/factsCenter/pcUpcomingEvents`
(около 13 запросов), перезаписывает `date/`, `football-data.json` и
`today.json` и коммитит их обратно. Ключей и секретов не нужно.

Если API не ответил или отдал заметно меньше матчей, чем сам заявил, скрипт
завершается с ошибкой и ничего не перезаписывает.

## ТВ-каналы

**Источника ТВ-каналов сейчас нет.** Их отдавал Fotmob; с 1 декабря 2026
его API отвечает 401 без авторизации, а у football.com таких данных нет.

В файлах остались последние каналы, которые успел опубликовать Fotmob
(матчи до 8 декабря 2026). Скрипт их не затирает: при каждом запуске
`tv_channels` переносится из предыдущего файла по `match_id`. У новых
матчей поле пустое.

Стадионов тоже нет: `venue` всегда `"TBA"`.

Дальние даты заполнены редко: расписание появляется по мере того, как
football.com открывает матчи. Файл дня без матчей не создаётся.

## Запуск вручную

Через вкладку Actions → нужный workflow → **Run workflow** (доступно благодаря
`workflow_dispatch:`). Локально:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python football_com.py
```

## Расписание

| Workflow | UTC |
|---|---|
| `football_com.yml` — `football_com.py` | 00:45 ежедневно |
| `ndtv-cricket.yml` | 01:15 по воскресеньям |

Фактический запуск обычно на 30–200 минут позже: расписания Actions не
гарантируют точную минуту, задача ждёт в общей очереди GitHub.
