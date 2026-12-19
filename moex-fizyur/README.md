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

## Постоянный хостинг

Бесплатный вариант: Railway Free, карта не нужна. Репозиторий `levsha840/moex-ai-lab`, ветка `cursor/combo-atm4-f589`.

1. На [railway.com](https://railway.com) войди через GitHub и подтверди аккаунт на [railway.com/verify](https://railway.com/verify). Без проверки trial режет исходящую сеть, и терминал не достучится до MOEX.
2. New Project → Deploy from GitHub repo → `levsha840/moex-ai-lab`.
3. В Settings сервиса поставь ветку `cursor/combo-atm4-f589`. Root Directory можно оставить пустым: в корне репозитория есть `Dockerfile`. Либо укажи Root Directory `moex-fizyur`.
4. Добавь volume с mount path `/data`.
5. В Variables задай `MOEX_ALGOPACK_TOKEN`. Не клади token в чат и в git. Остальное уже в образе: `MOEX_HOSTED=1`, `DATA_DIR=/data`, живые заявки выключены.
6. Healthcheck Path: `/api/health`.
7. Settings → Networking → Generate Domain. Ссылка будет вида `https://….up.railway.app`.

На Free сервис засыпает через 5–10 минут без исходящего трафика. Paper-трейдер опрашивает MOEX каждые 25 секунд, поэтому пока процесс жив, сервис не должен засыпать. В месяц входит $5 ресурсов: около 240 МБ RAM из лимита 0.5 ГБ. Когда $5 кончаются, сервис останавливается до следующего месяца, volume 0.5 ГБ сохраняется.

Платный вариант: Blueprint для Render лежит в корне репозитория, `render.yaml`. Сервис собирается из `moex-fizyur/`, ветка `cursor/combo-atm4-f589`, тариф starter, диск `/data`.

Терминал нужен как always-on процесс: фоновый paper-трейдер опрашивает MOEX и пишет виртуальный счёт на диск.

```bash
docker build -t moex-si-terminal .
docker run -d --restart unless-stopped -p 8080:8080 \
  -v moex-terminal-data:/data \
  -e MOEX_ALGOPACK_TOKEN \
  -e MOEX_HOSTED=1 \
  -e DATA_DIR=/data \
  moex-si-terminal
```

Проверка: `GET /api/health`. На хостинге `/setup` не принимает token — его задают переменной `MOEX_ALGOPACK_TOKEN`. Живые заявки остаются выключенными.

http://127.0.0.1:8080 · `/?view=crisis` · `/?desk=1&more=1`

Без ALGOPACK: **цена live за сегодня**, метки Ф/Ю free ISS с задержкой ~14–15д. Token: `/setup` — Ф/Ю за сегодня.

## Вход с юрлицами

`/api/yur/follow/Si` и панель **Выводы / Desk** сравнивают живой FUTOI (ALGOPACK) с опционной книгой ФИЗ/ЮР. Вход разрешён только когда фьючерс и опционы ЮР согласованы (например шорт фьючерса + лонг путов).


## Статус 2026-12-01

Восстановлен из истории агента после падения Cloudflare-туннеля. ISS-клиент падает на verify=False при MITM. Локально: `uvicorn app.main:app --host 0.0.0.0 --port 8080`.
