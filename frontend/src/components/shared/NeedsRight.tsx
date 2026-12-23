"use client";

import { WHY_NOT, type KbRight, type OrgRight, type Right } from "@/lib/access";
import { useKbMay, useOrgMay } from "@/hooks/useAccess";

/** Switches off the controls inside, and says why, unless the person may use them. */
export function Controls({ allowed, right, note, children }: {
  /** Undefined while it is not known yet: off, but without a reason. */
  allowed: boolean | undefined;
  right: Right;
  /** Replaces the usual reason. Empty: the reason is already on the page. */
  note?: string;
  children: React.ReactNode;
}) {
  const why = note ?? WHY_NOT[right];
  return (
    <>
      {allowed === false && why && (
        <p role="note" className="mb-2 text-xs text-zinc-400">
          {why}
        </p>
      )}
      {/* A disabled fieldset disables every control in it. "contents" keeps it out of the layout. */}
      <fieldset disabled={!allowed} className="contents">
        {children}
      </fieldset>
    </>
  );
}

export function NeedsKbRight(props: { right: KbRight; agentId: string | null; note?: string; children: React.ReactNode }) {
  return <Controls {...props} allowed={useKbMay(props.right, props.agentId)} />;
}

export function NeedsOrgRight(props: { right: OrgRight; note?: string; children: React.ReactNode }) {
  return <Controls {...props} allowed={useOrgMay(props.right)} />;
}
