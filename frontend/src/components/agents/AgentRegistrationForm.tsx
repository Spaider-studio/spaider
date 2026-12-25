"use client";

import { useState } from "react";
import { Plus, ShieldCheck, X } from "lucide-react";
import { createAgent } from "@/lib/api";
import type { AgentCreateRequest } from "@/lib/api";
import type { Agent, ClearanceLevel } from "@/lib/types";
import { CLEARANCE_LABELS } from "@/lib/types";
import LoadingSpinner from "@/components/shared/LoadingSpinner";

const DEFAULT_PERMISSIONS = ["read", "write", "delete"];

/** Tailwind classes for each clearance level — active (selected) state. */
const LEVEL_ACTIVE: Record<ClearanceLevel, string> = {
  1: "bg-quiet/15  border-edge  text-quiet",
  2: "bg-quiet/15  border-edge  text-ink",
  3: "bg-warn/15  border-warn/30  text-warn",
  4: "bg-warn/15 border-warn/30 text-warn",
  5: "bg-no/15   border-no/30   text-no",
};

/** Tailwind classes for the inline label strip below the selector. */
const LEVEL_LABEL_COLOR: Record<ClearanceLevel, string> = {
  1: "text-quiet",
  2: "text-quiet",
  3: "text-warn",
  4: "text-warn",
  5: "text-no",
};

/** Dot color shown next to the label for quick visual scanning. */
const LEVEL_DOT: Record<ClearanceLevel, string> = {
  1: "bg-quiet",
  2: "bg-quiet",
  3: "bg-mark",
  4: "bg-warn",
  5: "bg-no",
};

const CLEARANCE_LEVELS: ClearanceLevel[] = [1, 2, 3, 4, 5];

interface Props {
  onSuccess: (agent: Agent) => void;
  onClose: () => void;
}

export default function AgentRegistrationForm({ onSuccess, onClose }: Props) {
  const [name, setName]               = useState("");
  const [description, setDescription] = useState("");
  const [permissions, setPermissions] = useState<Set<string>>(new Set(["read", "write"]));
  const [clearanceLevel, setClearanceLevel] = useState<ClearanceLevel>(1);
  const [creating, setCreating]       = useState(false);
  const [error, setError]             = useState<string | null>(null);

  function togglePermission(p: string) {
    const next = new Set(permissions);
    if (next.has(p)) next.delete(p);
    else next.add(p);
    setPermissions(next);
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    setCreating(true);
    setError(null);
    try {
      const payload: AgentCreateRequest = {
        name:            name.trim(),
        description:     description.trim() || undefined,
        permissions:     Array.from(permissions),
        clearance_level: clearanceLevel,
      };
      const agent = await createAgent(payload);
      onSuccess(agent);
    } catch (err) {
      setError(err instanceof Error ? err.message : "It could not be created");
    } finally {
      setCreating(false);
    }
  }

  return (
    <div className="mb-6 bg-card border border-line rounded-xl overflow-hidden">
      {/* ── Header ───────────────────────────────────────────────────────── */}
      <div className="flex items-center justify-between px-5 py-3 border-b border-line bg-ground">
        <h2 className="text-sm font-semibold text-ink">New knowledge base</h2>
        <button
          onClick={onClose}
          className="text-quiet hover:text-quiet transition-colors"
          aria-label="Close registration form"
        >
          <X className="w-4 h-4" />
        </button>
      </div>

      <form onSubmit={handleSubmit} className="p-5 flex flex-col gap-4">
        {/* ── Agent Name ─────────────────────────────────────────────────── */}
        <div className="flex flex-col gap-1.5">
          <label className="text-xs text-quiet font-medium">
            Name <span className="text-no">*</span>
          </label>
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="for example, shop-website"
            className="bg-ground border border-line rounded-lg px-3 py-2 text-sm text-ink placeholder-quiet focus:outline-none focus:border-main/50 transition-colors"
            required
            autoFocus
          />
        </div>

        {/* ── Description ────────────────────────────────────────────────── */}
        <div className="flex flex-col gap-1.5">
          <label className="text-xs text-quiet font-medium">Description</label>
          <input
            type="text"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Optional description"
            className="bg-ground border border-line rounded-lg px-3 py-2 text-sm text-ink placeholder-quiet focus:outline-none focus:border-main/50 transition-colors"
          />
        </div>

        {/* ── Permissions ────────────────────────────────────────────────── */}
        <div className="flex flex-col gap-2">
          <label className="text-xs text-quiet font-medium">Permissions</label>
          <div className="flex items-center gap-2">
            {DEFAULT_PERMISSIONS.map((p) => (
              <button
                key={p}
                type="button"
                onClick={() => togglePermission(p)}
                className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-all border ${
                  permissions.has(p)
                    ? "bg-main/15 border-main/30 text-main"
                    : "bg-ground border-line text-quiet hover:border-edge"
                }`}
              >
                {p}
              </button>
            ))}
          </div>
        </div>

        {/* ── Highest confidentiality level ────────────────────────────────────── */}
        <div className="flex flex-col gap-2">
          <label className="text-xs text-quiet font-medium flex items-center gap-1.5">
            <ShieldCheck className="w-3.5 h-3.5" />
            Highest confidentiality level
          </label>

          {/* Segmented selector — 5 buttons, one per level */}
          <div
            role="radiogroup"
            aria-label="Highest confidentiality level"
            className="grid grid-cols-5 gap-1.5"
          >
            {CLEARANCE_LEVELS.map((lvl) => {
              const isActive = clearanceLevel === lvl;
              return (
                <button
                  key={lvl}
                  type="button"
                  role="radio"
                  aria-checked={isActive}
                  onClick={() => setClearanceLevel(lvl)}
                  className={`
                    relative flex flex-col items-center justify-center
                    py-2.5 rounded-lg border text-xs font-semibold
                    transition-all duration-150 select-none
                    focus:outline-none focus-visible:ring-2 focus-visible:ring-main/50
                    ${isActive
                      ? LEVEL_ACTIVE[lvl]
                      : "bg-ground border-line text-quiet hover:border-edge hover:text-quiet"
                    }
                  `}
                >
                  <span className="text-sm leading-none">{lvl}</span>
                  {/* Active dot indicator */}
                  {isActive && (
                    <span
                      className={`mt-1 w-1.5 h-1.5 rounded-full ${LEVEL_DOT[lvl]}`}
                    />
                  )}
                </button>
              );
            })}
          </div>

          {/* Inline label strip — shows full name of selected level */}
          <div className="flex items-center gap-2 px-1">
            <span
              className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${LEVEL_DOT[clearanceLevel]}`}
            />
            <span className={`text-xs font-medium ${LEVEL_LABEL_COLOR[clearanceLevel]}`}>
              Level {clearanceLevel} — {CLEARANCE_LABELS[clearanceLevel]}
            </span>
            <span className="ml-auto text-[10px] text-quiet">
              {clearanceLevel <= 2
                ? "Everyday knowledge"
                : clearanceLevel <= 3
                ? "Restricted knowledge, too"
                : clearanceLevel === 4
                ? "Sensitive knowledge, too"
                : "Everything"}
            </span>
          </div>
        </div>

        {/* ── Error ──────────────────────────────────────────────────────── */}
        {error && (
          <div className="text-xs text-no bg-no/10 border border-no/15 rounded-lg px-3 py-2">
            {error}
          </div>
        )}

        {/* ── Actions ────────────────────────────────────────────────────── */}
        <div className="flex items-center gap-3 pt-1">
          <button
            type="submit"
            disabled={creating || !name.trim()}
            className="flex items-center gap-2 px-4 py-2 bg-main hover:bg-main-strong text-on text-sm font-medium rounded-lg transition-colors disabled:opacity-50"
          >
            {creating ? <LoadingSpinner size="sm" /> : <Plus className="w-3.5 h-3.5" />}
            {creating ? "Creating..." : "Create"}
          </button>
          <button
            type="button"
            onClick={onClose}
            className="px-4 py-2 text-sm text-quiet hover:text-ink transition-colors"
          >
            Cancel
          </button>
        </div>
      </form>
    </div>
  );
}
