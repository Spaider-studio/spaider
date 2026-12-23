export const ROLES = [
  { id: "reader", label: "Reader", can: "Search and ask questions." },
  { id: "contributor", label: "Contributor", can: "Everything a reader can, plus add new knowledge." },
  { id: "editor", label: "Editor", can: "Everything a contributor can, plus correct or delete knowledge and change settings." },
  { id: "steward", label: "Steward", can: "Full control: members, sharing, training, export and deleting the knowledge base." },
  { id: "auditor", label: "Auditor", can: "Read the audit log only. Cannot see the knowledge itself." },
] as const;

export const CLEARANCE_LEVELS = [
  { level: 1, label: "1 · Public" },
  { level: 2, label: "2 · Internal" },
  { level: 3, label: "3 · Confidential" },
  { level: 4, label: "4 · Secret" },
  { level: 5, label: "5 · Top secret" },
] as const;

export function roleLabel(id: string): string {
  return ROLES.find((role) => role.id === id)?.label ?? id;
}

/** What the API lets someone do: with one knowledge base, or in the whole organization. */
export type KbRight = "kb.read" | "kb.write" | "kb.edit" | "kb.manage" | "kb.audit";
export type OrgRight = "org.create_kb" | "org.manage_principals" | "org.admin" | "org.audit";
export type Right = KbRight | OrgRight;

/** Why a control is off, and who could help. */
export const WHY_NOT: Record<Right, string> = {
  "kb.read": "You may not read this knowledge base. A steward can give you a role.",
  "kb.write": "You can read here, but not add knowledge. A steward can make you a contributor.",
  "kb.edit": "Only editors and stewards of this knowledge base can do this.",
  "kb.manage": "Only stewards of this knowledge base can do this.",
  "kb.audit": "Only stewards and auditors can read the audit log.",
  "org.create_kb": "Your account may not create knowledge bases.",
  "org.manage_principals": "Only administrators of your organization can do this.",
  "org.admin": "Only administrators of your organization can do this.",
  "org.audit": "Only auditors of your organization can do this.",
};
