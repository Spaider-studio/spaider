"use client";

import { useEffect, useState } from "react";
import { useOrgMay } from "@/hooks/useAccess";

type Ends = { model: string; on: string; use: string; setting: string };

/** For administrators: the provider switches the configured model off, and after that nothing is learned. */
export default function ModelNotice() {
  const admin = useOrgMay("org.admin");
  const [ends, setEnds] = useState<Ends | null>(null);

  useEffect(() => {
    if (!admin) return;
    fetch("/api/health")
      .then((res) => res.json())
      .then((health) => setEnds(health?.model_ends ?? null))
      .catch(() => {});
  }, [admin]);

  if (!admin || !ends) return null;
  const day = new Date(`${ends.on}T00:00:00`);
  const over = day <= new Date();
  const date = day.toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" });
  return (
    <p role="status" className="border-b border-amber-500/40 bg-amber-500/10 px-4 py-2 text-sm text-amber-100">
      {over
        ? `The provider switched ${ends.model} off on ${date}. Nothing new is learned until you change the model:`
        : `The provider switches ${ends.model} off on ${date}. After that, nothing new is learned. Change it before:`}{" "}
      <code className="whitespace-nowrap">
        {ends.setting === "LLM_MODEL" ? `spaider model ${ends.use}` : `${ends.setting}=${ends.use}`}
      </code>
    </p>
  );
}
