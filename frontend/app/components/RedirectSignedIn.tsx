"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { useAuth } from "../context/AuthProvider";

/** Sends signed-in visitors to their chat; everyone else stays on the page. */
export function RedirectSignedIn() {
  const { user } = useAuth();
  const router = useRouter();

  useEffect(() => {
    if (user) router.replace("/chat");
  }, [user, router]);

  return null;
}
