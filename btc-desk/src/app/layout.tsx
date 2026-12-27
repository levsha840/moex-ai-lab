import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Бумажный биткоин",
  description: "Отдельный виртуальный счёт на 1 000 000 ₽ для ежедневной сделки по биткоину. Живая торговля выключена.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="ru">
      <body>{children}</body>
    </html>
  );
}
