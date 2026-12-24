"use client";

import { useEffect } from "react";
import { usePathname } from "next/navigation";
import { useMe } from "@/hooks/useAccess";

/** Shows a page once it is known who is signed in. Without a session, the answer leads to the sign-in page. */
export default function AuthGate({ children }: { children: React.ReactNode }) {
  const signingIn = usePathname().startsWith("/login");
  const { me, failed, load } = useMe();

  useEffect(() => {
    if (!signingIn) void load();
  }, [signingIn, load]);

  // If the question itself failed, the page is shown and says what does not work.
  return signingIn || me || failed ? <>{children}</> : null;
}
