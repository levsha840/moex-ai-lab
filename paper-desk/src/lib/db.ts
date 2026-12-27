import { mkdir, readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { PGlite } from "@electric-sql/pglite";
import pg from "pg";

const databaseUrl = process.env.DATABASE_URL?.trim() ?? "";
const store = globalThis as typeof globalThis & {
  paperDeskPool?: pg.Pool;
  paperDeskLocal?: Promise<PGlite>;
};

export async function sql<T = Record<string, unknown>>(
  text: string,
  params: unknown[] = [],
): Promise<T[]> {
  if (databaseUrl !== "") {
    store.paperDeskPool ??= new pg.Pool({ connectionString: databaseUrl, max: 5 });
    return (await store.paperDeskPool.query(text, params)).rows as T[];
  }
  store.paperDeskLocal ??= startLocal().catch((error: unknown) => {
    store.paperDeskLocal = undefined;
    throw error;
  });
  return (await (await store.paperDeskLocal).query<T>(text, params)).rows;
}

async function startLocal(): Promise<PGlite> {
  const dataDir = process.env.PAPER_DESK_DATA?.trim() || "data/pglite";
  await mkdir(path.dirname(dataDir), { recursive: true });
  const db = new PGlite(dataDir);
  const files = (await readdir("migrations").catch(() => [])).filter((file) => file.endsWith(".sql")).sort();
  for (const file of files) {
    await db.exec(await readFile(`migrations/${file}`, "utf8"));
  }
  return db;
}
