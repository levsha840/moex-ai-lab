import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Бумажный биткоин",
  description: "Отдельный виртуальный счёт на 100 000 ₽ для внутридневной спекуляции биткоином на 10-минутных свечах. Живая торговля выключена.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="ru">
      <body>{children}</body>
    </html>
  );
}
