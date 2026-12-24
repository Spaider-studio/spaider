"use client";

import { useCallback, useEffect, useState } from "react";
import { deleteAgent } from "@/lib/api";
import { NeedsOrgRight } from "@/components/shared/NeedsRight";
import { useGraph } from "@/hooks/useGraph";
import type { Agent } from "@/lib/types";
import { backendUrl } from "@/lib/constants";
import {
  Settings,
  Shield,
  Trash2,
  AlertTriangle,
  ExternalLink,
  Bot,
  RefreshCw,
  Info,
  ChevronRight,
  Brain,
  Activity,
  KeyRound,
} from "lucide-react";
import { useToast } from "@/components/shared/Toast";
import ConfirmDialog from "@/components/shared/ConfirmDialog";
import LoadingSpinner from "@/components/shared/LoadingSpinner";
import OwnKey from "@/components/shared/OwnKey";
import Sidebar from "@/components/layout/Sidebar";
import Header from "@/components/layout/Header";
import SystemSettingsToggle from "@/components/shared/SystemSettingsToggle";
import ServiceConnectivityPanel from "@/components/shared/ServiceConnectivityPanel";

export default function SettingsPage() {
  const { toast } = useToast();
  // null while it is asked, empty if there is no answer.
  const [health, setHealth] = useState<Health | null>(null);

  useEffect(() => {
    fetch("/api/health")
      .then((res) => res.json())
      .then((found: Health) => setHealth(found.version ? found : {}))
      .catch(() => setHealth({}));
  }, []);

  const { agents: readable, agentsLoaded, loadAgents: reload } = useGraph();
  const agents = readable.filter((agent) => agent.actions?.includes("kb.manage") ?? true);
  const [loadingAgents, setLoadingAgents] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Agent | null>(null);
  const [deleting, setDeleting] = useState(false);

  const loadAgents = useCallback(async () => {
    setLoadingAgents(true);
    await reload(true);
    setLoadingAgents(false);
  }, [reload]);

  useEffect(() => {
    void loadAgents();
  }, [loadAgents]);

  async function handleDelete() {
    if (!deleteTarget) return;
    setDeleting(true);
    try {
      await deleteAgent(deleteTarget.id);
      toast(`Agent "${deleteTarget.name}" and all its data erased`, "success");
      await reload(true);
    } catch (e) {
      toast(e instanceof Error ? e.message : "Erasure failed", "error");
    } finally {
      setDeleting(false);
      setDeleteTarget(null);
    }
  }

  return (
    <div className="flex h-screen overflow-hidden bg-[#0A0A0F]">
      <Sidebar />
      <div className="flex flex-col flex-1 min-w-0 overflow-hidden">
        <Header />

        <div className="flex-1 overflow-y-auto p-6">
          <div className="max-w-2xl mx-auto">
            {/* Header */}
            <div className="mb-8">
              <h1 className="text-2xl font-bold text-[#E4E4E7] mb-1">Settings</h1>
              <p className="text-sm text-[#A1A1AA]">
                See how this server runs, and erase what should not be kept
              </p>
            </div>

            {/* About */}
            <Section title="About" icon={<Info className="w-4 h-4" />}>
              <div className="grid grid-cols-2 gap-4">
                {about(health).map((item) => (
                  <div key={item.label} className="flex flex-col gap-0.5">
                    <span className="text-xs text-[#8B93A3]">{item.label}</span>
                    <span className="text-sm text-[#E4E4E7] font-mono">{item.value}</span>
                  </div>
                ))}
              </div>
            </Section>

            <Section title="Your key" icon={<KeyRound className="w-4 h-4" />}>
              <OwnKey />
            </Section>

            {/* Service Connectivity */}
            <Section title="Service Connectivity" icon={<Activity className="w-4 h-4" />}>
              <ServiceConnectivityPanel />
            </Section>

            {/* API Configuration */}
            <Section title="API Configuration" icon={<Settings className="w-4 h-4" />}>
              <div className="flex flex-col gap-3">
                <ConfigRow
                  label="API Endpoint"
                  value={backendUrl()}
                  hint={
                    backendUrl().startsWith("/")
                      ? "The API serves this Studio on its own address"
                      : "Set NEXT_PUBLIC_BACKEND_URL when the Studio is built to change it"
                  }
                />
              </div>
              <a
                href="https://github.com/Spaider-studio/spaider"
                target="_blank"
                rel="noopener noreferrer"
                className="mt-4 flex items-center gap-2 text-xs text-[#3B82F6] hover:text-[#60A5FA] transition-colors"
              >
                View documentation <ExternalLink className="w-3 h-3" />
              </a>
            </Section>

            {/* GDPR */}
            <Section
              title="Erase data (GDPR)"
              icon={<Shield className="w-4 h-4" />}
            >
              <div className="bg-[#0A0A0F] border border-[#2A2A35] rounded-lg p-4 mb-4">
                <div className="flex items-start gap-3">
                  <AlertTriangle className="w-4 h-4 text-[#F59E0B] flex-shrink-0 mt-0.5" />
                  <p className="text-xs text-[#A1A1AA] leading-relaxed">
                    This deletes an agent with everything stored for it: facts, original texts, proposals, datasets,
                    keys and its audit log. It <strong className="text-[#E4E4E7]">cannot be undone</strong>. One
                    entry stays that says when it was erased and by whom, without content.
                    <br />
                    Not reached from here: backups and exports, knowledge another agent copied, what was sent to a
                    language model or training provider
                    {health?.services?.kafka && health.services.kafka !== "disabled" &&
                      ", and messages in Kafka, which it drops after its retention time (7 days by default)"}
                    .
                  </p>
                </div>
              </div>

              <div className="flex flex-col gap-2">
                <div className="flex items-center justify-between mb-1">
                  <span className="text-sm text-[#E4E4E7] font-medium">Agent Data Erasure</span>
                  <button
                    onClick={loadAgents}
                    disabled={loadingAgents}
                    className="flex items-center gap-1.5 text-xs text-[#8B93A3] hover:text-[#A1A1AA] transition-colors disabled:opacity-50"
                  >
                    <RefreshCw className={`w-3 h-3 ${loadingAgents ? "animate-spin" : ""}`} />
                    Refresh
                  </button>
                </div>

                {!agentsLoaded || loadingAgents ? (
                  <div className="flex justify-center py-4">
                    <LoadingSpinner size="sm" />
                  </div>
                ) : agents.length === 0 ? (
                  <div className="flex items-center gap-2 py-3 text-xs text-[#8B93A3]">
                    <Bot className="w-4 h-4" />
                    {readable.length === 0 ? "No agents registered" : "Only stewards can erase an agent"}
                  </div>
                ) : (
                  <div className="flex flex-col gap-2">
                    {agents.map((agent) => (
                      <div
                        key={agent.id}
                        className="flex items-center justify-between py-3 px-4 bg-[#0A0A0F] border border-[#2A2A35] rounded-lg"
                      >
                        <div className="flex items-center gap-3">
                          <Bot className="w-4 h-4 text-[#8B93A3]" />
                          <div>
                            <div className="text-sm text-[#E4E4E7]">{agent.name}</div>
                            <div className="text-[11px] text-[#8B93A3] font-mono">{agent.id}</div>
                          </div>
                        </div>
                        <button
                          onClick={() => setDeleteTarget(agent)}
                          className="flex items-center gap-1.5 px-3 py-1.5 bg-[#EF4444]/10 hover:bg-[#EF4444]/20 border border-[#EF4444]/20 hover:border-[#EF4444]/40 text-[#EF4444] text-xs rounded-lg transition-all"
                        >
                          <Trash2 className="w-3 h-3" />
                          Erase All Data
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </Section>

            {/* Autonomous Systems */}
            <Section title="Autonomous Systems" icon={<Brain className="w-4 h-4" />}>
              <NeedsOrgRight right="org.admin">
                <SystemSettingsToggle />
              </NeedsOrgRight>
            </Section>

            {/* Keyboard shortcuts */}
            <Section title="Keyboard Shortcuts" icon={<ChevronRight className="w-4 h-4" />}>
              <div className="flex flex-col gap-0">
                {[
                  { key: "⌘K / Ctrl+K", description: "Open command palette" },
                  { key: "Esc", description: "Close the command palette or a dialog" },
                  { key: "Enter", description: "Submit query" },
                ].map((s, i, arr) => (
                  <div
                    key={s.key}
                    className={`flex items-center justify-between py-2.5 ${
                      i < arr.length - 1 ? "border-b border-[#1A1A25]" : ""
                    }`}
                  >
                    <span className="text-sm text-[#A1A1AA]">{s.description}</span>
                    <kbd className="px-2 py-0.5 bg-[#1A1A25] border border-[#2A2A35] rounded text-xs font-mono text-[#A1A1AA]">
                      {s.key}
                    </kbd>
                  </div>
                ))}
              </div>
            </Section>
          </div>
        </div>
      </div>

      <ConfirmDialog
        open={!!deleteTarget}
        onOpenChange={(open) => {
          if (!open && !deleting) setDeleteTarget(null);
        }}
        title={`Erase all data for "${deleteTarget?.name}"?`}
        description="Everything stored for this agent is deleted, and its keys stop working. This cannot be undone."
        confirmLabel="Erase All Data"
        onConfirm={handleDelete}
        destructive
        loading={deleting}
      />
    </div>
  );
}

interface Health {
  version?: string;
  runtime?: string;
  services?: Record<string, string>;
}

/** What the server says about itself. A service that is switched off is replaced by something named here. */
function about(health: Health | null): { label: string; value: string }[] {
  const waiting = health === null ? "…" : "unknown";
  const service = (key: string, used: string, instead: string) => {
    const state = health?.services?.[key];
    if (!state) return waiting;
    return state === "disabled" ? instead : state === "unavailable" ? `${used} (not reachable)` : used;
  };
  const runtime: Record<string, string> = { container: "In a container", native: "Directly on this machine" };
  return [
    { label: "Version", value: health?.version ?? waiting },
    { label: "Runs", value: runtime[health?.runtime ?? ""] ?? waiting },
    { label: "Knowledge", value: service("neo4j", "Neo4j", waiting) },
    { label: "Short-term data", value: service("redis", "Redis", "In the API, without Redis") },
    { label: "Queue", value: service("kafka", "Apache Kafka", "In the API, without Kafka") },
    { label: "Audit log and usage", value: service("clickhouse", "ClickHouse", "In Neo4j, without ClickHouse") },
  ];
}

function Section({
  title,
  icon,
  children,
}: {
  title: string;
  icon: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div className="mb-6 bg-[#12121A] border border-[#2A2A35] rounded-xl overflow-hidden">
      <div className="flex items-center gap-2 px-5 py-3 border-b border-[#2A2A35] bg-[#0D0D15]">
        <span className="text-[#8B93A3]">{icon}</span>
        <span className="text-sm font-semibold text-[#E4E4E7]">{title}</span>
      </div>
      <div className="p-5">{children}</div>
    </div>
  );
}

function ConfigRow({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="flex flex-col gap-0.5">
      <div className="flex items-center justify-between">
        <span className="text-xs text-[#A1A1AA]">{label}</span>
        <code className="text-xs text-[#3B82F6] font-mono bg-[#3B82F6]/10 px-2 py-0.5 rounded">
          {value}
        </code>
      </div>
      {hint && <span className="text-[10px] text-[#8B93A3]">{hint}</span>}
    </div>
  );
}
