import type { Metadata } from "next";
import type { ReactNode } from "react";
import { Shell } from "@/components/Shell";
import "./globals.css";

export const metadata: Metadata = { title: "NEXUS", icons: { icon: "/icon.svg" } };

// Before the first paint, so that the page does not flash in the wrong theme.
const THEME = `try{document.documentElement.dataset.theme=localStorage.getItem("theme")||"dark"}catch{}`;

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <html lang="ru" data-theme="dark" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME }} />
      </head>
      <body>
        <Shell>{children}</Shell>
      </body>
    </html>
  );
}
