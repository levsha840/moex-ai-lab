import history from "./history_check.json";
import { sql } from "./db";
import { boardClock, loadBars, loadFutoi, loadSpec, moscowNow, NAME, SECID, type Bar, type FutoiBook, type Spec } from "./moex";

const START_EQUITY = 100_000;
const START_DAY = "2026-12-28";
const FRAC = 0.2;
const MARGIN_CAP = 0.5;
const FEE_SIDE = 1;
const LOOKBACK = 9;
const THRESHOLD = 200;
const ENTRY_AFTER = "12:20";
const SESSION_GAP_MIN = 180;
const SESSION_IDLE_MIN = 75;
const DATA_DELAY_MIN = 15;

type AccountRow = {
  start_equity: number;
  cash: number;
  peak_equity: number;
  started_on: string;
  armed_at: string;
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

type Decision = {
  side: number;
  reason: string;
  move: number | null;
  signal_at: string | null;
};

function pnlRub(side: number, lots: number, entry: number, exit: number, mult: number): number {
  return (exit - entry) * mult * lots * side;
}

function stampMs(stamp: string): number {
  const iso = stamp.includes("T") ? stamp : stamp.replace(" ", "T");
  const withZone = /Z$|[+-]\d\d(?::?\d\d)?$/.test(iso) ? iso : `${iso}+03:00`;
  return new Date(withZone).getTime();
}

function addMinutes(stamp: string, minutes: number): string {
  const ms = stampMs(stamp) + minutes * 60_000;
  const fmt = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Europe/Moscow",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  });
  const parts = Object.fromEntries(fmt.formatToParts(new Date(ms)).map((part) => [part.type, part.value]));
  return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second}`;
}

function moscowStamp(value: string): string {
  const ms = stampMs(value);
  if (!Number.isFinite(ms)) return value;
  return addMinutes(new Date(ms).toISOString(), 0);
}

function clockStamp(exchangeTime: string): string {
  const now = moscowNow();
  const moscow = `${now.day} ${now.hm}:00`;
  if (exchangeTime.length < 16) return moscow;
  const exchange = exchangeTime.length >= 19 ? exchangeTime : `${exchangeTime}:00`;
  return moscow > exchange ? moscow : exchange;
}

function splitSessions(bars: Bar[]): Bar[][] {
  const sessions: Bar[][] = [];
  let current: Bar[] = [];
  let prev = "";
  for (const bar of bars) {
    if (prev && (stampMs(bar.begin) - stampMs(prev)) / 60_000 > SESSION_GAP_MIN) {
      if (current.length) sessions.push(current);
      current = [];
    }
    current.push(bar);
    prev = bar.begin;
  }
  if (current.length) sessions.push(current);
  return sessions;
}

function sessionDay(session: Bar[]): string {
  return session[0]?.begin.slice(0, 10) ?? "";
}

function closedBars(session: Bar[], now: string, finished: boolean): Bar[] {
  if (finished) return session;
  const dataNow = addMinutes(now, -DATA_DELAY_MIN);
  return session.filter((bar, i) => i < session.length - 1 || addMinutes(bar.begin, 10) <= dataNow);
}

export function decide(session: Bar[], now: string, armedAt: string, finished = false): Decision {
  const closed = closedBars(session, now, finished);
  if (closed.length < LOOKBACK + 1) {
    return { side: 0, reason: "мало закрытых 10-минутных свечей для хода за 9 свечей", move: null, signal_at: null };
  }
  for (let i = LOOKBACK; i < closed.length; i += 1) {
    if (closed[i].begin.slice(11, 16) < ENTRY_AFTER) continue;
    const move = closed[i].close - closed[i - LOOKBACK].close;
    if (Math.abs(move) < THRESHOLD) continue;
    const signalAt = addMinutes(closed[i].begin, 10);
    if (signalAt < armedAt) {
      return {
        side: 0,
        reason: `Ход на ${Math.round(Math.abs(move))} пунктов был до запуска этого правила, эту сессию счёт пропускает`,
        move,
        signal_at: signalAt,
      };
    }
    const side = move > 0 ? 1 : -1;
    return {
      side,
      reason: `Закрытие 10-минутной свечи ${closed[i].begin.slice(11, 16)} ушло на ${Math.round(move)} пунктов от уровня 9 свечей назад`,
      move,
      signal_at: signalAt,
    };
  }
  const last = closed[closed.length - 1];
  if (last.begin.slice(11, 16) < ENTRY_AFTER) {
    return {
      side: 0,
      reason: "вход рассматривается после закрытия 10-минутной свечи 12:20, порог 200 пунктов за 9 свечей",
      move: null,
      signal_at: null,
    };
  }
  const ref = closed[closed.length - 1 - LOOKBACK];
  const move = last.close - ref.close;
  return {
    side: 0,
    reason: `Ход за 9 десятиминуток ${Math.round(move)} пунктов, порог входа 200`,
    move,
    signal_at: null,
  };
}

function sessionIdle(session: Bar[], now: string): boolean {
  const last = session[session.length - 1];
  if (!last) return true;
  return (stampMs(now) - stampMs(last.begin)) / 60_000 >= SESSION_IDLE_MIN;
}

async function ensureAccount(): Promise<AccountRow> {
  const rows = await sql<AccountRow>(
    "select start_equity, cash, peak_equity, started_on::text as started_on, armed_at::text as armed_at from account where id = 1",
  );
  if (rows[0]) return { ...rows[0], armed_at: moscowStamp(rows[0].armed_at) };
  await sql(
    "insert into account (id, start_equity, cash, peak_equity, started_on, armed_at) values (1, $1, $1, $1, $2, now()) on conflict (id) do nothing",
    [START_EQUITY, START_DAY],
  );
  const again = await sql<AccountRow>(
    "select start_equity, cash, peak_equity, started_on::text as started_on, armed_at::text as armed_at from account where id = 1",
  );
  return { ...again[0], armed_at: moscowStamp(again[0].armed_at) };
}

async function setCash(cash: number, peak: number): Promise<void> {
  await sql("update account set cash = $1, peak_equity = $2, updated_at = now() where id = 1", [cash, peak]);
  await sql("insert into equity_marks (equity) values ($1)", [cash]);
}

function sizeLots(cash: number, go: number): number {
  if (go <= 0) return 0;
  const raw = Math.floor((cash * FRAC) / go);
  const cap = Math.floor((cash * MARGIN_CAP) / go);
  return Math.max(0, Math.min(raw, cap));
}

async function openSide(day: string, cash: number, spec: Spec, side: number, price: number, reason: string): Promise<number> {
  const lots = side && price > 0 && spec.go > 0 ? sizeLots(cash, spec.go) : 0;
  if (!side || !price || lots < 1) return cash;
  const fee = FEE_SIDE * lots;
  await sql(
    "insert into positions (secid, side, lots, entry, entry_day, go, mult) values ($1, $2, $3, $4, $5, $6, $7) on conflict (secid) do nothing",
    [SECID, side, lots, price, day, spec.go, spec.mult],
  );
  await sql(
    "insert into fills (day, secid, action, side, lots, price, fee, pnl, reason) values ($1, $2, 'open', $3, $4, $5, $6, $7, $8)",
    [day, SECID, side, lots, price, fee, -fee, reason],
  );
  return cash - fee;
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

async function settleDay(day: string, equity: number, pnl: number): Promise<void> {
  await sql("insert into settled_days (day, equity, pnl) values ($1, $2, $3) on conflict (day) do nothing", [day, equity, pnl]);
}

async function barsFromDay(): Promise<string> {
  const rows = await sql<{ day: string | null }>("select max(day)::text as day from settled_days");
  const anchor = rows[0]?.day ? rows[0].day.slice(0, 10) : START_DAY;
  return addMinutes(`${anchor} 00:00:00`, -24 * 60).slice(0, 10);
}

async function runTick(): Promise<void> {
  if (process.env.MOEX_ENABLE_LIVE_TRADING === "true" || process.env.T_INVEST_EXECUTE === "true") {
    throw new Error("живая торговля запрещена");
  }
  const account = await ensureAccount();
  const spec = await loadSpec();
  const clock = boardClock();
  const now = clockStamp(clock.exchangeTime);
  const sessions = splitSessions(await loadBars(await barsFromDay()));
  const settled = new Set(
    (await sql<{ day: string }>("select day::text as day from settled_days")).map((row) => row.day.slice(0, 10)),
  );

  let cash = Number(account.cash);
  let peak = Number(account.peak_equity);

  for (let s = 0; s < sessions.length; s += 1) {
    const session = sessions[s];
    const day = sessionDay(session);
    if (day < START_DAY || settled.has(day)) continue;
    const finished = s < sessions.length - 1 || sessionIdle(session, now);

    const opened = await sql<{ n: string }>("select count(*)::text as n from fills where day = $1 and action = 'open'", [day]);
    if (Number(opened[0]?.n ?? 0) === 0) {
      const decided = decide(session, now, account.armed_at, finished);
      const next = decided.signal_at ? session.find((bar) => bar.begin >= decided.signal_at!) : undefined;
      if (decided.side && next) {
        cash = await openSide(day, cash, spec, decided.side, next.open, decided.reason);
        peak = Math.max(peak, cash);
        await setCash(cash, peak);
      }
    }

    if (!finished) break;
    cash = await closeAll(day, cash, session[session.length - 1].close, "конец сессии, позиция внутри дня закрыта");
    const total = await sql<{ pnl: number | null }>("select sum(pnl) as pnl from fills where day = $1", [day]);
    peak = Math.max(peak, cash);
    await settleDay(day, cash, Number(total[0]?.pnl ?? 0));
    await setCash(cash, peak);
  }

  await sql("update account set cash = $1, peak_equity = $2, updated_at = now() where id = 1", [cash, peak]);
}

let running: Promise<void> | null = null;

export function tick(): Promise<void> {
  running ??= runTick().finally(() => {
    running = null;
  });
  return running;
}

function sideWord(side: number): string {
  if (side > 0) return "лонг";
  if (side < 0) return "шорт";
  return "вне рынка";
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
  }
  const account = await ensureAccount();
  const now = moscowNow();
  let spec: Spec | null = null;
  let bars: Bar[] = [];
  let futoi: FutoiBook | null = null;
  try {
    spec = await loadSpec();
    bars = await loadBars(await barsFromDay());
  } catch (err) {
    error = error ?? (err instanceof Error ? err.message : "нет рынка");
  }
  try {
    futoi = await loadFutoi();
  } catch {
    futoi = null;
  }
  const clock = boardClock();
  const stamp = clockStamp(clock.exchangeTime);
  const sessions = splitSessions(bars);
  const current = sessions[sessions.length - 1] ?? [];
  const idle = sessionIdle(current, stamp);
  const decided = current.length ? decide(current, stamp, account.armed_at, idle) : { side: 0, reason: "нет 10-минутных свечей текущей сессии", move: null, signal_at: null };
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
  const planDay = sessionDay(current) || clock.sessionDate || now.day;
  const planSide = marked[0]?.side ?? (idle ? 0 : decided.side);
  const lots = spec ? sizeLots(cash, spec.go) : 0;
  const plus = days.filter((row) => Number(row.pnl) > 0).length;
  const minus = days.filter((row) => Number(row.pnl) < 0).length;
  const flat = days.filter((row) => Number(row.pnl) === 0).length;
  const agents = [
    {
      name: "Цена",
      conclusion: marked[0]
        ? `Позиция ${sideWord(marked[0].side)} открыта по 10-минутным свечам и держится до конца сессии.`
        : idle
          ? "Сессия закончилась. Новая сделка будет после 12:20, если ход за 9 десятиминуток дойдёт до 200 пунктов."
          : decided.side
            ? `Сигнал на сессию: ${sideWord(decided.side)}. ${decided.reason}.`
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
        ? `Закрытых дней ${days.length}: в плюсе ${plus}, в минусе ${minus}, без сделки ${flat}.`
        : "Закрытых дней на этом счёте ещё нет. Доход дня считается после закрытия внутридневной позиции.",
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
    rule: "Счёт спекулирует биткоином BTCUSDF внутри сессии по 10-минутным свечам. До закрытия свечи 12:20 счёт не входит. Если после этого закрытие ушло от закрытия 9 свечей назад на 200 пунктов или больше, счёт входит в сторону этого хода по открытию следующей свечи. Котировки биржи приходят с задержкой 15 минут, поэтому вход и выход записываются по ценам этих свечей. Размер: 20% капитала на гарантийное обеспечение, не больше 50%. Позиция держится до конца сессии и через ночь не переносится. Комиссия модели 1 ₽ за лот на вход и 1 ₽ за лот на выход. Если хода на 200 пунктов нет, день проходит без сделки. Отдельный день может закрыться в минус.",
    plan_day: planDay,
    plan: {
      secid: SECID,
      name: NAME,
      side: planSide,
      lots: planSide ? (marked[0]?.lots ?? lots) : 0,
      last: spec?.last ?? null,
      go: spec?.go ?? 0,
      reason: marked[0] ? "позиция открыта и держится до конца сессии" : idle ? "сессия закончилась, счёт вне рынка" : decided.reason,
    },
    positions: marked,
    fills,
    days,
    day_stats: { closed: days.length, plus, minus, flat },
    agents,
    history,
  };
}
