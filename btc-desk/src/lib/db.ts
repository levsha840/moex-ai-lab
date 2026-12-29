import { mkdir, readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { PGlite } from "@electric-sql/pglite";
import pg from "pg";

const databaseUrl = process.env.DATABASE_URL?.trim() ?? "";
const store = globalThis as typeof globalThis & {
  btcDeskPool?: pg.Pool;
  btcDeskLocal?: Promise<PGlite>;
};

export async function sql<T = Record<string, unknown>>(
  text: string,
  params: unknown[] = [],
): Promise<T[]> {
  if (databaseUrl !== "") {
    store.btcDeskPool ??= new pg.Pool({ connectionString: databaseUrl, max: 5 });
    return (await store.btcDeskPool.query(text, params)).rows as T[];
  }
  store.btcDeskLocal ??= startLocal().catch((error: unknown) => {
    store.btcDeskLocal = undefined;
    throw error;
  });
  return (await (await store.btcDeskLocal).query<T>(text, params)).rows;
}

async function startLocal(): Promise<PGlite> {
  const dataDir = process.env.BTC_DESK_DATA?.trim() || "data/pglite";
  await mkdir(path.dirname(dataDir), { recursive: true });
  const db = new PGlite(dataDir);
  const files = (await readdir("migrations").catch(() => [])).filter((file) => file.endsWith(".sql")).sort();
  for (const file of files) {
    await db.exec(await readFile(`migrations/${file}`, "utf8"));
  }
  return db;
}
