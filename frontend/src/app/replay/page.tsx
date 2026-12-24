"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

/** The Replay page became the audit log. Old bookmarks keep working. */
export default function ReplayPage() {
  const router = useRouter();
  useEffect(() => router.replace("/audit"), [router]);
  return null;
}
