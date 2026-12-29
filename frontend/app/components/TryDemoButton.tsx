"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { useAuth } from "../context/AuthProvider";
import { isDemoEnabled } from "../lib/auth";

/** Signs the visitor in to the public demo. Renders nothing where the demo is off. */
export function TryDemoButton({ className }: { className: string }) {
  const { startDemo } = useAuth();
  const router = useRouter();
  const [isEnabled, setIsEnabled] = useState(false);
  const [isStarting, setIsStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let isCurrent = true;
    void isDemoEnabled().then((enabled) => {
      if (isCurrent) setIsEnabled(enabled);
    });
    return () => {
      isCurrent = false;
    };
  }, []);

  if (!isEnabled) return null;

  const handleClick = async () => {
    setIsStarting(true);
    setError(null);
    try {
      await startDemo();
      router.push("/chat");
    } catch (err) {
      setError((err as Error).message);
      setIsStarting(false);
    }
  };

  return (
    <div className={className}>
      <button
        type="button"
        onClick={() => void handleClick()}
        disabled={isStarting}
        className="w-full rounded-lg bg-slate-900 px-5 py-2.5 text-sm font-medium text-white shadow-sm transition-colors hover:bg-slate-700 disabled:opacity-60"
      >
        {isStarting ? "Starting the demo…" : "Try the demo"}
      </button>
      <p className="mt-1.5 text-center text-xs text-gray-600">Sample documents, no account needed</p>
      {error && (
        <p role="alert" className="mt-2 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
          {error}
        </p>
      )}
    </div>
  );
}
