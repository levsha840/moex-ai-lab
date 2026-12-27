"use client";

import { useEffect, useState } from "react";

type State = {
  error: string | null;
  live_trading: boolean;
  now: { day: string; hm: string };
  session_date: string;
  exchange_time: string;
  start_equity: number;
  started_on: string;
  equity: number;
  cash: number;
  pnl: number;
  drawdown: number;
  margin: number;
  free: number;
  rule: string;
  plan_day: string;
  plan: { secid: string; name: string; side: number; lots: number; last: number | null; go: number; reason: string };
  positions: { secid: string; name: string; side: number; lots: number; entry: number; last: number; unrealized: number }[];
  fills: { day: string; action: string; side: number; lots: number; price: number; pnl: number; reason: string; created_at: string }[];
  days: { day: string; equity: number; pnl: number }[];
  day_stats: { closed: number; plus: number; minus: number; flat: number };
  agents: { name: string; conclusion: string }[];
  history: {
    note: string;
    spans: { name: string; days: number; plus: number; minus: number; flat: number; end_equity: number; pnl: number; avg_day: number; min_equity: number; max_drawdown: number }[];
  };
};

const rub = (value: number) => new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 }).format(Math.round(value)) + " ₽";
const px = (value: number | null) => (value === null ? "—" : new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 }).format(value));
const sideText = (side: number) => (side > 0 ? "лонг" : side < 0 ? "шорт" : "нет");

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
        <h1>Бумажный биткоин</h1>
        <p>{loadError ?? "Загружаю счёт…"}</p>
      </main>
    );
  }

  return (
    <main>
      <h1>Бумажный биткоин</h1>
      <p>
        Отдельный виртуальный счёт стартовал с сессии {state.started_on}, капитал {rub(state.start_equity)}. Сейчас {state.now.day} {state.now.hm} МСК.
        Сессия биржи {state.session_date || "нет"}, время биржи {state.exchange_time || "нет"}.
      </p>
      <div className="badges">
        <span className="badge">Только бумага</span>
        <span className="badge">{state.live_trading ? "Живая торговля включена" : "Живая торговля выключена"}</span>
        <span className="badge">Счёт {rub(state.start_equity)}</span>
      </div>
      {state.error ? <p className="down">{state.error}</p> : null}
      {loadError ? <p className="down">{loadError}</p> : null}

      <div className="grid">
        <div className="card"><span>Капитал</span><strong>{rub(state.equity)}</strong></div>
        <div className="card"><span>Результат</span><strong className={state.pnl >= 0 ? "up" : "down"}>{rub(state.pnl)}</strong></div>
        <div className="card"><span>Свободно</span><strong>{rub(state.free)}</strong></div>
        <div className="card"><span>Гарантийное обеспечение</span><strong>{rub(state.margin)}</strong></div>
      </div>

      <section>
        <h2>Как работает счёт</h2>
        <p>{state.rule}</p>
      </section>

      <section>
        <h2>Разбор</h2>
        {state.agents.map((agent) => (
          <p key={agent.name}><strong>{agent.name}.</strong> {agent.conclusion}</p>
        ))}
      </section>

      <section>
        <h2>План на сессию {state.plan_day}</h2>
        <table>
          <thead><tr><th>Инструмент</th><th>Последняя</th><th>ГО</th><th>Сторона</th><th>Лоты</th><th>Почему</th></tr></thead>
          <tbody>
            <tr>
              <td>{state.plan.secid}<div>{state.plan.name}</div></td>
              <td>{px(state.plan.last)}</td>
              <td>{rub(state.plan.go)}</td>
              <td className={state.plan.side > 0 ? "up" : state.plan.side < 0 ? "down" : ""}>{sideText(state.plan.side)}</td>
              <td>{state.plan.lots}</td>
              <td>{state.plan.reason}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section>
        <h2>Открытые позиции</h2>
        {state.positions.length === 0 ? <p>Позиций нет.</p> : (
          <table>
            <thead><tr><th>Инструмент</th><th>Сторона</th><th>Лоты</th><th>Вход</th><th>Последняя</th><th>Нереализ.</th></tr></thead>
            <tbody>
              {state.positions.map((pos) => (
                <tr key={pos.secid}>
                  <td>{pos.secid}</td>
                  <td className={pos.side > 0 ? "up" : "down"}>{sideText(pos.side)}</td>
                  <td>{pos.lots}</td>
                  <td>{px(pos.entry)}</td>
                  <td>{px(pos.last)}</td>
                  <td className={pos.unrealized >= 0 ? "up" : "down"}>{rub(pos.unrealized)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section>
        <h2>Доход по дням</h2>
        <p>Закрыто дней: {state.day_stats.closed}. В плюсе: {state.day_stats.plus}. В минусе: {state.day_stats.minus}. Без сделки: {state.day_stats.flat}.</p>
        {state.days.length === 0 ? <p>Первый день ещё не закрыт.</p> : (
          <table>
            <thead><tr><th>День</th><th>Капитал</th><th>Доход дня</th></tr></thead>
            <tbody>
              {state.days.slice().reverse().map((row) => (
                <tr key={row.day}>
                  <td>{row.day}</td>
                  <td>{rub(row.equity)}</td>
                  <td className={row.pnl >= 0 ? "up" : "down"}>{rub(row.pnl)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section>
        <h2>Журнал сделок</h2>
        {state.fills.length === 0 ? <p>Сделок ещё нет.</p> : (
          <table>
            <thead><tr><th>Сессия</th><th>Действие</th><th>Лоты</th><th>Цена</th><th>Результат</th><th>Почему</th></tr></thead>
            <tbody>
              {state.fills.map((fill, index) => (
                <tr key={`${fill.created_at}-${index}`}>
                  <td>{fill.day}</td>
                  <td>{fill.action === "open" ? "вход" : "выход"} {sideText(fill.side)}</td>
                  <td>{fill.lots}</td>
                  <td>{px(fill.price)}</td>
                  <td className={fill.pnl >= 0 ? "up" : "down"}>{rub(fill.pnl)}</td>
                  <td>{fill.reason}</td>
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
          <thead><tr><th>Отрезок</th><th>Дни</th><th>Плюс</th><th>Минус</th><th>Средний день</th><th>Итог</th><th>Просадка</th></tr></thead>
          <tbody>
            {state.history.spans.map((row) => (
              <tr key={row.name}>
                <td>{row.name}</td>
                <td>{row.days}</td>
                <td>{row.plus}</td>
                <td>{row.minus}</td>
                <td className={row.avg_day >= 0 ? "up" : "down"}>{rub(row.avg_day)}</td>
                <td className={row.pnl >= 0 ? "up" : "down"}>{rub(row.pnl)}</td>
                <td className="down">{rub(row.max_drawdown)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </main>
  );
}
