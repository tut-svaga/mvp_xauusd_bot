# Stage E — единая взвешенная модель для всех экономических отчётов

Stage E расширяет методику Stage D (восемь USD-отчётов) на отдельные серии: валюта + отчёт. Старые stage_c_xauusd_analyzer_corrected.py и stage_d_weighted_forecast.py не изменяются.

## Что делает Stage E

1. Использует готовый analysis/event_reactions.csv от multi_event_reaction_analyzer.py. Повторно BID/ASK-котировки не загружаются.
2. Обучается только на timestamp с однозначным часовым поясом (source_datetime / source_datetime_utc). Estimated Time, naive timestamp с предположенным timezone и отдельные date/time поля с предположенным timezone исключаются.
3. Исключает резервные копии, расположенные в backup_*.
4. Разделяет отчёты по report_id (исходный файл + валюта). Например, EUR CPI и USD CPI — разные профили.
5. Для каждой серии сравнивает Actual с Forecast и относит событие к below_forecast, inline или above_forecast.
6. Строит прогноз направления XAUUSD на 5 и 15 минут по знаку изменения midpoint BID/ASK.
7. Рассчитывает walk-forward Brier Skill Score (BSS), объём OOS-выборки и корреляцию прогнозных отклонений на совместных публикациях.
8. Присваивает вес каждому профилю отдельно для горизонта 5 и 15 минут.
9. Комбинирует вероятности отчётов взвешенной смесью. Движения отдельных отчётов не суммируются.

Для получения веса серия должна иметь минимум 30 событий и минимум 8 walk-forward OOS-прогнозов. Отчёт с меньшей историей остаётся в аудите, но не участвует во взвешенном сигнале.

## 1. Сначала подготовить исторические реакции

Используйте уже существующий Discovery и анализатор:

~~~powershell
py -3 -m new_discovery.run --input data/economic_data --output artifacts/new_discovery --timezone Europe/Chisinau
py -3 multi_event_reaction_analyzer.py --economic-data artifacts/new_discovery --bid-root "E:/work/XAU_gold/XAUUSD/raw/BID" --ask-root "E:/work/XAU_gold/XAUUSD/raw/ASK" --output artifacts/new_discovery/analysis --naive-timezone UTC --allow-midnight
~~~

Параметр allow-midnight здесь относится к уже нормализованным временным меткам анализатора. Stage E всё равно исключает строки, помеченные estimated_standard_release_time.

## 2. Построить единую модель и веса

~~~powershell
py -3 stage_e_all_report_forecast.py build --analysis-dir artifacts/new_discovery/analysis --output-dir artifacts/stage_e
~~~

Результаты:

- stage_e_model.json — модель для реального времени.
- stage_e_report_weights.csv — вес, BSS, OOS_N, корреляция и статус каждой серии на 5/15 минутах.
- stage_e_report_audit.csv — период, количество событий, OOS и eligibility каждой серии.
- stage_e_walk_forward_predictions.csv — прогнозы на отложенных исторических событиях.
- stage_e_signal_correlations_5m.csv и stage_e_signal_correlations_15m.csv — корреляция OOS-сигналов.
- stage_e_summary.txt — сводка построенной модели.

## 3. Проверить отдельное событие вручную

Пример stage_e_actuals_example.json:

~~~json
[
  {
    "currency": "USD",
    "event": "Core PCE Price Index m/m",
    "actual": "0.3%",
    "forecast": "0.2%",
    "previous": "0.2%"
  },
  {
    "currency": "EUR",
    "event": "German Prelim GDP q/q",
    "actual": "0.2%",
    "forecast": "0.1%"
  }
]
~~~

Запуск:

~~~powershell
py -3 stage_e_all_report_forecast.py predict --model artifacts/stage_e/stage_e_model.json --input-json artifacts/stage_e_actuals_example.json --output-dir artifacts/stage_e
~~~

Для сопоставления требуется совпадение валюты и нормализованного названия события. Если исторического профиля нет или Actual/Forecast не являются совместимыми скалярными значениями, событие не участвует в прогнозе.

## 4. Реальное время и Telegram

Проверочный запуск без отправки сообщения:

~~~powershell
py -3 stage_e_all_report_forecast.py watch --model artifacts/stage_e/stage_e_model.json --cache data/forex_factory_cache.csv --once
~~~

Запуск постоянного наблюдения с отправкой в Telegram:

~~~powershell
py -3 stage_e_all_report_forecast.py watch --model artifacts/stage_e/stage_e_model.json --cache data/forex_factory_cache.csv --send-telegram
~~~

Для отправки должны быть заданы TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID_SER. По умолчанию Telegram не вызывается. Наблюдатель группирует уже опубликованные события с одинаковой минутой и ждёт период стабилизации данных, чтобы не отправлять отдельный прогноз на каждый ряд совместного релиза.

Наблюдатель сохраняет обработанные группы в artifacts/stage_e_watcher_state.json, чтобы не отправлять одно и то же сообщение при каждом опросе.

## 5. Логика веса

Для каждой серии и каждого горизонта:

- прогноз вероятностей по below_forecast / inline / above_forecast строится expanding-window walk-forward;
- качество сравнивается с базовой частотой направления через multiclass Brier Skill Score;
- отрицательный или нулевой BSS не даёт положительного веса;
- положительный BSS уменьшается при малом OOS_N;
- вес уменьшается при высокой корреляции OOS-сигналов с другими совместно выходящими отчётами;
- веса нормируются до 100% среди подходящих профилей.

Если ни у одной из полученных серий нет положительного BSS, используется равное распределение только между сериями, которые прошли минимальные требования по объёму истории и OOS. Этот режим явно отмечается в прогнозе.

## 6. Границы текущей версии

- Stage E использует исходные временные метки и не переоценивает их.
- Estimated Time, timestamp без timezone и date/time-поля, для которых timezone был предположен, не смешиваются с точными timestamp.
- Обучение и прогнозы разделены по валюте и серии.
- Основная модель работает на горизонтах 5 и 15 минут, как Stage D.
- Stage E использует взвешенную смесь вероятностей и корреляционную поправку. Совместная ridge-softmax модель из восьмиотчётного Stage D не переносится на сотни разреженных серий: для неё нужна отдельная проверка покрытия комбинаций релизов.
- В этой версии нет DXY, доходностей облигаций и режимов рынка.
- Вес — оценка исторической прогнозной полезности, а не доля причинного влияния отчёта на золото.
