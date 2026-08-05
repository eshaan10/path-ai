import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Path AI — codebase understanding",
  description: "Ask questions about any GitHub repo and get answers with file:line citations.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen">{children}</body>
    </html>
  );
}
