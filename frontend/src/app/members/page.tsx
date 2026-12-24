"use client";

import { useCallback, useEffect, useState } from "react";
import ConfirmDialog from "@/components/shared/ConfirmDialog";
import KbPage from "@/components/shared/KbPage";
import SecretOnce from "@/components/shared/SecretOnce";
import { Button, Empty, ErrorNote, reason } from "@/components/shared/ui";
import {
  createServiceAccount,
  createUser,
  disablePrincipal,
  enablePrincipal,
  listMembers,
  listPrincipals,
  removeMember,
  setClearance,
  setMemberRole,
  type Member,
  type Principal,
} from "@/lib/api";
import { CLEARANCE_LEVELS, ROLES, roleLabel } from "@/lib/access";
import { useKbMay, useMe, useOrgMay } from "@/hooks/useAccess";
import Groups from "./Groups";

const FIELD = "rounded border border-white/10 bg-black/30 px-2 py-1 text-sm";

function RoleGuide() {
  return (
    <details className="mb-4 rounded border border-white/10 p-3 text-sm" open>
      <summary className="cursor-pointer font-medium">What each role can do</summary>
      <dl className="mt-2 grid gap-1 sm:grid-cols-[7rem_1fr]">
        {ROLES.map((role) => (
          <div key={role.id} className="contents">
            <dt className="text-zinc-200">{role.label}</dt>
            <dd className="text-zinc-400">{role.can}</dd>
          </div>
        ))}
      </dl>
      <p className="mt-2 text-xs text-zinc-400">
        Roles apply to this knowledge base only. Clearance is separate: it caps how sensitive a piece of knowledge
        someone can see, in every knowledge base.
      </p>
    </details>
  );
}

function AddMember({
  agentId,
  memberIds,
  onAdded,
}: {
  agentId: string;
  memberIds: Set<string>;
  onAdded: () => void;
}) {
  const [chosenMode, setMode] = useState<"person" | "new" | "app">("person");
  const mayListPeople = useOrgMay("org.manage_principals");
  const mode = mayListPeople ? chosenMode : "app";
  const [people, setPeople] = useState<Principal[] | null>(null);
  const [personId, setPersonId] = useState("");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("reader");
  const [clearance, setClearance] = useState(1);
  const [error, setError] = useState("");
  const [secret, setSecret] = useState<{ title: string; value: string } | null>(null);

  useEffect(() => {
    // Only organization admins may list everyone; others can still create app keys.
    if (!mayListPeople) return;
    listPrincipals()
      .then(setPeople)
      .catch(() => {
        setPeople(null);
        setMode("app");
      });
  }, [mayListPeople]);

  const candidates = (people ?? []).filter(
    (person) => person.kind !== "service_account" && !person.disabled && !memberIds.has(person.id)
  );

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError("");
    try {
      if (mode === "person") {
        await setMemberRole(agentId, personId, role);
        setPersonId("");
      } else if (mode === "new") {
        const created = await createUser({ name, email: email || undefined, clearance_level: clearance });
        await setMemberRole(agentId, created.id, role);
        setSecret({ title: `Sign-in key for ${name}. Send it to them privately.`, value: created.api_key });
        setPeople(await listPrincipals());
      } else {
        const created = await createServiceAccount(agentId, { name, role, clearance_level: clearance });
        setSecret({ title: `API key for ${name}`, value: created.api_key });
      }
      setName("");
      setEmail("");
      onAdded();
    } catch (e) {
      setError(reason(e));
    }
  }

  const ready = mode === "person" ? Boolean(personId) : Boolean(name.trim());

  return (
    <section className="mb-6 rounded border border-white/10 p-3">
      <h2 className="mb-2 text-sm font-medium">Add to this knowledge base</h2>
      {secret && <SecretOnce title={secret.title} value={secret.value} onClose={() => setSecret(null)} />}
      <ErrorNote message={error} />
      <div role="radiogroup" aria-label="Who to add" className="mb-3 flex flex-wrap gap-3 text-sm">
        {people !== null && (
          <>
            <label className="flex items-center gap-1">
              <input type="radio" checked={mode === "person"} onChange={() => setMode("person")} /> Someone in your
              organization
            </label>
            <label className="flex items-center gap-1">
              <input type="radio" checked={mode === "new"} onChange={() => setMode("new")} /> A new person
            </label>
          </>
        )}
        <label className="flex items-center gap-1">
          <input type="radio" checked={mode === "app"} onChange={() => setMode("app")} /> An app or agent (API key)
        </label>
      </div>
      <form onSubmit={submit} className="flex flex-wrap items-end gap-2">
        {mode === "person" && (
          <label className="flex flex-col gap-1 text-xs text-zinc-400">
            Person
            <select value={personId} onChange={(e) => setPersonId(e.target.value)} className={FIELD}>
              <option value="">{candidates.length ? "Choose…" : "Everyone is already a member"}</option>
              {candidates.map((person) => (
                <option key={person.id} value={person.id}>
                  {person.name || person.email || person.id}
                  {person.kind === "group" && " (group)"}
                </option>
              ))}
            </select>
          </label>
        )}
        {mode !== "person" && (
          <label className="flex flex-col gap-1 text-xs text-zinc-400">
            {mode === "new" ? "Name" : "What will use this key?"}
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={mode === "new" ? "Ada Lovelace" : "Claude Desktop"}
              className={FIELD}
            />
          </label>
        )}
        {mode === "new" && (
          <label className="flex flex-col gap-1 text-xs text-zinc-400">
            Email (optional)
            <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} className={FIELD} />
          </label>
        )}
        <label className="flex flex-col gap-1 text-xs text-zinc-400">
          Role
          <select value={role} onChange={(e) => setRole(e.target.value)} className={FIELD}>
            {ROLES.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
        {mode !== "person" && (
          <label className="flex flex-col gap-1 text-xs text-zinc-400">
            Clearance
            <select value={clearance} onChange={(e) => setClearance(Number(e.target.value))} className={FIELD}>
              {CLEARANCE_LEVELS.map((item) => (
                <option key={item.level} value={item.level}>
                  {item.label}
                </option>
              ))}
            </select>
          </label>
        )}
        <Button type="submit" disabled={!ready} className="!py-1.5">
          Add
        </Button>
      </form>
    </section>
  );
}

const KINDS: Record<string, string> = { service_account: "app or agent key", group: "group", user: "person" };
const clearanceLabel = (level: number) => CLEARANCE_LEVELS.find((item) => item.level === level)?.label ?? `Level ${level}`;

/** Everyone in the organization. Clearance and access to SpAIder itself do not depend on a knowledge base. */
function Accounts({ added, onChanged }: { added: number; onChanged: () => void }) {
  const me = useMe((state) => state.me);
  const [people, setPeople] = useState<Principal[] | null>(null);
  const [error, setError] = useState("");
  const [disabling, setDisabling] = useState<Principal | null>(null);
  const [secret, setSecret] = useState<{ title: string; value: string } | null>(null);

  const load = useCallback(() => {
    listPrincipals()
      .then((all) => setPeople(all.filter((item) => item.kind !== "group")))
      .catch((e) => setError(reason(e)));
  }, []);
  useEffect(load, [load, added]);

  async function act(action: Promise<unknown>) {
    setError("");
    try {
      await action;
      load();
      onChanged();
    } catch (e) {
      setError(reason(e));
    }
  }

  const label = (person: Principal) => person.name || person.email || person.id;
  return (
    <section className="mt-8">
      <h2 className="mb-1 text-sm font-medium">Accounts in your organization</h2>
      <p className="mb-2 text-xs text-zinc-400">
        Clearance caps how sensitive a piece of knowledge someone can see, in every knowledge base. Disabling an account
        ends its keys and its sessions at once, and keeps its roles.
      </p>
      {secret && <SecretOnce title={secret.title} value={secret.value} onClose={() => setSecret(null)} />}
      <ErrorNote message={error} />
      <ul aria-label="Accounts" className="divide-y divide-white/10">
        {people?.map((person) => {
          const own = person.id === me?.id;
          const why = own ? "Someone else has to change your own account." : undefined;
          return (
            <li key={person.id} className="flex flex-wrap items-center justify-between gap-3 py-2 text-sm">
              <span className="min-w-0 truncate">
                {label(person)}{" "}
                <span className="text-xs text-zinc-400">
                  {KINDS[person.kind] ?? person.kind}
                  {own && ", you"}
                </span>
                {person.disabled && <span className="ml-2 rounded bg-amber-500/15 px-1.5 text-xs text-amber-300">disabled</span>}
              </span>
              <span className="flex shrink-0 items-center gap-2">
                <select
                  aria-label={`Clearance for ${label(person)}`}
                  value={person.clearance_level}
                  disabled={own}
                  title={why}
                  onChange={(event) => act(setClearance(person.id, Number(event.target.value)))}
                  className={FIELD}
                >
                  {CLEARANCE_LEVELS.map((item) => (
                    <option key={item.level} value={item.level}>
                      {item.label}
                    </option>
                  ))}
                </select>
                {person.disabled ? (
                  <Button
                    onClick={() =>
                      act(
                        enablePrincipal(person.id).then((created) =>
                          setSecret({ title: `New key for ${label(person)}. The old one stays invalid.`, value: created.api_key })
                        )
                      )
                    }
                  >
                    Enable
                  </Button>
                ) : (
                  <Button onClick={() => setDisabling(person)} disabled={own} title={why}>
                    Disable
                  </Button>
                )}
              </span>
            </li>
          );
        })}
      </ul>
      <ConfirmDialog
        open={disabling !== null}
        onOpenChange={(open) => !open && setDisabling(null)}
        title={`Disable ${disabling ? label(disabling) : "this account"}?`}
        description="Every key and session of this account ends at once, in all knowledge bases. You can enable it again here, with a new key."
        confirmLabel="Disable"
        variant="destructive"
        onConfirm={() => {
          if (disabling) void act(disablePrincipal(disabling.id));
          setDisabling(null);
        }}
      />
    </section>
  );
}

function Members({ agentId }: { agentId: string }) {
  const maySee = useKbMay("kb.manage", agentId);
  const mayManagePeople = useOrgMay("org.manage_principals");
  const [removing, setRemoving] = useState<Member | null>(null);
  // null until the list is there: "nobody" would be wrong while it loads or is refused.
  const [members, setMembers] = useState<Member[] | null>(null);
  const [added, setAdded] = useState(0);
  const [error, setError] = useState("");

  const load = useCallback(() => {
    if (!maySee) return;
    listMembers(agentId)
      .then(setMembers)
      .catch((e) => setError(reason(e)));
  }, [agentId, maySee]);

  useEffect(load, [load]);

  async function act(action: Promise<unknown>) {
    setError("");
    try {
      await action;
      load();
    } catch (e) {
      setError(reason(e));
    }
  }

  // Only a steward gets the list, so nobody else is shown a form that will be refused.
  if (maySee === false) {
    return (
      <>
        <RoleGuide />
        <p role="note" className="text-sm text-zinc-400">
          Only stewards of this knowledge base can see and change who has access.
        </p>
      </>
    );
  }

  return (
    <>
      <RoleGuide />
      <AddMember agentId={agentId} memberIds={new Set((members ?? []).map((member) => member.id))} onAdded={() => { load(); setAdded((n) => n + 1); }} />
      <h2 className="mb-1 text-sm font-medium">Who has access</h2>
      <ErrorNote message={error} />
      {members?.length === 0 && <Empty>Nobody has a role on this knowledge base yet.</Empty>}
      <ul aria-label="Who has access" className="divide-y divide-white/10">
        {members?.map((member) => (
          <li key={member.id} className="flex items-center justify-between gap-3 py-2 text-sm">
            <span className="min-w-0 truncate">
              {member.name || member.id}{" "}
              <span className="text-xs text-zinc-400">
                {KINDS[member.kind ?? "user"] ?? "person"}
                {member.clearance_level ? `, sees up to ${clearanceLabel(member.clearance_level)}` : ""}
                {member.disabled ? ", disabled" : ""}
              </span>
            </span>
            <span className="flex shrink-0 items-center gap-2">
              <select
                aria-label={`Role for ${member.name || member.id}`}
                title={ROLES.find((role) => role.id === member.role)?.can}
                value={member.role}
                onChange={(event) => act(setMemberRole(agentId, member.id, event.target.value))}
                className={FIELD}
              >
                {ROLES.map((role) => (
                  <option key={role.id} value={role.id}>
                    {roleLabel(role.id)}
                  </option>
                ))}
              </select>
              <Button onClick={() => setRemoving(member)}>Remove</Button>
            </span>
          </li>
        ))}
      </ul>
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(open) => !open && setRemoving(null)}
        title={`Remove ${removing?.name || "this member"}?`}
        description={
          removing?.kind === "service_account"
            ? "Its key stops working for this knowledge base at once. What it wrote stays."
            : "They can no longer open this knowledge base. What they wrote stays, and you can add them again."
        }
        confirmLabel="Remove"
        variant="destructive"
        onConfirm={() => {
          if (removing) void act(removeMember(agentId, removing.id));
          setRemoving(null);
        }}
      />
      {mayManagePeople && <Groups added={added} onChanged={load} />}
      {mayManagePeople && <Accounts added={added} onChanged={load} />}
    </>
  );
}

export default function MembersPage() {
  return <KbPage title="Members">{(agentId) => <Members key={agentId} agentId={agentId} />}</KbPage>;
}
