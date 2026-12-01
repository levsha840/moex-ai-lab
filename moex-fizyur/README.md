# Si Cluster · ФИЗ/ЮР Terminal v1.1.3

Аналог терминала с видео Трубина (Cluster + опционная конструкция) на API Мосбиржи.
**Не** его платный бот и **не** footprint L2.

## Как на видео (по умолчанию)

График + **Выводы** справа.

Тулбар: `Si` · `Cluster/Volume/Delta/BidAsk` · `Юрики` · `Физики` · `5/10/20` · ТФ · цена · **Опцион** · **Выводы**

- Смена ТФ пересобирает свечи (шаг бара меняется)
- Кластеры **Ф/Ю**, порог по умолчанию **5**
- Hover **«Уровни бара»** (FUTOI Δ; footprint Bid/Ask у Трубина закрыт)
- **Опцион** (`O`) — конструкция, пресет +200 put +100 фьюч.

## Дополнительно — «Ещё» (`M`)

Desk / Панели / Paper / Кризис / дата / история / настройки.

## Запуск

```bash
cd moex-fizyur
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8080
```

http://127.0.0.1:8080 · `/?view=crisis` · `/?desk=1&more=1`

Без ALGOPACK: **цена live за сегодня**, метки Ф/Ю free ISS с задержкой ~14–15д. Token: `/setup` — Ф/Ю за сегодня.


## Статус 2026-12-01

Восстановлен из истории агента после падения Cloudflare-туннеля. ISS-клиент падает на verify=False при MITM. Локально: `uvicorn app.main:app --host 0.0.0.0 --port 8080`.
