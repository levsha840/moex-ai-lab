"use client";

import { useEffect, useState } from "react";

type State = {
  error: string | null;
  paper_only: boolean;
  live_trading: boolean;
  now: { day: string; hm: string };
  session_date: string;
  exchange_time: string;
  start_equity: number;
  started_on: string;
  equity: number;
  cash: number;
  pnl: number;
  peak: number;
  drawdown: number;
  margin: number;
  free: number;
  rule: string;
  plan_day: string;
  plan: { secid: string; name: string; side: number; lots: number; last: number | null; go: number }[];
  positions: { secid: string; name: string; side: number; lots: number; entry: number; last: number; unrealized: number; margin: number }[];
  fills: { day: string; secid: string; action: string; side: number; lots: number; price: number; fee: number; pnl: number; reason: string; created_at: string }[];
  decisions: { day: string; secid: string; side: number; lots: number; reason: string }[];
  analysis: {
    updated: string;
    agents: { id: string; name: string; conclusion: string; lines: { secid: string; vote: number; note: string }[] }[];
    decisions: { secid: string; side: number; reason: string }[];
  } | null;
  days: { day: string; equity: number; pnl: number }[];
  specs: { secid: string; name: string; last: number | null; go: number; updated: string | null }[];
  history: {
    note: string;
    spans: { name: string; end_equity: number; pnl: number; min_equity: number; max_drawdown: number }[];
  };
};

const rub = (value: number) =>
  new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 }).format(Math.round(value)) + " ₽";

const px = (value: number | null) =>
  value === null ? "—" : new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 4 }).format(value);

const sideText = (side: number) => (side > 0 ? "лонг" : side < 0 ? "шорт" : "нет");

const moscowStamp = (value: string) => {
  const normalized = (value.includes("T") ? value : value.replace(" ", "T")).replace(/([+-]\d{2})$/, "$1:00");
  const date = new Date(normalized);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("ru-RU", {
    timeZone: "Europe/Moscow",
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).format(date) + " МСК";
};

export default function Page() {
  const [state, setState] = useState<State | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const response = await fetch("/api/state", { cache: "no-store" });
        if (!response.ok) throw new Error("сервер не ответил");
        const data = (await response.json()) as State;
        if (alive) {
          setState(data);
          setLoadError(null);
        }
      } catch (error) {
        if (alive) setLoadError(error instanceof Error ? error.message : "нет связи");
      }
    };
    load();
    const timer = setInterval(load, 15000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, []);

  if (!state) {
    return (
      <main>
        <h1>Бумажный счёт</h1>
        <p>{loadError ?? "Загружаю счёт и котировки Мосбиржи…"}</p>
      </main>
    );
  }

  const curve = [state.start_equity, ...state.days.map((day) => day.equity), state.equity];
  if (curve.length === 2 && curve[0] === curve[1]) curve.push(curve[1]);
  const min = Math.min(...curve);
  const max = Math.max(...curve);
  const span = Math.max(max - min, 1);
  const points = curve
    .map((value, index) => {
      const x = (index / Math.max(curve.length - 1, 1)) * 100;
      const y = 100 - ((value - min) / span) * 100;
      return `${x},${y}`;
    })
    .join(" ");

  return (
    <main>
      <h1>Бумажный счёт Мосбиржи</h1>
      <p>
        Виртуальный счёт стартовал с сессии {state.started_on}, капитал {rub(state.start_equity)}. Сейчас {state.now.day} {state.now.hm} МСК. Сессия биржи {state.session_date || "—"}, время биржи {state.exchange_time || "—"}.
        {state.error ? ` Данные биржи: ${state.error}.` : ""}
        {loadError ? ` ${loadError}.` : ""}
      </p>
      <div className="badges">
        <span className="badge">Только бумага</span>
        <span className="badge">Живая торговля выключена</span>
        <span className="badge">Счёт {rub(state.start_equity)}</span>
      </div>
      <div className="grid">
        <div className="card"><span>Капитал</span><strong>{rub(state.equity)}</strong></div>
        <div className="card"><span>Результат</span><strong className={state.pnl >= 0 ? "up" : "down"}>{rub(state.pnl)}</strong></div>
        <div className="card"><span>Свободно</span><strong>{rub(state.free)}</strong></div>
        <div className="card"><span>Гарантийное обеспечение</span><strong>{rub(state.margin)}</strong></div>
      </div>

      <section>
        <h2>Как работает счёт</h2>
        <p>{state.rule} Комиссия в модели: 1 ₽ за лот на вход и 1 ₽ за лот на выход. Размер: 8% капитала на инструмент, всё обеспечение не больше 70% капитала.</p>
        <svg className="chart" viewBox="0 0 100 100" preserveAspectRatio="none" aria-label="Кривая капитала">
          <polyline fill="none" stroke="#d6c07a" strokeWidth="1.5" points={points} />
        </svg>
      </section>

      <section>
        <h2>Разбор агентов</h2>
        {!state.analysis ? <p>Разбор ещё не записан.</p> : (
          <>
            <p>Обновлён {moscowStamp(state.analysis.updated)}. Сторону задаёт правило цены. Остальные агенты разбирают источники и состояние счёта.</p>
            {state.analysis.agents.map((agent) => (
              <div key={agent.id} style={{ marginTop: 12 }}>
                <h2>{agent.name}</h2>
                <p>{agent.conclusion}</p>
                {agent.lines.length ? (
                  <table className="wrap">
                    <thead><tr><th>Инструмент</th><th>Вывод</th></tr></thead>
                    <tbody>
                      {agent.lines.map((line) => (
                        <tr key={`${agent.id}-${line.secid}`}>
                          <td>{line.secid}</td>
                          <td className={line.vote > 0 ? "up" : line.vote < 0 ? "down" : ""}>{line.note}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                ) : null}
              </div>
            ))}
            <h2>Решение по инструментам</h2>
            <table className="wrap">
              <thead><tr><th>Инструмент</th><th>Сторона</th><th>Почему</th></tr></thead>
              <tbody>
                {state.analysis.decisions.map((row) => (
                  <tr key={row.secid}>
                    <td>{row.secid}</td>
                    <td className={row.side > 0 ? "up" : row.side < 0 ? "down" : ""}>{sideText(row.side)}</td>
                    <td>{row.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </section>

      <section>
        <h2>{state.positions.length ? `Открытая сессия ${state.plan_day}` : `План на сессию ${state.plan_day}`}</h2>
        {state.positions.length ? <p>Позиция остаётся открытой, пока сигнал сохраняет сторону. Выход будет по закрытию сессии, если сигнал сменится.</p> : null}
        <table>
          <thead><tr><th>Инструмент</th><th>Последняя</th><th>ГО</th><th>Сторона</th><th>Лоты</th></tr></thead>
          <tbody>
            {state.plan.map((row) => (
              <tr key={row.secid}>
                <td>{row.secid}<div>{row.name}</div></td>
                <td>{px(row.last)}</td>
                <td>{rub(row.go)}</td>
                <td className={row.side > 0 ? "up" : row.side < 0 ? "down" : ""}>{sideText(row.side)}</td>
                <td>{row.lots}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section>
        <h2>Открытые позиции</h2>
        {state.positions.length === 0 ? <p>Позиций нет. Счёт плоский.</p> : (
          <table>
            <thead><tr><th>Инструмент</th><th>Сторона</th><th>Лоты</th><th>Вход</th><th>Последняя</th><th>Нереализ.</th></tr></thead>
            <tbody>
              {state.positions.map((row) => (
                <tr key={row.secid}>
                  <td>{row.secid}</td>
                  <td>{sideText(row.side)}</td>
                  <td>{row.lots}</td>
                  <td>{px(row.entry)}</td>
                  <td>{px(row.last)}</td>
                  <td className={row.unrealized >= 0 ? "up" : "down"}>{rub(row.unrealized)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section>
        <h2>Журнал сделок</h2>
        {state.fills.length === 0 ? <p>Сделок ещё нет. Первая сессия счёта — 28 декабря 2026.</p> : (
          <table>
            <thead><tr><th>Время записи</th><th>Сессия</th><th>Инструмент</th><th>Действие</th><th>Лоты</th><th>Цена</th><th>Результат</th><th>Почему</th></tr></thead>
            <tbody>
              {state.fills.map((row, index) => (
                <tr key={`${row.day}-${row.secid}-${row.action}-${index}`}>
                  <td>{moscowStamp(row.created_at)}</td>
                  <td>{row.day}</td>
                  <td>{row.secid}</td>
                  <td>{row.action === "open" ? "вход" : "выход"} {sideText(row.side)}</td>
                  <td>{row.lots}</td>
                  <td>{px(row.price)}</td>
                  <td className={row.pnl >= 0 ? "up" : "down"}>{rub(row.pnl)}</td>
                  <td>{row.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section>
        <h2>Историческая проверка, не сделки этого счёта</h2>
        <p>{state.history.note}</p>
        <table>
          <thead><tr><th>Период</th><th>Итог</th><th>Результат</th><th>Минимум капитала</th><th>Просадка</th></tr></thead>
          <tbody>
            {state.history.spans.map((row) => (
              <tr key={row.name}>
                <td>{row.name}</td>
                <td>{rub(row.end_equity)}</td>
                <td className="up">{rub(row.pnl)}</td>
                <td>{rub(row.min_equity)}</td>
                <td className="down">{rub(row.max_drawdown)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </main>
  );
}
