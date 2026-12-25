import type { Metadata, Viewport } from "next";
import { Schibsted_Grotesk } from "next/font/google";
import "./globals.css";
import { ToastProvider } from "@/components/shared/Toast";
import { MemoryModeProvider } from "@/context/MemoryModeContext";
import AuthGate from "@/components/shared/AuthGate";

const face = Schibsted_Grotesk({
  subsets: ["latin", "latin-ext"],
  variable: "--font-face",
});

export const metadata: Metadata = {
  title: "SpAIder Studio",
  description: "What your agents remember, and what you approve",
  keywords: ["knowledge graph", "AI", "agents", "memory"],
};

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#DFE9E7" },
    { media: "(prefers-color-scheme: dark)", color: "#0B4F51" },
  ],
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en" className={face.variable}>
      <body
        className="font-sans bg-ground text-ink min-h-screen antialiased"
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
