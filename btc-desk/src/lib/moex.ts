import { readFileSync } from "node:fs";
import tls from "node:tls";
import { Agent, fetch as undiciFetch } from "undici";

const ISS = "https://iss.moex.com/iss";

export const SECID = "BTCUSDF";
export const NAME = "Биткоин, вечный";

export type Spec = {
  secid: string;
  name: string;
  go: number;
  mult: number;
  last: number | null;
  bid: number | null;
  offer: number | null;
  updated: string | null;
};

export type Candle = { day: string; open: number; close: number; high: number; low: number };

export type Bar = { begin: string; open: number; close: number; high: number; low: number };

export type FutoiBook = {
  tradedate: string;
  tradetime: string;
  fiz: number;
  yur: number;
  delayed: boolean;
};

let lastBoard = { sessionDate: "", exchangeTime: "" };

function moexCa(): string[] {
  const root = readFileSync("certs/russian_trusted_root_ca.pem", "utf8");
  const sub = readFileSync("certs/russian_trusted_sub_ca.pem", "utf8");
  return [root, sub, ...tls.rootCertificates];
}

export function boardClock(): { sessionDate: string; exchangeTime: string } {
  return lastBoard;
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
        headers: { accept: "application/json", "user-agent": "btc-desk", ...headers },
      });
      if (!response.ok) throw new Error(`MOEX ${response.status}`);
      return await response.json();
    } catch (error) {
      last = error;
      await new Promise((resolve) => setTimeout(resolve, 400 * (attempt + 1)));
    }
  }
  const message = last instanceof Error ? last.message : "нет ответа";
  throw new Error(`биржа не ответила: ${message}`);
}

function rows(block: { columns: string[]; data: unknown[][] }): Record<string, unknown>[] {
  return block.data.map((row) => Object.fromEntries(block.columns.map((col, i) => [col, row[i]])));
}

function num(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

export async function loadSpec(): Promise<Spec> {
  const payload = (await requestJson(
    `${ISS}/engines/futures/markets/forts/boards/RFUD/securities/${SECID}.json?iss.meta=off&securities.columns=SECID,INITIALMARGIN,MINSTEP,STEPPRICE&marketdata.columns=SECID,LAST,BID,OFFER,UPDATETIME,SYSTIME`,
  )) as {
    securities: { columns: string[]; data: unknown[][] };
    marketdata: { columns: string[]; data: unknown[][] };
    dataversion?: { columns: string[]; data: unknown[][] };
  };
  const version = payload.dataversion ? rows(payload.dataversion)[0] : undefined;
  const market = rows(payload.marketdata)[0] ?? {};
  const sec = rows(payload.securities)[0] ?? {};
  lastBoard = {
    sessionDate: String(version?.trade_session_date ?? "").slice(0, 10),
    exchangeTime: String(market.SYSTIME ?? ""),
  };
  const minstep = num(sec.MINSTEP) ?? 1;
  const stepprice = num(sec.STEPPRICE) ?? minstep;
  return {
    secid: SECID,
    name: NAME,
    go: num(sec.INITIALMARGIN) ?? 0,
    mult: minstep ? stepprice / minstep : 1,
    last: num(market.LAST),
    bid: num(market.BID),
    offer: num(market.OFFER),
    updated: market.UPDATETIME ? String(market.UPDATETIME) : null,
  };
}

export async function loadBars(fromDay: string): Promise<Bar[]> {
  const out: Bar[] = [];
  let start = 0;
  for (let page = 0; page < 40; page += 1) {
    const payload = (await requestJson(
      `${ISS}/engines/futures/markets/forts/securities/${SECID}/candles.json?iss.meta=off&interval=10&from=${fromDay}&start=${start}`,
    )) as { candles: { columns: string[]; data: unknown[][] } };
    const chunk = rows(payload.candles);
    for (const row of chunk) {
      const open = num(row.open);
      const close = num(row.close);
      const begin = String(row.begin ?? "");
      if (!open || !close || begin.length < 16) continue;
      out.push({
        begin,
        open,
        close,
        high: num(row.high) ?? close,
        low: num(row.low) ?? close,
      });
    }
    if (chunk.length < 500) break;
    start += chunk.length;
  }
  const byBegin = new Map(out.map((bar) => [bar.begin, bar]));
  return [...byBegin.values()].sort((a, b) => a.begin.localeCompare(b.begin));
}

export async function loadDaily(): Promise<Candle[]> {
  const out: Candle[] = [];
  let start = 0;
  for (let page = 0; page < 4; page += 1) {
    const payload = (await requestJson(
      `${ISS}/engines/futures/markets/forts/securities/${SECID}/candles.json?iss.meta=off&interval=24&from=2026-09-01&start=${start}`,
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
        high: num(row.high) ?? close,
        low: num(row.low) ?? close,
      });
    }
    if (chunk.length < 500) break;
    start += chunk.length;
  }
  const byDay = new Map(out.map((candle) => [candle.day, candle]));
  return [...byDay.values()].sort((a, b) => a.day.localeCompare(b.day));
}

export async function loadFutoi(): Promise<FutoiBook | null> {
  const token = process.env.MOEX_ALGOPACK_TOKEN?.trim() ?? "";
  const read = async (url: string, headers: Record<string, string>, delayed: boolean) => {
    const payload = (await requestJson(url, headers, 1)) as { futoi?: { columns: string[]; data: unknown[][] } };
    if (!payload.futoi?.data?.length) return null;
    const raw = rows(payload.futoi);
    const newest = raw.reduce((best, row) => {
      const stamp = `${row.tradedate ?? ""} ${row.tradetime ?? ""}`;
      const bestStamp = `${best.tradedate ?? ""} ${best.tradetime ?? ""}`;
      return stamp > bestStamp ? row : best;
    });
    const slice = raw.filter(
      (row) => String(row.tradedate ?? "") === String(newest.tradedate ?? "") && String(row.tradetime ?? "") === String(newest.tradetime ?? ""),
    );
    const fiz = slice.find((row) => String(row.clgroup) === "FIZ");
    const yur = slice.find((row) => String(row.clgroup) === "YUR");
    if (!fiz && !yur) return null;
    return {
      tradedate: String(newest.tradedate ?? ""),
      tradetime: String(newest.tradetime ?? ""),
      fiz: num(fiz?.pos) ?? 0,
      yur: num(yur?.pos) ?? 0,
      delayed,
    };
  };
  if (token) {
    const live = await read(
      "https://apim.moex.com/iss/analyticalproducts/futoi/securities/bt.json?iss.meta=off&iss.only=futoi&latest=1",
      { Authorization: `Bearer ${token}` },
      false,
    );
    if (live) return live;
  }
  return read(`${ISS}/analyticalproducts/futoi/securities/bt.json?iss.meta=off&iss.only=futoi&latest=1`, {}, true);
}

export function moscowNow(): { day: string; hm: string } {
  const fmt = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Europe/Moscow",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
  const parts = Object.fromEntries(fmt.formatToParts(new Date()).map((part) => [part.type, part.value]));
  return { day: `${parts.year}-${parts.month}-${parts.day}`, hm: `${parts.hour}:${parts.minute}` };
}
