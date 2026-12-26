"use client";

import { useEffect, useState } from "react";
import { useOrgMay } from "@/hooks/useAccess";

type Ends = { model: string; on: string; use: string; setting: string };
type TrainedEnds = { from: string; on: string };
type Health = { model_ends?: Ends | null; trained_model_ends?: TrainedEnds | null };

function dayOf(on: string) {
  const day = new Date(`${on}T00:00:00`);
  return { over: day <= new Date(), date: day.toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" }) };
}

const NOTICE = "border-b border-warn/30 bg-warn/10 px-4 py-2 text-sm text-warn";

function Configured({ ends }: { ends: Ends }) {
  const { over, date } = dayOf(ends.on);
  return (
    <p role="status" className={NOTICE}>
      {over
        ? `The provider switched ${ends.model} off on ${date}. Nothing new is learned until you change the model:`
        : `The provider switches ${ends.model} off on ${date}. After that, nothing new is learned. Change it before:`}{" "}
      <code className="whitespace-nowrap">
        {ends.setting === "LLM_MODEL" ? `spaider model ${ends.use}` : `${ends.setting}=${ends.use}`}
      </code>
    </p>
  );
}

function Trained({ ends }: { ends: TrainedEnds }) {
  const { over, date } = dayOf(ends.on);
  return (
    <p role="status" className={NOTICE}>
      {`A knowledge base answers with a model trained from ${ends.from}. The provider ${over ? "switched" : "switches"} it off on ${date}. Go back to the configured model${over ? "" : " before then"}:`}{" "}
      <code className="whitespace-nowrap">spaider finetune rollback &lt;knowledge base&gt;</code>
    </p>
  );
}

/** For administrators: the provider switches a model off that is in use. */
export default function ModelNotice() {
  const admin = useOrgMay("org.admin");
  const [health, setHealth] = useState<Health | null>(null);

  useEffect(() => {
    if (!admin) return;
    fetch("/api/health")
      .then((res) => res.json())
      .then((body) => setHealth(body))
      .catch(() => {});
  }, [admin]);

  if (!admin || !health) return null;
  return (
    <>
      {health.model_ends && <Configured ends={health.model_ends} />}
      {health.trained_model_ends && <Trained ends={health.trained_model_ends} />}
    </>
  );
}
