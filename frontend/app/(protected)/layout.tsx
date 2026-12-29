"use client";

import { useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";
import { DemoBanner } from "../components/DemoBanner";
import { ErrorState } from "../components/ErrorState";
import { useAuth } from "../context/AuthProvider";

export default function ProtectedLayout({ children }: { children: ReactNode }) {
  const { user, loading, error, retry } = useAuth();
  const router = useRouter();

  useEffect(() => {
    if (!loading && !user && !error) {
      router.replace("/login");
    }
  }, [loading, user, error, router]);

  if (loading) {
    return (
      <div role="status" aria-label="Loading" className="flex min-h-0 flex-1 items-center justify-center">
        <div className="h-6 w-6 animate-spin rounded-full border-2 border-gray-300 border-t-gray-600" />
      </div>
    );
  }

  if (error) {
    return (
      <main className="flex min-h-0 flex-1 items-center justify-center px-6">
        <div className="w-full max-w-md">
          <ErrorState title="Couldn't load your account" message={error} onRetry={retry} />
        </div>
      </main>
    );
  }

  if (!user) {
    // Redirect to /login is in flight (see effect above) — render nothing
    // rather than flash protected content before it completes.
    return null;
  }

  return (
    <>
      {user.is_demo && <DemoBanner />}
      {children}
    </>
  );
}
