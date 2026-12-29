import { readFileSync } from "node:fs";
import tls from "node:tls";
import { Agent, fetch as undiciFetch } from "undici";
import { sql } from "./db";

const ISS = "https://iss.moex.com/iss";

let lastBoard = { sessionDate: "", exchangeTime: "" };

function moexCa(): string[] {
  const root = readFileSync("certs/russian_trusted_root_ca.pem", "utf8");
  const sub = readFileSync("certs/russian_trusted_sub_ca.pem", "utf8");
  return [root, sub, ...tls.rootCertificates];
}

export function boardClock(): { sessionDate: string; exchangeTime: string } {
  return lastBoard;
}

function stampFromSeq(seq: unknown): string {
  const raw = String(seq ?? "");
  if (!/^\d{14}$/.test(raw)) return "";
  return `${raw.slice(0, 4)}-${raw.slice(4, 6)}-${raw.slice(6, 8)} ${raw.slice(8, 10)}:${raw.slice(10, 12)}:${raw.slice(12, 14)}`;
}

export const UNIVERSE = [
  { secid: "USDRUBF", name: "Доллар/рубль, вечный" },
  { secid: "EURRUBF", name: "Евро/рубль, вечный" },
  { secid: "CNYRUBF", name: "Юань/рубль, вечный" },
  { secid: "GLDRUBF", name: "Золото/рубль, вечный" },
  { secid: "IMOEXF", name: "Индекс Мосбиржи, вечный" },
  { secid: "BTCUSDF", name: "Биткоин, вечный" },
  { secid: "ETHUSDF", name: "Эфир, вечный" },
  { secid: "SOLUSDF", name: "Солана, вечный" },
] as const;

export type Spec = {
  secid: string;
  name: string;
  go: number;
  minstep: number;
  stepprice: number;
  mult: number;
  last: number | null;
  bid: number | null;
  offer: number | null;
  updated: string | null;
};

export type Candle = { day: string; open: number; close: number; high?: number; low?: number; volume?: number };

export type FutoiBook = {
  ticker: string;
  tradedate: string;
  tradetime: string;
  fiz: number;
  fizLong: number;
  fizShort: number;
  yur: number;
  delayed: boolean;
};

export type NewsItem = { title: string; published: string };

async function iss(path: string, attempts = 3): Promise<unknown> {
  return requestJson(`${ISS}${path}`, {}, attempts);
}

let dispatcher: Agent | null = null;

async function requestJson(url: string, headers: Record<string, string> = {}, attempts = 3): Promise<unknown> {
  let last: unknown;
  for (let attempt = 0; attempt < attempts; attempt += 1) {
    try {
      dispatcher ??= new Agent({ connect: { ca: moexCa(), rejectUnauthorized: true, timeout: 10_000 }, connections: 8 });
      const response = await undiciFetch(url, {
        dispatcher,
        signal: AbortSignal.timeout(20_000),
        headers: { accept: "application/json", "user-agent": "paper-desk", ...headers },
      });
      if (!response.ok) throw new Error(`MOEX ${response.status}`);
      return await response.json();
    } catch (error) {
      last = error;
      await new Promise((resolve) => setTimeout(resolve, 400 * (attempt + 1)));
    }
  }
  const message = last instanceof Error ? last.message : "нет ответа";
  const cause = last instanceof Error && "cause" in last && last.cause instanceof Error ? last.cause.message : "";
  throw new Error(`биржа не ответила: ${message}${cause ? ` (${cause})` : ""}`);
}

function rows(block: { columns: string[]; data: unknown[][] }): Record<string, unknown>[] {
  return block.data.map((row) => Object.fromEntries(block.columns.map((col, i) => [col, row[i]])));
}

function num(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

export async function loadSpecs(): Promise<Spec[]> {
  const payload = (await iss(
    "/engines/futures/markets/forts/boards/RFUD/securities.json?iss.meta=off&securities.columns=SECID,INITIALMARGIN,MINSTEP,STEPPRICE&marketdata.columns=SECID,LAST,BID,OFFER,UPDATETIME,SYSTIME",
  )) as {
    securities: { columns: string[]; data: unknown[][] };
    marketdata: { columns: string[]; data: unknown[][] };
    dataversion?: { columns: string[]; data: unknown[][] };
  };
  const version = payload.dataversion ? rows(payload.dataversion)[0] : undefined;
  const systime = rows(payload.marketdata)
    .map((row) => String(row.SYSTIME ?? ""))
    .filter((value) => value.length >= 16)
    .sort()
    .pop() ?? "";
  lastBoard = {
    sessionDate: String(version?.trade_session_date ?? "").slice(0, 10),
    exchangeTime: systime || stampFromSeq(version?.seqnum),
  };
  const sec = new Map(rows(payload.securities).map((row) => [String(row.SECID), row]));
  const md = new Map(rows(payload.marketdata).map((row) => [String(row.SECID), row]));
  return UNIVERSE.map((item) => {
    const s = sec.get(item.secid);
    const m = md.get(item.secid);
    const minstep = num(s?.MINSTEP) ?? 1;
    const stepprice = num(s?.STEPPRICE) ?? minstep;
    return {
      secid: item.secid,
      name: item.name,
      go: num(s?.INITIALMARGIN) ?? 0,
      minstep,
      stepprice,
      mult: minstep ? stepprice / minstep : 1,
      last: num(m?.LAST),
      bid: num(m?.BID),
      offer: num(m?.OFFER),
      updated: m?.UPDATETIME ? String(m.UPDATETIME) : null,
    };
  });
}

export async function loadDaily(secid: string): Promise<Candle[]> {
  const out: Candle[] = [];
  let start = 0;
  for (let page = 0; page < 8; page += 1) {
    const payload = (await iss(
      `/engines/futures/markets/forts/securities/${secid}/candles.json?iss.meta=off&interval=24&from=2025-10-01&start=${start}`,
    )) as { candles: { columns: string[]; data: unknown[][] } };
    const chunk = rows(payload.candles);
    for (const row of chunk) {
      const open = num(row.open);
      const close = num(row.close);
      const begin = String(row.begin ?? "");
      if (!open || !close || begin.length < 10) continue;
      out.push({
        day: begin.slice(0, 10),
        open,
        close,
        high: num(row.high) ?? undefined,
        low: num(row.low) ?? undefined,
        volume: num(row.volume) ?? undefined,
      });
    }
    if (chunk.length < 500) break;
    start += chunk.length;
  }
  const byDay = new Map(out.map((candle) => [candle.day, candle]));
  return [...byDay.values()].sort((a, b) => a.day.localeCompare(b.day));
}

async function remember(key: string, payload: unknown): Promise<void> {
  await sql(
    `create table if not exists market_cache (
      key text primary key,
      payload text not null,
      updated_at timestamptz not null default now()
    )`,
  );
  await sql(
    `insert into market_cache (key, payload, updated_at) values ($1, $2, now())
     on conflict (key) do update set payload = excluded.payload, updated_at = now()`,
    [key, JSON.stringify(payload)],
  );
}

async function recall<T>(key: string): Promise<T | null> {
  try {
    const rows = await sql<{ payload: string }>("select payload from market_cache where key = $1", [key]);
    if (!rows[0]) return null;
    return JSON.parse(rows[0].payload) as T;
  } catch {
    return null;
  }
}

let marketMemo: { at: number; value: Awaited<ReturnType<typeof loadMarketFresh>> } | null = null;

async function loadMarketFresh(): Promise<{
  specsList: Spec[];
  candles: Map<string, Candle[]>;
  stale: string | null;
  sessionDate: string;
  exchangeTime: string;
}> {
  return loadMarketUncached();
}

export async function loadMarket(): Promise<{
  specsList: Spec[];
  candles: Map<string, Candle[]>;
  stale: string | null;
  sessionDate: string;
  exchangeTime: string;
}> {
  if (marketMemo && Date.now() - marketMemo.at < 45_000) return marketMemo.value;
  marketLoading ??= loadMarketUncached()
    .then((value) => {
      marketMemo = { at: Date.now(), value };
      return value;
    })
    .finally(() => {
      marketLoading = null;
    });
  return marketLoading;
}

let marketLoading: ReturnType<typeof loadMarketUncached> | null = null;

async function loadMarketUncached(): Promise<{
  specsList: Spec[];
  candles: Map<string, Candle[]>;
  stale: string | null;
  sessionDate: string;
  exchangeTime: string;
}> {
  let stale: string | null = null;
  let specsList: Spec[];
  try {
    specsList = await loadSpecs();
    await remember("specs", specsList);
    await remember("board", lastBoard);
  } catch (error) {
    const cached = await recall<Spec[]>("specs");
    const board = await recall<{ sessionDate: string; exchangeTime: string }>("board");
    if (!cached) throw error;
    specsList = cached;
    if (board) lastBoard = board;
    stale = error instanceof Error ? error.message : "котировки из кэша";
  }
  const candles = new Map<string, Candle[]>();
  const loaded = await Promise.all(
    specsList.map(async (spec) => {
      try {
        const series = await loadDaily(spec.secid);
        await remember(`candles:${spec.secid}`, series);
        return series;
      } catch (error) {
        const cached = await recall<Candle[]>(`candles:${spec.secid}`);
        if (!cached) throw error;
        stale = error instanceof Error ? error.message : "свечи из кэша";
        return cached;
      }
    }),
  );
  specsList.forEach((spec, i) => candles.set(spec.secid, loaded[i]));
  return { specsList, candles, stale, sessionDate: lastBoard.sessionDate, exchangeTime: lastBoard.exchangeTime };
}

const FUTOI_TICKER: Record<string, string> = {
  USDRUBF: "USDRUBF",
  EURRUBF: "EURRUBF",
  CNYRUBF: "CNYRUBF",
  GLDRUBF: "GLDRUBF",
  IMOEXF: "IMOEXF",
  BTCUSDF: "BT",
  ETHUSDF: "EH",
  SOLUSDF: "SO",
};

function futoiFromRows(ticker: string, raw: Record<string, unknown>[], delayed: boolean): FutoiBook | null {
  if (!raw.length) return null;
  const newest = raw.reduce((best, row) => {
    const stamp = `${row.tradedate ?? ""} ${row.tradetime ?? ""}`;
    const bestStamp = `${best.tradedate ?? ""} ${best.tradetime ?? ""}`;
    return stamp > bestStamp ? row : best;
  });
  const stampDate = String(newest.tradedate ?? "");
  const stampTime = String(newest.tradetime ?? "");
  const slice = raw.filter((row) => String(row.tradedate ?? "") === stampDate && String(row.tradetime ?? "") === stampTime);
  const fiz = slice.find((row) => String(row.clgroup) === "FIZ");
  const yur = slice.find((row) => String(row.clgroup) === "YUR");
  if (!fiz && !yur) return null;
  return {
    ticker,
    tradedate: stampDate,
    tradetime: stampTime,
    fiz: num(fiz?.pos) ?? 0,
    fizLong: num(fiz?.pos_long) ?? 0,
    fizShort: num(fiz?.pos_short) ?? 0,
    yur: num(yur?.pos) ?? 0,
    delayed,
  };
}

export async function loadFutoi(secid: string): Promise<FutoiBook | null> {
  const ticker = FUTOI_TICKER[secid] ?? secid;
  const token = process.env.MOEX_ALGOPACK_TOKEN?.trim() ?? "";
  if (token) {
    const payload = (await requestJson(
      `https://apim.moex.com/iss/analyticalproducts/futoi/securities/${ticker.toLowerCase()}.json?iss.meta=off&iss.only=futoi&latest=1`,
      { Authorization: `Bearer ${token}` },
      1,
    )) as { futoi?: { columns: string[]; data: unknown[][] } };
    const book = payload.futoi ? futoiFromRows(ticker, rows(payload.futoi), false) : null;
    if (book) return book;
  }
  const payload = (await iss(
    `/analyticalproducts/futoi/securities/${ticker.toLowerCase()}.json?iss.meta=off&iss.only=futoi&latest=1`,
    1,
  )) as { futoi?: { columns: string[]; data: unknown[][] } };
  if (!payload.futoi) return null;
  return futoiFromRows(ticker, rows(payload.futoi), true);
}

export async function loadNews(): Promise<NewsItem[]> {
  const payload = (await iss("/sitenews.json?iss.meta=off", 1)) as {
    sitenews?: { columns: string[]; data: unknown[][] };
  };
  if (!payload.sitenews) return [];
  return rows(payload.sitenews)
    .map((row) => ({ title: String(row.title ?? ""), published: String(row.published_at ?? "") }))
    .filter((item) => item.title)
    .slice(0, 30);
}

export function moscowNow(): { day: string; hm: string; weekday: number } {
  const fmt = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Europe/Moscow",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    weekday: "short",
    hourCycle: "h23",
  });
  const parts = Object.fromEntries(fmt.formatToParts(new Date()).map((part) => [part.type, part.value]));
  const weekdayMap: Record<string, number> = { Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6, Sun: 7 };
  return {
    day: `${parts.year}-${parts.month}-${parts.day}`,
    hm: `${parts.hour}:${parts.minute}`,
    weekday: weekdayMap[parts.weekday] ?? 0,
  };
}
