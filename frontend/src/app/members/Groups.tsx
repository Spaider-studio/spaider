"use client";

import { useCallback, useEffect, useState } from "react";
import ConfirmDialog from "@/components/shared/ConfirmDialog";
import { Button, Empty, ErrorNote, reason } from "@/components/shared/ui";
import {
  addToGroup, createGroup, deleteGroup, listGroups, listPrincipals, removeFromGroup, type Group, type Principal,
} from "@/lib/api";

const FIELD = "rounded border border-white/10 bg-black/30 px-2 py-1 text-sm";

/** Several people who get their role together. A group is added to a knowledge base like a person. */
export default function Groups({ added, onChanged }: { added: number; onChanged: () => void }) {
  const [groups, setGroups] = useState<Group[] | null>(null);
  const [people, setPeople] = useState<Principal[]>([]);
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [deleting, setDeleting] = useState<Group | null>(null);

  const load = useCallback(() => {
    Promise.all([listGroups(), listPrincipals()])
      .then(([foundGroups, everyone]) => {
        setGroups(foundGroups);
        setPeople(everyone.filter((item) => item.kind !== "group" && !item.disabled));
      })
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

  const label = (person: { id: string; name?: string }) => person.name || person.id;
  return (
    <section className="mt-8">
      <h2 className="mb-1 text-sm font-medium">Groups</h2>
      <p className="mb-2 text-xs text-zinc-400">
        A group gets a role on a knowledge base like a person, above under “Someone in your organization”. Everyone in it
        has that role as long as they are in the group.
      </p>
      <ErrorNote message={error} />
      <form
        className="mb-3 flex flex-wrap items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          void act(createGroup(name.trim()));
          setName("");
        }}
      >
        <label className="flex flex-col gap-1 text-xs text-zinc-400">
          New group
          <input value={name} onChange={(event) => setName(event.target.value)} placeholder="Backend team" className={FIELD} />
        </label>
        <Button type="submit" disabled={!name.trim()} className="!py-1.5">
          Create
        </Button>
      </form>
      {groups?.length === 0 && <Empty>No groups yet.</Empty>}
      <ul className="divide-y divide-white/10">
        {groups?.map((group) => {
          const inside = new Set(group.members.map((member) => member.id));
          return (
            <li key={group.id} className="py-2 text-sm">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span>
                  {group.name}{" "}
                  <span className="text-xs text-zinc-400">
                    {group.knowledge_bases === 1 ? "a role on 1 knowledge base" : `roles on ${group.knowledge_bases} knowledge bases`}
                  </span>
                </span>
                <span className="flex items-center gap-2">
                  <select
                    aria-label={`Add someone to ${group.name}`}
                    value=""
                    onChange={(event) => event.target.value && act(addToGroup(group.id, event.target.value))}
                    className={FIELD}
                  >
                    <option value="">Add someone…</option>
                    {people
                      .filter((person) => !inside.has(person.id))
                      .map((person) => (
                        <option key={person.id} value={person.id}>
                          {label(person)}
                        </option>
                      ))}
                  </select>
                  <Button onClick={() => setDeleting(group)}>Delete</Button>
                </span>
              </div>
              <ul className="mt-1 flex flex-wrap gap-1">
                {group.members.map((member) => (
                  <li key={member.id} className="flex items-center gap-1 rounded bg-white/5 px-2 py-0.5 text-xs">
                    {label(member)}
                    <button
                      aria-label={`Remove ${label(member)} from ${group.name}`}
                      onClick={() => act(removeFromGroup(group.id, member.id))}
                      className="text-zinc-400 hover:text-white"
                    >
                      ×
                    </button>
                  </li>
                ))}
              </ul>
            </li>
          );
        })}
      </ul>
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(open) => !open && setDeleting(null)}
        title={`Delete the group ${deleting?.name ?? ""}?`}
        description="Its members stay. What they could open only through this group, they cannot open any more."
        confirmLabel="Delete"
        variant="destructive"
        onConfirm={() => {
          if (deleting) void act(deleteGroup(deleting.id));
          setDeleting(null);
        }}
      />
    </section>
  );
}
