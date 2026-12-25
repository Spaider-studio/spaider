"use client";

import Sidebar from "@/components/layout/Sidebar";
import Header from "@/components/layout/Header";

export default function DashboardShell({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex h-dvh flex-col-reverse overflow-hidden bg-ground md:flex-row">
      <Sidebar />
      <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        <Header />
        <main className="flex flex-1 min-h-0 overflow-hidden">{children}</main>
      </div>
    </div>
  );
}
