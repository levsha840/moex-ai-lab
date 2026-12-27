import { readdir, readFile } from "node:fs/promises";
import { PGlite } from "@electric-sql/pglite";

const db = new PGlite("data/pglite");
const files = (await readdir("migrations")).filter((file) => file.endsWith(".sql")).sort();
for (const file of files) {
  await db.exec(await readFile(`migrations/${file}`, "utf8"));
}

await db.query(
  "insert into account (id, start_equity, cash, peak_equity, started_on) values (1, 1000000, 999712, 1000000, '2026-12-28')",
);

const opens = [
  ["USDRUBF", -1, 6, 82.05, 12301.09, 1000],
  ["EURRUBF", -1, 6, 87.99, 13156.01, 1000],
  ["CNYRUBF", -1, 81, 12.258, 983.39, 1000],
  ["GLDRUBF", -1, 82, 9620.9, 965.35, 1],
  ["IMOEXF", -1, 36, 2206.5, 2211.56, 10],
  ["BTCUSDF", -1, 77, 49110, 1025.77, 0.0819],
];

for (const [secid, side, lots, price, go, mult] of opens) {
  await db.query(
    "insert into positions (secid, side, lots, entry, entry_day, go, mult, opened_at) values ($1,$2,$3,$4,'2026-12-28',$5,$6,'2026-12-27 14:12:53+00')",
    [secid, side, lots, price, go, mult],
  );
  await db.query(
    "insert into fills (day, secid, action, side, lots, price, fee, pnl, reason, created_at) values ('2026-12-28',$1,'open',$2,$3,$4,$5,$6,$7,'2026-12-27 14:12:53+00')",
    [secid, side, lots, price, lots, -lots, "закрытие ниже уровня 20 сессий назад"],
  );
}

console.log("restored", (await db.query("select cash from account")).rows, (await db.query("select count(*)::int as n from positions")).rows);
await db.close();
