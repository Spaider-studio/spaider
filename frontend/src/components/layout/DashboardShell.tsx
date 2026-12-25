"use client";

import Sidebar from "@/components/layout/Sidebar";
import Header from "@/components/layout/Header";
import ModelNotice from "@/components/layout/ModelNotice";

export default function DashboardShell({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex h-screen overflow-hidden bg-[#0A0A0F]">
      <Sidebar />
      <div className="flex flex-col flex-1 min-w-0 overflow-hidden">
        <Header />
        <ModelNotice />
        <main className="flex flex-1 min-h-0 overflow-hidden">{children}</main>
      </div>
    </div>
  );
}
