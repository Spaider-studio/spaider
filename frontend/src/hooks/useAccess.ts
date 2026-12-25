import { useEffect } from "react";
import { create } from "zustand";
import { whoAmI, type WhoAmI } from "@/lib/api";
import type { KbRight, OrgRight } from "@/lib/access";
import { useGraph } from "@/hooks/useGraph";

interface MeState {
  me: WhoAmI | null;
  /** The question failed. The API still decides, so nothing is switched off because of it. */
  failed: boolean;
  load: () => Promise<void>;
  forget: () => void;
}

let pending: Promise<void> | null = null;

/** Who is signed in. Asked once, however many components need it. */
export const useMe = create<MeState>((set, get) => ({
  me: null,
  failed: false,
  load: () => {
    if (get().me) return Promise.resolve();
    pending ??= whoAmI()
      .then((me) => set({ me, failed: false }))
      .catch(() => set({ failed: true }))
      .finally(() => {
        pending = null;
      });
    return pending;
  },
  forget: () => set({ me: null, failed: false }),
}));

/** Whether the person may do this in their organization. Undefined until it is known. */
export function useOrgMay(right: OrgRight): boolean | undefined {
  const { me, failed, load } = useMe();
  useEffect(() => {
    void load();
  }, [load]);
  if (failed) return true;
  return me ? (me.org_actions?.includes(right) ?? true) : undefined;
}

/** Whether the person may do this with a knowledge base. Undefined until it is known. */
export function useKbMay(right: KbRight, agentId: string | null): boolean | undefined {
  const agent = useGraph((state) => state.agents.find((one) => one.id === agentId));
  const loaded = useGraph((state) => state.agentsLoaded);
  const loadAgents = useGraph((state) => state.loadAgents);
  useEffect(() => {
    void loadAgents();
  }, [loadAgents]);
  if (agent) return agent.actions?.includes(right) ?? true;
  // The list has every knowledge base the person can read.
  return loaded ? false : undefined;
}

/** Whether there is an audit log the person may read: of the chosen knowledge base, or of any while all are chosen. */
export function useMayAudit(): boolean {
  const org = useOrgMay("org.audit");
  // An auditor may not see the knowledge base itself, so theirs is not in the list.
  const any = useMe((state) => state.me?.may_audit ?? true);
  const chosen = useGraph((state) => state.agents.find((one) => one.id === state.agentId));
  return org === true || (chosen ? (chosen.actions?.includes("kb.audit") ?? true) : any);
}
