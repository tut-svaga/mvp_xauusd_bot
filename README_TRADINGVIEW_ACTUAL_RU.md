# TradingView Actual Collector — эксперимент

## Назначение

Проверить, можно ли получать календарь TradingView напрямую и автоматически обнаруживать появление/изменение Actual.

Endpoint: https://economic-calendar.tradingview.com/events

Это **неофициальный endpoint**, который использует веб-календарь TradingView. Это не официальный API и не гарантия стабильности/доступности. Перед коммерческим использованием нужно отдельно проверить условия TradingView и права на получение/перераспределение данных.

## Безопасность эксперимента

- Не изменяет Forex Factory cache.
- Не изменяет Stage E model, Stage E runner и Telegram.
- Не подключён к торговым сигналам.
- Все результаты сохраняются в artifacts/tradingview_test/.
- Нужен Python 3.10+; сторонние библиотеки не требуются.

## 1. Разовая загрузка

Из корня репозитория:

~~~powershell
py -3 tradingview_actual_probe.py --once
~~~

Сравнение названий с текущим Forex Factory cache:

~~~powershell
py -3 tradingview_actual_probe.py --once --ff-cache "data/forex_factory_cache.csv"
~~~

## 2. Мониторинг Actual

~~~powershell
py -3 tradingview_actual_probe.py --watch --poll-seconds 2 --ff-cache "data/forex_factory_cache.csv"
~~~

Остановить: Ctrl+C.

Интервал 2 секунды — частота запросов нашего клиента, а не гарантия, что TradingView обновляет календарь с такой частотой. Если появятся HTTP 403/429, не следует обходить защиту: увеличь интервал или останови тест.

## 3. Выходные файлы

В artifacts/tradingview_test/:

- tradingview_calendar_latest.json — последний полный снимок с метаданными запроса;
- tradingview_calendar_latest.csv — последний снимок событий;
- tradingview_actual_updates.csv — Actual, впервые замеченные или изменившиеся между опросами;
- tradingview_request_log.csv — HTTP-код, длительность и количество событий по каждому опросу;
- tradingview_state.json — локальное состояние дедупликации;
- forexfactory_vs_tradingview.csv — необязательное сравнение названий с FF;
- tradingview_probe_summary.json — сводка последнего успешного запроса.

detected_at_utc означает время, когда локальный сборщик увидел значение. Endpoint не сообщает точный момент первичной публикации Actual, поэтому нельзя считать это истинной задержкой поставщика.

## 4. Сопоставление с Forex Factory

Сравнение использует валюту и сходство названий. Это список кандидатов, а не подтверждённые соответствия. Проверять вручную нужно прежде всего possible_name_candidate и weak_or_unmatched.

## 5. Что проверить

1. Проходит ли запрос без авторизации.
2. Возвращаются ли все девять валют: USD, EUR, GBP, JPY, AUD, CAD, CHF, NZD, CNY.
3. Есть ли Actual, Forecast и Previous у нужных отчётов.
4. Совпадают ли названия с Forex Factory.
5. Как быстро новое значение появляется между последовательными снимками.
6. Есть ли HTTP 403/429 и какова длительность запросов.

На первом этапе не передавать данные в Stage E: сначала проверяем полноту, точность времени и стабильность источника.
