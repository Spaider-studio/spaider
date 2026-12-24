"use client";

import { useEffect, useState } from "react";
import ConfirmDialog from "@/components/shared/ConfirmDialog";
import SecretOnce from "@/components/shared/SecretOnce";
import { Button, ErrorNote, reason } from "@/components/shared/ui";
import { rotateOwnKey } from "@/lib/api";
import { signIn, stayOnPage } from "@/lib/auth";

/** Replace one's own key. That ends every session, so this browser signs in again with the new one. */
export default function OwnKey() {
  const [asking, setAsking] = useState(false);
  const [secret, setSecret] = useState("");
  const [error, setError] = useState("");

  useEffect(() => () => stayOnPage(false), []);

  async function replace() {
    setAsking(false);
    setError("");
    try {
      // The old session ends with the old key, before this browser is signed in with the new one.
      stayOnPage(true);
      const { api_key } = await rotateOwnKey().catch((e) => {
        stayOnPage(false);
        throw e;
      });
      // Shown before anything else can go wrong: the old one is gone.
      setSecret(api_key);
      await signIn({ api_key });
    } catch (e) {
      setError(reason(e));
    }
  }

  function close() {
    setSecret("");
    stayOnPage(false);
  }

  return (
    <div className="text-sm">
      {secret && <SecretOnce title="Your new key" value={secret} onClose={close} />}
      <ErrorNote message={error} />
      <p className="mb-3 text-xs leading-relaxed text-zinc-400">
        Replace it if someone else may have seen it. The old key stops working at once, in the terminal as well: store the
        new one there with <code>spaider login</code>. Keys of your editors are separate and keep working.
      </p>
      <Button onClick={() => setAsking(true)}>Replace my key</Button>
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title="Replace your key?"
        description="The old key and all your other sessions end at once. The new key is shown once, here."
        confirmLabel="Replace"
        variant="warning"
        onConfirm={() => void replace()}
      />
    </div>
  );
}
