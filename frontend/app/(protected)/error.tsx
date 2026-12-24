"use client";

import { useEffect } from "react";
import { ErrorState } from "../components/ErrorState";

// Catches a render crash on any signed-in page, so it doesn't blank the whole app.
export default function ProtectedError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  useEffect(() => {
    console.error("Page render error:", error);
  }, [error]);

  return (
    <main className="flex min-h-0 flex-1 items-center justify-center px-6">
      <div className="w-full max-w-md">
        <ErrorState title="This page couldn't be shown" message="Something went wrong on our side." onRetry={reset} />
      </div>
    </main>
  );
}
