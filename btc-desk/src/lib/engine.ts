import history from "./history_check.json";
import { sql } from "./db";
import { boardClock, loadDaily, loadFutoi, loadSpec, moscowNow, NAME, SECID, type Candle, type FutoiBook, type Spec } from "./moex";

const START_EQUITY = 1_000_000;
const START_DAY = "2026-12-28";
const FRAC = 0.2;
const MARGIN_CAP = 0.5;
const FEE_SIDE = 1;
const SPAN = 10;

type AccountRow = {
  start_equity: number;
  cash: number;
  peak_equity: number;
  started_on: string;
};

type Position = {
  secid: string;
  side: number;
  lots: number;
  entry: number;
  entry_day: string;
  go: number;
  mult: number;
};

let chain: Promise<void> = Promise.resolve();

function pnlRub(side: number, lots: number, entry: number, exit: number, mult: number): number {
  return (exit - entry) * mult * lots * side;
}

function sessionFinished(sessionDate: string, exchangeTime: string, day: string): boolean {
  if (!sessionDate || !day) return false;
  if (day < sessionDate) return true;
  if (day > sessionDate) return false;
  const cal = exchangeTime.slice(0, 10);
  const hm = exchangeTime.slice(11, 16);
  if (cal > day) return true;
  if (cal === day && hm >= "23:50") return true;
  return false;
}

export function momSide(candles: Candle[], day: string): { side: number; reason: string; ref: number | null; last: number | null } {
  const hist = candles.filter((candle) => candle.day < day);
  if (hist.length < SPAN + 1) return { side: 0, reason: "мало закрытых сессий для хода за 10 дней", ref: null, last: null };
  const last = hist[hist.length - 1];
  const ref = hist[hist.length - 1 - SPAN];
  if (last.close > ref.close) {
    return { side: 1, reason: `Закрытие ${last.day} выше уровня 10 сессий назад`, ref: ref.close, last: last.close };
  }
  if (last.close < ref.close) {
    return { side: -1, reason: `Закрытие ${last.day} ниже уровня 10 сессий назад`, ref: ref.close, last: last.close };
  }
  return { side: 0, reason: "Закрытие совпало с уровнем 10 сессий назад", ref: ref.close, last: last.close };
}

async function ensureAccount(): Promise<AccountRow> {
  const rows = await sql<AccountRow>(
    "select start_equity, cash, peak_equity, started_on::text as started_on from account where id = 1",
  );
  if (rows[0]) return rows[0];
  await sql(
    "insert into account (id, start_equity, cash, peak_equity, started_on) values (1, $1, $1, $1, $2) on conflict (id) do nothing",
    [START_EQUITY, START_DAY],
  );
  const again = await sql<AccountRow>(
    "select start_equity, cash, peak_equity, started_on::text as started_on from account where id = 1",
  );
  return again[0];
}

async function setCash(cash: number, peak: number): Promise<void> {
  await sql("update account set cash = $1, peak_equity = $2, updated_at = now() where id = 1", [cash, peak]);
  await sql("insert into equity_marks (equity) values ($1)", [cash]);
}

async function positionCount(): Promise<number> {
  const rows = await sql<{ n: string }>("select count(*)::text as n from positions");
  return Number(rows[0]?.n ?? 0);
}

function sizeLots(cash: number, go: number): number {
  if (go <= 0) return 0;
  const raw = Math.floor((cash * FRAC) / go);
  const cap = Math.floor((cash * MARGIN_CAP) / go);
  return Math.max(0, Math.min(raw, cap));
}

async function openDay(day: string, cash: number, spec: Spec, candles: Candle[], live: boolean): Promise<number> {
  const decided = momSide(candles, day);
  const candle = candles.find((item) => item.day === day);
  const price = live ? (candle?.open ?? spec.last) : (candle?.open ?? null);
  const lots = decided.side && price && spec.go > 0 ? sizeLots(cash, spec.go) : 0;
  if (!decided.side || !price || lots < 1) {
    return cash;
  }
  const fee = FEE_SIDE * lots;
  const next = cash - fee;
  await sql(
    "insert into positions (secid, side, lots, entry, entry_day, go, mult) values ($1, $2, $3, $4, $5, $6, $7) on conflict (secid) do nothing",
    [SECID, decided.side, lots, price, day, spec.go, spec.mult],
  );
  await sql(
    "insert into fills (day, secid, action, side, lots, price, fee, pnl, reason) values ($1, $2, 'open', $3, $4, $5, $6, $7, $8)",
    [day, SECID, decided.side, lots, price, fee, -fee, decided.reason],
  );
  return next;
}

async function closeAll(day: string, cash: number, price: number | null, reason: string): Promise<number> {
  const positions = await sql<Position>(
    "select secid, side, lots, entry, entry_day::text as entry_day, go, mult from positions",
  );
  let next = cash;
  for (const pos of positions) {
    if (!price) continue;
    const fee = FEE_SIDE * pos.lots;
    const gross = pnlRub(pos.side, pos.lots, pos.entry, price, pos.mult);
    next += gross - fee;
    await sql(
      "insert into fills (day, secid, action, side, lots, price, fee, pnl, reason) values ($1, $2, 'close', $3, $4, $5, $6, $7, $8)",
      [day, pos.secid, pos.side, pos.lots, price, fee, gross - fee, reason],
    );
    await sql("delete from positions where secid = $1", [pos.secid]);
  }
  return next;
}

async function runTick(): Promise<void> {
  if (process.env.MOEX_ENABLE_LIVE_TRADING === "true" || process.env.T_INVEST_EXECUTE === "true") {
    throw new Error("живая торговля запрещена");
  }
  const account = await ensureAccount();
  const spec = await loadSpec();
  const candles = await loadDaily();
  const { sessionDate, exchangeTime } = boardClock();

  let cash = Number(account.cash);
  let peak = Number(account.peak_equity);
  const settled = new Set((await sql<{ day: string }>("select day::text as day from settled_days")).map((row) => row.day));
  const days = candles
    .map((candle) => candle.day)
    .filter((day) => day >= START_DAY)
    .filter((day) => sessionFinished(sessionDate, exchangeTime, day))
    .sort();

  for (const day of days) {
    if (settled.has(day)) continue;
    const candle = candles.find((item) => item.day === day);
    if (!candle?.close) continue;
    const startCash = cash;
    if ((await positionCount()) === 0) {
      cash = await openDay(day, cash, spec, candles, false);
      await setCash(cash, Math.max(peak, cash));
    }
    cash = await closeAll(day, cash, candle.close, "закрытие дня");
    await sql("insert into settled_days (day, equity, pnl) values ($1, $2, $3) on conflict (day) do nothing", [
      day,
      cash,
      cash - startCash,
    ]);
    settled.add(day);
    peak = Math.max(peak, cash);
    await setCash(cash, peak);
  }

  const canOpenToday =
    sessionDate >= START_DAY &&
    !sessionFinished(sessionDate, exchangeTime, sessionDate) &&
    !settled.has(sessionDate) &&
    (await positionCount()) === 0 &&
    candles.some((candle) => candle.day === sessionDate);

  if (canOpenToday) {
    cash = await openDay(sessionDate, cash, spec, candles, true);
    peak = Math.max(peak, cash);
    await setCash(cash, peak);
  } else {
    await sql("update account set cash = $1, peak_equity = $2, updated_at = now() where id = 1", [cash, peak]);
  }
}

export function tick(): Promise<void> {
  const next = chain.then(runTick, runTick);
  chain = next.then(
    () => undefined,
    () => undefined,
  );
  return next;
}

function sideWord(side: number): string {
  if (side > 0) return "лонг";
  if (side < 0) return "шорт";
  return "вне рынка";
}

export async function snapshot() {
  let error: string | null = null;
  try {
    await tick();
  } catch (err) {
    error = err instanceof Error ? err.message : "ошибка обновления";
  }
  const account = await ensureAccount();
  const now = moscowNow();
  let spec: Spec | null = null;
  let candles: Candle[] = [];
  let futoi: FutoiBook | null = null;
  try {
    spec = await loadSpec();
    candles = await loadDaily();
  } catch (err) {
    error = error ?? (err instanceof Error ? err.message : "нет рынка");
  }
  try {
    futoi = await loadFutoi();
  } catch {
    futoi = null;
  }
  const clock = boardClock();
  const positions = await sql<Position>(
    "select secid, side, lots, entry, entry_day::text as entry_day, go, mult from positions",
  );
  const fills = await sql<{
    day: string;
    action: string;
    side: number;
    lots: number;
    price: number;
    fee: number;
    pnl: number;
    reason: string;
    created_at: string;
  }>(
    "select day::text as day, action, side, lots, price, fee, pnl, reason, created_at::text as created_at from fills order by id desc limit 40",
  );
  const days = await sql<{ day: string; equity: number; pnl: number }>(
    "select day::text as day, equity, pnl from settled_days order by day",
  );
  const last = spec?.last ?? positions[0]?.entry ?? null;
  const marked = positions.map((pos) => {
    const px = last ?? pos.entry;
    return {
      secid: pos.secid,
      name: NAME,
      side: pos.side,
      lots: pos.lots,
      entry: pos.entry,
      last: px,
      unrealized: pnlRub(pos.side, pos.lots, pos.entry, px, pos.mult),
      margin: pos.go * pos.lots,
    };
  });
  const unrealized = marked.reduce((sum, pos) => sum + pos.unrealized, 0);
  const cash = Number(account.cash);
  const equity = cash + unrealized;
  const margin = marked.reduce((sum, pos) => sum + pos.margin, 0);
  const planDay = clock.sessionDate || now.day;
  const decided = momSide(candles, planDay);
  const lots = spec ? sizeLots(cash, spec.go) : 0;
  const closed = days.filter((row) => Number(row.pnl) !== 0 || true);
  const plus = days.filter((row) => Number(row.pnl) > 0).length;
  const minus = days.filter((row) => Number(row.pnl) < 0).length;
  const flat = days.filter((row) => Number(row.pnl) === 0).length;
  const agents = [
    {
      name: "Цена",
      conclusion: decided.side
        ? `Сторона на сессию: ${sideWord(decided.side)}. ${decided.reason}.`
        : decided.reason,
    },
    {
      name: "Физики и юрики",
      conclusion: futoi
        ? `Физики ${futoi.fiz >= 0 ? "в лонге" : "в шорте"} на ${Math.abs(futoi.fiz).toLocaleString("ru-RU")} контрактов. Срез ${futoi.tradedate} ${futoi.tradetime}${futoi.delayed ? ", с задержкой" : ""}. Сторону сделки этот срез не меняет.`
        : "Срез физиков и юриков сейчас недоступен. Сторону задаёт цена.",
    },
    {
      name: "Стакан",
      conclusion: spec
        ? `Последняя ${spec.last ?? "нет"}, спрос ${spec.bid ?? "нет"}, предложение ${spec.offer ?? "нет"}.`
        : "Стакан недоступен.",
    },
    {
      name: "День",
      conclusion: days.length
        ? `Закрытых дней ${closed.length}: в плюсе ${plus}, в минусе ${minus}, без сделки ${flat}.`
        : "Закрытых дней на этом счёте ещё нет. Доход считается после закрытия сессии.",
    },
  ];
  return {
    error,
    paper_only: true,
    live_trading: false,
    now,
    session_date: clock.sessionDate,
    exchange_time: clock.exchangeTime,
    start_equity: Number(account.start_equity),
    started_on: String(account.started_on).slice(0, 10),
    equity,
    cash,
    pnl: equity - Number(account.start_equity),
    peak: Math.max(Number(account.peak_equity), equity),
    drawdown: equity - Math.max(Number(account.peak_equity), equity),
    margin,
    free: equity - margin,
    rule: "Каждый торговый день счёт открывает биткоин BTCUSDF в сторону хода за 10 закрытых сессий. Вход по открытию, выход по закрытию той же сессии. Размер: 20% капитала на гарантийное обеспечение, не больше 50%. Комиссия модели 1 ₽ за лот на вход и 1 ₽ за лот на выход. Цель правила — положительный средний день. Отдельный день может закрыться в минус.",
    plan_day: planDay,
    plan: {
      secid: SECID,
      name: NAME,
      side: decided.side,
      lots: decided.side ? lots : 0,
      last: spec?.last ?? null,
      go: spec?.go ?? 0,
      reason: decided.reason,
    },
    positions: marked,
    fills,
    days,
    day_stats: { closed: days.length, plus, minus, flat },
    agents,
    history,
  };
}
