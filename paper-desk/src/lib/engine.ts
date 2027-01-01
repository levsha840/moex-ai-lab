import { sql } from "./db";
import { analyze, priceSide, type Analysis } from "./agents";
import { loadMarket, moscowNow, type Candle, type Spec } from "./moex";

const START_EQUITY = 1_000_000;
const START_DAY = "2026-12-28";
const FRAC = 0.08;
const MARGIN_CAP = 0.7;
const FEE_SIDE = 1;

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

function pnlRub(side: number, lots: number, entry: number, exit: number, mult: number): number {
  return (exit - entry) * mult * lots * side;
}

let analysisMemo: { at: number; value: Analysis } | null = null;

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

async function ensureAccount(): Promise<AccountRow> {
  await sql(
    `create table if not exists account (
      id integer primary key,
      start_equity double precision not null,
      cash double precision not null,
      peak_equity double precision not null,
      started_on date not null,
      updated_at timestamptz not null default now()
    )`,
  );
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

async function openDay(
  day: string,
  cash: number,
  specs: Map<string, Spec>,
  candles: Map<string, Candle[]>,
  live: boolean,
): Promise<number> {
  const held = await sql<Position>(
    "select secid, side, lots, entry, entry_day::text as entry_day, go, mult from positions",
  );
  const heldIds = new Set(held.map((pos) => pos.secid));
  const opened = new Set(
    (await sql<{ secid: string }>("select secid from fills where day = $1 and action = 'open'", [day])).map((row) => row.secid),
  );
  const planned: { spec: Spec; side: number; price: number; reason: string }[] = [];
  for (const spec of specs.values()) {
    if (heldIds.has(spec.secid) || opened.has(spec.secid)) {
      const seen = await sql<{ n: string }>(
        "select count(*)::text as n from decisions where day = $1 and secid = $2",
        [day, spec.secid],
      );
      if (Number(seen[0]?.n ?? 0) === 0) {
        const pos = held.find((item) => item.secid === spec.secid);
        await sql("insert into decisions (day, secid, side, lots, reason) values ($1, $2, $3, $4, $5)", [
          day,
          spec.secid,
          pos?.side ?? 0,
          pos?.lots ?? 0,
          "позиция удерживается, сторона сигнала не сменилась",
        ]);
      }
      continue;
    }
    const series = candles.get(spec.secid) ?? [];
    const decided = priceSide(series, day);
    const side = decided.side;
    const candle = series.find((item) => item.day === day);
    const price = live ? (candle?.open ?? spec.last) : (candle?.open ?? null);
    if (!side || !price || spec.go <= 0) {
      await sql("insert into decisions (day, secid, side, lots, reason) values ($1, $2, $3, 0, $4)", [
        day,
        spec.secid,
        side,
        !side ? decided.reason : "нет цены входа",
      ]);
      continue;
    }
    planned.push({
      spec,
      side,
      price,
      reason: decided.reason,
    });
  }
  let sized = planned.map((item) => ({ ...item, lots: Math.floor((cash * FRAC) / item.spec.go) }));
  const heldMargin = held.reduce((sum, pos) => sum + pos.go * pos.lots, 0);
  const need = heldMargin + sized.reduce((sum, item) => sum + item.spec.go * Math.max(item.lots, 0), 0);
  const cap = cash * MARGIN_CAP;
  if (need > cap && need > 0) {
    const room = Math.max(cap - heldMargin, 0);
    const fresh = need - heldMargin;
    const scale = fresh > 0 ? room / fresh : 0;
    sized = sized.map((item) => ({ ...item, lots: Math.floor(item.lots * scale) }));
  }
  let next = cash;
  for (const item of sized) {
    if (item.lots < 1) {
      await sql("insert into decisions (day, secid, side, lots, reason) values ($1, $2, $3, 0, $4)", [
        day,
        item.spec.secid,
        item.side,
        "не хватает гарантийного обеспечения",
      ]);
      continue;
    }
    const fee = FEE_SIDE * item.lots;
    next -= fee;
    await sql(
      "insert into positions (secid, side, lots, entry, entry_day, go, mult) values ($1, $2, $3, $4, $5, $6, $7) on conflict (secid) do nothing",
      [item.spec.secid, item.side, item.lots, item.price, day, item.spec.go, item.spec.mult],
    );
    await sql(
      "insert into fills (day, secid, action, side, lots, price, fee, pnl, reason) values ($1, $2, 'open', $3, $4, $5, $6, $7, $8)",
      [day, item.spec.secid, item.side, item.lots, item.price, fee, -fee, item.reason],
    );
    await sql("insert into decisions (day, secid, side, lots, reason) values ($1, $2, $3, $4, $5)", [
      day,
      item.spec.secid,
      item.side,
      item.lots,
      item.reason,
    ]);
  }
  return next;
}

function nextKnownDay(day: string, candles: Map<string, Candle[]>): string {
  const later = [...new Set([...candles.values()].flat().map((candle) => candle.day))].filter((item) => item > day).sort();
  return later[0] ?? nextSession(day);
}

async function markedEquity(cash: number, candles: Map<string, Candle[]>, day: string): Promise<number> {
  const positions = await sql<Position>(
    "select secid, side, lots, entry, entry_day::text as entry_day, go, mult from positions",
  );
  let equity = cash;
  for (const pos of positions) {
    const close = candles.get(pos.secid)?.find((candle) => candle.day === day)?.close;
    if (!close) continue;
    equity += pnlRub(pos.side, pos.lots, pos.entry, close, pos.mult);
  }
  return equity;
}

async function closeChanged(
  day: string,
  cash: number,
  candles: Map<string, Candle[]>,
): Promise<number> {
  const nextDay = nextKnownDay(day, candles);
  const positions = await sql<Position>(
    "select secid, side, lots, entry, entry_day::text as entry_day, go, mult from positions",
  );
  let next = cash;
  for (const pos of positions) {
    const series = candles.get(pos.secid) ?? [];
    const decided = priceSide(series, nextDay);
    if (decided.side === pos.side) continue;
    const price = series.find((candle) => candle.day === day)?.close ?? null;
    if (!price) continue;
    const fee = FEE_SIDE * pos.lots;
    const gross = pnlRub(pos.side, pos.lots, pos.entry, price, pos.mult);
    next += gross - fee;
    const reason = decided.side
      ? "сигнал сменил сторону, позиция закрыта по закрытию сессии"
      : `${decided.reason}, позиция закрыта по закрытию сессии`;
    await sql(
      "insert into fills (day, secid, action, side, lots, price, fee, pnl, reason) values ($1, $2, 'close', $3, $4, $5, $6, $7, $8)",
      [day, pos.secid, pos.side, pos.lots, price, fee, gross - fee, reason],
    );
    await sql("delete from positions where secid = $1", [pos.secid]);
  }
  return next;
}

async function runTick(): Promise<void> {
  const account = await ensureAccount();
  const { specsList, candles, sessionDate, exchangeTime } = await loadMarket();
  const specs = new Map(specsList.map((spec) => [spec.secid, spec]));

  let cash = Number(account.cash);
  let peak = Number(account.peak_equity);
  const settled = new Set(
    (await sql<{ day: string }>("select day::text as day from settled_days")).map((row) => row.day),
  );
  const days = [...new Set([...candles.values()].flat().map((candle) => candle.day))]
    .filter((day) => day >= START_DAY)
    .filter((day) => sessionFinished(sessionDate, exchangeTime, day))
    .sort();

  for (const day of days) {
    if (settled.has(day)) continue;
    const hasClose = [...candles.values()].some((series) => series.some((candle) => candle.day === day && candle.close));
    if (!hasClose) continue;
    const before = await sql<{ equity: number }>("select equity from settled_days order by day desc limit 1");
    const previous = Number(before[0]?.equity ?? START_EQUITY);
    cash = await openDay(day, cash, specs, candles, false);
    await setCash(cash, Math.max(peak, cash));
    const open = await sql<Position>(
      "select secid, side, lots, entry, entry_day::text as entry_day, go, mult from positions",
    );
    const missingClose = open.some((pos) => !candles.get(pos.secid)?.find((candle) => candle.day === day)?.close);
    if (missingClose) continue;
    cash = await closeChanged(day, cash, candles);
    const equity = await markedEquity(cash, candles, day);
    await sql(
      "insert into settled_days (day, equity, pnl) values ($1, $2, $3) on conflict (day) do nothing",
      [day, equity, equity - previous],
    );
    settled.add(day);
    peak = Math.max(peak, equity);
    await setCash(cash, peak);
  }

  await refreshAnalysis(sessionDate, specsList, candles, cash, peak);

  const canOpenToday =
    sessionDate >= START_DAY &&
    !sessionFinished(sessionDate, exchangeTime, sessionDate) &&
    !settled.has(sessionDate) &&
    Number((await sql<{ n: string | number }>("select count(*)::text as n from decisions where day = $1", [sessionDate]))[0]?.n ?? 0) === 0 &&
    [...candles.values()].some((series) => series.some((candle) => candle.day === sessionDate));

  if (canOpenToday) {
    cash = await openDay(sessionDate, cash, specs, candles, true);
    peak = Math.max(peak, cash);
    await setCash(cash, peak);
  } else {
    await sql("update account set cash = $1, peak_equity = $2, updated_at = now() where id = 1", [cash, peak]);
  }
}

let running: Promise<void> | null = null;

export function tick(): Promise<void> {
  running ??= runTick().finally(() => {
    running = null;
  });
  return running;
}

let snapshotMemo: { at: number; value: Promise<Awaited<ReturnType<typeof buildSnapshot>>> } | null = null;

export function snapshot() {
  if (snapshotMemo && Date.now() - snapshotMemo.at < 15_000) return snapshotMemo.value;
  const memo = { at: Number.POSITIVE_INFINITY, value: buildSnapshot() };
  snapshotMemo = memo;
  memo.value.then(
    () => {
      memo.at = Date.now();
    },
    () => {
      if (snapshotMemo === memo) snapshotMemo = null;
    },
  );
  return memo.value;
}

async function buildSnapshot() {
  let error: string | null = null;
  try {
    await tick();
  } catch (err) {
    error = err instanceof Error ? err.message : "ошибка обновления";
    const cause = err instanceof Error && "cause" in err ? err.cause : null;
    if (cause instanceof Error) error = `${error}: ${cause.message}`;
  }
  const account = await ensureAccount();
  const now = moscowNow();
  let specs: Spec[] = [];
  let candles = new Map<string, Candle[]>();
  let sessionDate = "";
  let exchangeTime = "";
  try {
    const market = await loadMarket();
    specs = market.specsList;
    candles = market.candles;
    sessionDate = market.sessionDate;
    exchangeTime = market.exchangeTime;
    if (market.stale) error = error ?? market.stale;
  } catch (err) {
    error = error ?? (err instanceof Error ? err.message : "нет данных биржи");
  }
  const specMap = new Map(specs.map((spec) => [spec.secid, spec]));
  const positions = await sql<Position>(
    "select secid, side, lots, entry, entry_day::text as entry_day, go, mult from positions",
  );
  const fills = await sql<{
    day: string;
    secid: string;
    action: string;
    side: number;
    lots: number;
    price: number;
    fee: number;
    pnl: number;
    reason: string;
    created_at: string;
  }>(
    "select day::text as day, secid, action, side, lots, price, fee, pnl, reason, created_at::text as created_at from fills order by id desc limit 200",
  );
  const decisions = await sql<{ day: string; secid: string; side: number; lots: number; reason: string }>(
    "select day::text as day, secid, side, lots, reason from decisions order by id desc limit 40",
  );
  const days = await sql<{ day: string; equity: number; pnl: number }>(
    `select s.day::text as day, s.equity,
      case when s.day <= '2026-12-30'
        then coalesce((select sum(f.pnl) from fills f where f.day = s.day), s.pnl)
        else s.pnl end as pnl
     from settled_days s order by s.day`,
  );
  const cash = Number(account.cash);
  const marked = positions.map((pos) => {
    const last = specMap.get(pos.secid)?.last ?? pos.entry;
    return {
      ...pos,
      name: specMap.get(pos.secid)?.name ?? pos.secid,
      last,
      unrealized: pnlRub(pos.side, pos.lots, pos.entry, last, pos.mult),
      margin: pos.go * pos.lots,
    };
  });
  const unrealized = marked.reduce((sum, pos) => sum + pos.unrealized, 0);
  const equity = cash + unrealized;
  const margin = marked.reduce((sum, pos) => sum + pos.margin, 0);
  const planDay =
    sessionDate >= START_DAY && !sessionFinished(sessionDate, exchangeTime, sessionDate)
      ? sessionDate
      : nextSession(sessionDate || now.day);
  const held = new Set(positions.map((pos) => pos.secid));
  const planSpecs = positions.length ? specs.filter((spec) => held.has(spec.secid)) : specs;
  const plan = planSpecs.map((spec) => {
    const series = candles.get(spec.secid) ?? [];
    const side = planDay ? priceSide(series, planDay).side : 0;
    const lots = spec.go > 0 ? Math.floor((cash * FRAC) / spec.go) : 0;
    return {
      secid: spec.secid,
      name: spec.name,
      side,
      lots,
      last: spec.last,
      go: spec.go,
      updated: spec.updated,
    };
  });
  const planMargin = plan.reduce((sum, item) => sum + (item.lots > 0 && item.side ? item.go * item.lots : 0), 0);
  const scale = planMargin > cash * MARGIN_CAP && planMargin > 0 ? (cash * MARGIN_CAP) / planMargin : 1;
  return {
    paper_only: true,
    live_trading: false,
    error,
    now,
    session_date: sessionDate,
    exchange_time: exchangeTime,
    start_equity: Number(account.start_equity),
    started_on: String(account.started_on).slice(0, 10),
    cash,
    equity,
    pnl: equity - Number(account.start_equity),
    peak: Math.max(Number(account.peak_equity), equity),
    drawdown: equity - Math.max(Number(account.peak_equity), equity),
    margin,
    free: equity - margin,
    rule: "Позиция открывается в сторону хода за 20 сессий по восьми вечным контрактам: доллар, евро, юань, золото, индекс, биткоин, эфир и солана. Если прошлая сессия уже прошла больше 2% в ту же сторону, вход пропускается. Вход по открытию. Позиция держится через следующую сессию, пока сторона сигнала не сменилась. Если сигнал пропал или развернулся, выход по закрытию текущей сессии. Правило включено после проверки: на отрезке 2024–2025 и отдельно на 2026 году оно дало больший доход и меньшую просадку, чем выход каждый день. Агенты читают цену, позиции физиков и юриков, стакан, сообщения биржи, отбор бумаг и состояние счёта.",
    analysis: analysisMemo?.value ?? (await readAnalysis()),
    plan_day: planDay,
    plan: plan.map((item) => ({ ...item, lots: item.side ? Math.floor(item.lots * scale) : 0 })),
    history: (await import("./history_check.json")).default,
    specs: specs.map((spec) => ({
      secid: spec.secid,
      name: spec.name,
      last: spec.last,
      go: spec.go,
      updated: spec.updated,
    })),
    positions: marked,
    fills,
    decisions,
    days,
  };
}

async function refreshAnalysis(
  day: string,
  specsList: Spec[],
  candles: Map<string, Candle[]>,
  cash: number,
  peak: number,
): Promise<void> {
  if (!day || (analysisMemo && Date.now() - analysisMemo.at < 60_000)) return;
  await sql(
    `create table if not exists agent_reports (
      id serial primary key,
      created_at timestamptz not null default now(),
      payload text not null
    )`,
  );
  const positions = await sql<Position>(
    "select secid, side, lots, entry, entry_day::text as entry_day, go, mult from positions",
  );
  const specMap = new Map(specsList.map((spec) => [spec.secid, spec]));
  const marked = positions.map((pos) => {
    const last = specMap.get(pos.secid)?.last ?? pos.entry;
    return {
      secid: pos.secid,
      side: pos.side,
      lots: pos.lots,
      unrealized: pnlRub(pos.side, pos.lots, pos.entry, last, pos.mult),
    };
  });
  const unrealized = marked.reduce((sum, pos) => sum + pos.unrealized, 0);
  const equity = cash + unrealized;
  const margin = positions.reduce((sum, pos) => sum + pos.go * pos.lots, 0);
  try {
    const value = await analyze({
      day,
      specs: specsList,
      candles,
      desk: { equity, cash, margin, drawdown: equity - Math.max(peak, equity), positions: marked },
    });
    analysisMemo = { at: Date.now(), value };
    await sql("insert into agent_reports (payload) values ($1)", [JSON.stringify(value)]);
    await sql("delete from agent_reports where id < (select coalesce(max(id), 0) - 20 from agent_reports)");
  } catch {
    // Trading stays on the price rule if a source does not answer.
  }
}

async function readAnalysis(): Promise<Analysis | null> {
  try {
    const rows = await sql<{ payload: string }>("select payload from agent_reports order by id desc limit 1");
    if (!rows[0]) return null;
    return JSON.parse(rows[0].payload) as Analysis;
  } catch {
    return null;
  }
}

function nextSession(day: string): string {
  const date = new Date(`${day}T12:00:00Z`);
  for (let i = 1; i <= 5; i += 1) {
    date.setUTCDate(date.getUTCDate() + 1);
    const weekday = date.getUTCDay();
    if (weekday >= 1 && weekday <= 5) return date.toISOString().slice(0, 10);
  }
  return day;
}
