import type { Metadata, Viewport } from "next";
import { Inter } from "next/font/google";
import "./globals.css";
import { ToastProvider } from "@/components/shared/Toast";
import { MemoryModeProvider } from "@/context/MemoryModeContext";
import AuthGate from "@/components/shared/AuthGate";

const inter = Inter({
  subsets: ["latin"],
  variable: "--font-inter",
});

export const metadata: Metadata = {
  title: "SpAIder Studio",
  description: "What your agents remember, and what you approve",
  keywords: ["knowledge graph", "AI", "agents", "memory"],
};

export const viewport: Viewport = {
  themeColor: "#0A0A0F",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en" className="dark">
      <body
        className={`${inter.variable} font-sans bg-[#0A0A0F] text-[#E4E4E7] min-h-screen antialiased`}
      >
        <ToastProvider>
          <MemoryModeProvider>
            <AuthGate>{children}</AuthGate>
          </MemoryModeProvider>
        </ToastProvider>
      </body>
    </html>
  );
}
