import { loadFutoi, loadNews, type Candle, type FutoiBook, type NewsItem, type Spec } from "./moex";

export const EXTEND = 0.02;

export type AgentLine = {
  secid: string;
  vote: number;
  note: string;
};

export type AgentReport = {
  id: string;
  name: string;
  conclusion: string;
  lines: AgentLine[];
};

export type DeskDecision = {
  secid: string;
  side: number;
  reason: string;
};

export type Analysis = {
  updated: string;
  agents: AgentReport[];
  decisions: DeskDecision[];
};

type DeskView = {
  equity: number;
  cash: number;
  margin: number;
  drawdown: number;
  positions: { secid: string; side: number; lots: number; unrealized: number }[];
};

function mom(closes: number[], span: number): number {
  if (closes.length < span + 1) return 0;
  const prev = closes[closes.length - 1];
  const base = closes[closes.length - 1 - span];
  if (prev > base) return 1;
  if (prev < base) return -1;
  return 0;
}

function sideWord(side: number): string {
  if (side > 0) return "лонг";
  if (side < 0) return "шорт";
  return "вне рынка";
}

function lotsWord(lots: number): string {
  const n = Math.abs(lots) % 100;
  const n1 = n % 10;
  if (n > 10 && n < 20) return `${lots} лотов`;
  if (n1 === 1) return `${lots} лот`;
  if (n1 >= 2 && n1 <= 4) return `${lots} лота`;
  return `${lots} лотов`;
}

function pct(value: number): string {
  return `${(value * 100).toFixed(2)}%`;
}

function historyBefore(candles: Candle[], day: string): Candle[] {
  return candles.filter((candle) => candle.day < day);
}

export function priceSide(candles: Candle[], day: string): { side: number; mom5: number; ret: number | null; reason: string } {
  const hist = historyBefore(candles, day);
  const closes = hist.map((candle) => candle.close);
  const side = mom(closes, 20);
  const mom5 = mom(closes, 5);
  const last = hist[hist.length - 1];
  const ret = last && last.open ? (last.close - last.open) / last.open : null;
  if (!side) return { side: 0, mom5, ret, reason: "нет хода за 20 сессий" };
  if (ret !== null && ((side > 0 && ret > EXTEND) || (side < 0 && ret < -EXTEND))) {
    return {
      side: 0,
      mom5,
      ret,
      reason: `прошлая сессия уже прошла ${pct(Math.abs(ret))} в сторону хода, вход пропущен`,
    };
  }
  return {
    side,
    mom5,
    ret,
    reason: side > 0 ? "закрытие выше уровня 20 сессий назад" : "закрытие ниже уровня 20 сессий назад",
  };
}

function newsFor(secid: string, news: NewsItem[]): NewsItem[] {
  const keys: Record<string, string[]> = {
    USDRUBF: ["доллар"],
    EURRUBF: ["евро"],
    CNYRUBF: ["юан"],
    GLDRUBF: ["золот"],
    IMOEXF: ["индекс мосбирж", "индекс ртс"],
    BTCUSDF: ["биткоин"],
    ETHUSDF: ["эфир", "ethereum"],
    SOLUSDF: ["солан"],
  };
  const words = keys[secid] ?? [];
  return news.filter((item) => {
    const title = item.title.toLowerCase();
    return words.some((word) => title.includes(word));
  }).slice(0, 3);
}

export async function analyze(input: {
  day: string;
  specs: Spec[];
  candles: Map<string, Candle[]>;
  desk: DeskView;
}): Promise<Analysis> {
  const futoi = new Map<string, FutoiBook | null>();
  const futoiErrors: string[] = [];
  let news: NewsItem[] = [];
  let newsError = "";
  const newsLoad = loadNews().then(
    (items) => {
      news = items;
    },
    (error: unknown) => {
      newsError = error instanceof Error ? error.message : "нет новостей";
    },
  );
  const books = await Promise.all(
    input.specs.map(async (spec) => {
      try {
        return { book: await loadFutoi(spec.secid), error: "" };
      } catch (error) {
        return { book: null, error: `${spec.secid}: ${error instanceof Error ? error.message : "нет FUTOI"}` };
      }
    }),
  );
  input.specs.forEach((spec, i) => {
    futoi.set(spec.secid, books[i].book);
    if (books[i].error) futoiErrors.push(books[i].error);
  });
  await newsLoad;

  const priceLines: AgentLine[] = [];
  const futoiLines: AgentLine[] = [];
  const bookLines: AgentLine[] = [];
  const newsLines: AgentLine[] = [];
  const decisions: DeskDecision[] = [];

  for (const spec of input.specs) {
    const series = input.candles.get(spec.secid) ?? [];
    const price = priceSide(series, input.day);
    const mom20 = mom(historyBefore(series, input.day).map((candle) => candle.close), 20);
    priceLines.push({
      secid: spec.secid,
      vote: price.side,
      note: `${sideWord(mom20)}. Ход за 5 сессий: ${sideWord(price.mom5)}. Прошлая сессия: ${price.ret === null ? "нет данных" : pct(price.ret)}. ${price.reason}.`,
    });

    const book = futoi.get(spec.secid);
    if (!book) {
      futoiLines.push({ secid: spec.secid, vote: 0, note: "позиции физиков и юриков недоступны" });
    } else {
      const fizSide = book.fiz > 0 ? 1 : book.fiz < 0 ? -1 : 0;
      const delay = book.delayed ? " Данные с задержкой." : "";
      futoiLines.push({
        secid: spec.secid,
        vote: fizSide,
        note: `Физики ${book.fiz > 0 ? "в лонге" : book.fiz < 0 ? "в шорте" : "ровно"} на ${Math.abs(Math.round(book.fiz)).toLocaleString("ru-RU")} контрактов. Юрики на ${Math.abs(Math.round(book.yur)).toLocaleString("ru-RU")}. Срез ${book.tradedate} ${book.tradetime}.${delay}`,
      });
    }

    const spread = spec.bid && spec.offer ? spec.offer - spec.bid : null;
    const wide = spread !== null && spec.minstep > 0 && spread > spec.minstep * 8;
    bookLines.push({
      secid: spec.secid,
      vote: 0,
      note: spec.last
        ? `Последняя ${spec.last}. Спрос ${spec.bid ?? "—"}, предложение ${spec.offer ?? "—"}${wide ? ". Спред широкий" : ""}.`
        : "нет живой цены",
    });

    const hits = newsFor(spec.secid, news);
    newsLines.push({
      secid: spec.secid,
      vote: 0,
      note: hits.length ? hits.map((item) => item.title).join(" ") : "свежих сообщений биржи по инструменту нет",
    });

    const pos = input.desk.positions.find((item) => item.secid === spec.secid);
    let reason = price.reason;
    if (pos && pos.side && price.side && pos.side !== price.side) {
      reason = `${price.reason}. Открытая позиция смотрит в другую сторону`;
    } else if (book && price.side && ((book.fiz > 0 && price.side < 0) || (book.fiz < 0 && price.side > 0))) {
      reason = `${price.reason}. Физики стоят против этого хода`;
    }
    decisions.push({ secid: spec.secid, side: price.side, reason });
  }

  const open = input.desk.positions.filter((item) => item.lots);
  const deskNote = open.length
    ? `Открыто позиций: ${open.length}. Нереализованный результат ${Math.round(open.reduce((sum, item) => sum + item.unrealized, 0)).toLocaleString("ru-RU")} ₽. Обеспечение ${Math.round(input.desk.margin).toLocaleString("ru-RU")} ₽.`
    : "Открытых позиций нет.";

  const priceSkips = decisions.filter((item) => item.side === 0).length;
  return {
    updated: new Date().toISOString(),
    decisions,
    agents: [
      {
        id: "price",
        name: "Цена",
        conclusion: priceSkips
          ? `Ход за 20 сессий задаёт сторону. На ${priceSkips} инструментах вход пропущен.`
          : "Ход за 20 сессий задаёт сторону по всем инструментам с данными.",
        lines: priceLines,
      },
      {
        id: "futoi",
        name: "Физики и юрики",
        conclusion: futoiErrors.length
          ? `Часть срезов не получена. ${futoiErrors[0]}`
          : "Срез открытых позиций физиков и юриков. На отрезке с июня по декабрь 2026 фильтр по этим позициям дал меньше, чем правило цены, поэтому сторону сделки он не меняет.",
        lines: futoiLines,
      },
      {
        id: "book",
        name: "Стакан",
        conclusion: "Спрос, предложение и последняя цена. Широкий спред отмечается, сторону не меняет.",
        lines: bookLines,
      },
      {
        id: "news",
        name: "Сообщения биржи",
        conclusion: newsError || (news[0] ? `Последнее сообщение: ${news[0].title}` : "Сообщений нет."),
        lines: newsLines,
      },
      {
        id: "universe",
        name: "Отбор бумаг",
        conclusion: "В сделках восемь вечных контрактов. Эфир и солана добавлены: на истории 2026 года они увеличили результат и не углубили просадку. Газпром, серебро и Nebius оставлены под наблюдением: доход выше, но просадка глубже. MicroStrategy и IREN на короткой истории 2026 года уменьшили результат книги. У ANT меньше 21 сессии. Сбер и RGBI за 2025–2026 на одном контракте дали минус. Срочные контракты Si, евро, юань, золото, индекс, RTS, Brent, газ, серебро и NASDAQ проверены ближним месяцем: добавление к книге углубляло просадку или срезало один из годов. Квартальный биткоин совпадает со стороной вечного биткоина и своей истории короче.",
        lines: [
          { secid: "ETHUSDF", vote: 0, note: "В торговом наборе. Позиции физиков и юриков читаются по коду EH." },
          { secid: "SOLUSDF", vote: 0, note: "В торговом наборе. Позиции физиков и юриков читаются по коду SO." },
          { secid: "GAZPF", vote: 0, note: "Наблюдение. В 2025 году просадка книги с Газпромом около 895 тыс. ₽." },
          { secid: "SLVRUBF", vote: 0, note: "Наблюдение. В 2026 году просадка книги с серебром около 811 тыс. ₽." },
          { secid: "NBISF", vote: 0, note: "Наблюдение. В 2026 году просадка книги с Nebius около 591 тыс. ₽." },
          { secid: "MSTRF", vote: 0, note: "Наблюдение. На короткой истории 2026 года книга с MicroStrategy заработала меньше." },
          { secid: "IRENF", vote: 0, note: "Наблюдение. На короткой истории 2026 года книга с IREN заработала меньше." },
          { secid: "ANTF", vote: 0, note: "Наблюдение. Истории меньше 21 сессии, сторона по ходу за 20 сессий ещё не считается." },
          { secid: "SBERF", vote: 0, note: "Наблюдение. Один контракт по тому же правилу за 2025–2026 дал минус." },
          { secid: "RGBIF", vote: 0, note: "Наблюдение. Один контракт по тому же правилу за 2025–2026 дал минус." },
          { secid: "Si", vote: 0, note: "Наблюдение. Один ближний месяц за 2024–2026 в плюсе, но книга с Si углубила просадку во всех трёх годах." },
          { secid: "BR", vote: 0, note: "Наблюдение. Добавление ближнего Brent ухудшило 2024 год и углубило просадку 2026 года." },
          { secid: "RI", vote: 0, note: "Наблюдение. Ближний RTS за 2025–2026 на одном контракте дал минус." },
          { secid: "SV", vote: 0, note: "Наблюдение. Ближнее серебро в 2026 году на одном контракте ушло примерно на 279 тыс. ₽ в минус." },
          { secid: "BT", vote: 0, note: "Наблюдение. История с ноября 2025. В 2026 году сторона совпала с вечным биткоином в 46 сессиях из 47." },
        ],
      },
      {
        id: "desk",
        name: "Счёт",
        conclusion: `${deskNote} Просадка от пика ${Math.round(input.desk.drawdown).toLocaleString("ru-RU")} ₽.`,
        lines: open.map((item) => ({
          secid: item.secid,
          vote: item.side,
          note: `${sideWord(item.side)}, ${lotsWord(item.lots)}, нереализованный результат ${Math.round(item.unrealized).toLocaleString("ru-RU")} ₽.`,
        })),
      },
    ],
  };
}
