import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Kestrel Support · AI Agent",
  description: "Customer support AI agent: streaming chat, real-time voice, RAG with guardrails, multi-step tools.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className="h-full antialiased">
      <body className="h-full">{children}</body>
    </html>
  );
}
