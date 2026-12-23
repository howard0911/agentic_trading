import type { Metadata } from "next";
import { IBM_Plex_Mono, IBM_Plex_Sans, Noto_Sans_TC } from "next/font/google";
import "./globals.css";
import "@xyflow/react/dist/style.css";

const plexSans = IBM_Plex_Sans({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-plex-sans",
  display: "swap",
});

const plexMono = IBM_Plex_Mono({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-plex-mono",
  display: "swap",
});

const notoSansTc = Noto_Sans_TC({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-noto-tc",
  display: "swap",
});

export const metadata: Metadata = {
  title: "Agentic Trading Desk — 多市場自動交易桌",
  description:
    "24/7 dual-market multi-agent trading desk with live execution pipeline and deterministic risk controls.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="zh-Hant"
      className={`dark ${plexSans.variable} ${plexMono.variable} ${notoSansTc.variable}`}
    >
      <body className="min-h-screen antialiased selection:bg-zinc-700 selection:text-zinc-50">
        {children}
      </body>
    </html>
  );
}
