"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useGraph } from "@/hooks/useGraph";
import { countReviews, getGraphStats } from "@/lib/api";

/** Where someone lands: what waits for them, else the first steps while the memory is empty, else the memory. */
export default function HomePage() {
  const router = useRouter();
  const { agents, agentsLoaded, agentsError, loadAgents } = useGraph();

  useEffect(() => {
    void loadAgents();
  }, [loadAgents]);

  useEffect(() => {
    if (agentsError) router.replace("/studio"); // it says what is wrong
    if (!agentsLoaded) return;
    let left = false;
    const waits = countReviews()
      .then(({ waiting }) => waiting > 0)
      .catch(() => false);
    const knows = Promise.all(agents.slice(0, 5).map((agent) => getGraphStats(agent.id)))
      .then((stats) => stats.some((one) => one.node_count > 0))
      .catch(() => true);
    void Promise.all([waits, knows]).then(([something, anything]) => {
      if (!left) router.replace(something ? "/reviews" : anything ? "/studio" : "/start");
    });
    return () => {
      left = true;
    };
  }, [agents, agentsLoaded, agentsError, router]);

  return null;
}
