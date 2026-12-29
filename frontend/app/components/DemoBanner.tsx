"use client";

import { useState } from "react";
import { logout } from "../lib/auth";

export function DemoBanner() {
  const [isLeaving, setIsLeaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSignUp = async () => {
    setIsLeaving(true);
    setError(null);
    try {
      await logout();
      // A full load, because the protected layout sends logged-out users to /login.
      window.location.assign("/signup");
    } catch (err) {
      setError((err as Error).message);
      setIsLeaving(false);
    }
  };

  return (
    <div className="shrink-0 border-b border-amber-200 bg-amber-50 px-4 py-2 text-center text-xs text-amber-900 sm:text-sm">
      <span className="font-medium">Demo:</span> sample documents from a made-up company. Don&apos;t enter private
      information.{" "}
      <button
        type="button"
        onClick={() => void handleSignUp()}
        disabled={isLeaving}
        className="font-medium underline underline-offset-2 hover:no-underline disabled:opacity-60"
      >
        Sign up to use your own
      </button>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}
