"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useGraph } from "@/hooks/useGraph";
import { getGraphStats } from "@/lib/api";

/** Where someone lands: the first steps while the memory is empty, the graph as soon as there is one. */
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
    Promise.all(agents.slice(0, 5).map((agent) => getGraphStats(agent.id)))
      .then((stats) => stats.some((one) => one.node_count > 0))
      .catch(() => true)
      .then((something) => {
        if (!left) router.replace(something ? "/studio" : "/start");
      });
    return () => {
      left = true;
    };
  }, [agents, agentsLoaded, agentsError, router]);

  return null;
}
