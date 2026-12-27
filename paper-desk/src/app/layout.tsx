import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Бумажный счёт Мосбиржи",
  description: "Виртуальный счёт на 1 000 000 ₽. Только наблюдение, живая торговля выключена.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="ru">
      <body>{children}</body>
    </html>
  );
}
