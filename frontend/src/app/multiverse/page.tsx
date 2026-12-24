"use client";

import Link from "next/link";
import Sidebar from "@/components/layout/Sidebar";
import CommandPaletteHost from "@/components/layout/CommandPaletteHost";
import NeuralMultiverse from "@/components/studio/NeuralMultiverse";
import { useOrgMay } from "@/hooks/useAccess";
import { WHY_NOT } from "@/lib/access";

export default function MultiversePage() {
  const allowed = useOrgMay("org.admin");
  return (
    <div className="w-screen h-screen flex overflow-hidden">
      <Sidebar />
      <CommandPaletteHost />
      <div className="flex-1 min-w-0 h-full">
        {allowed && <NeuralMultiverse />}
        {allowed === false && (
          <p role="note" className="p-6 text-sm text-zinc-400">
            This page shows all knowledge bases together. {WHY_NOT["org.admin"]}{" "}
            <Link href="/studio" className="underline">
              Open your own knowledge bases
            </Link>
          </p>
        )}
      </div>
    </div>
  );
}
