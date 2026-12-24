"use client";

import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";

type ToastKind = "success" | "error";

interface Toast {
  id: number;
  kind: ToastKind;
  message: string;
}

type ShowToast = (message: string, kind?: ToastKind) => void;

const DURATION_MS: Record<ToastKind, number> = { success: 5000, error: 10_000 };
const MAX_TOASTS = 3;

const ToastContext = createContext<ShowToast | null>(null);

/** Short messages about something that just finished. Errors the user must act on belong next to the action instead. */
export function useToast(): ShowToast {
  const showToast = useContext(ToastContext);
  if (!showToast) throw new Error("useToast must be used within a ToastProvider");
  return showToast;
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const nextId = useRef(0);

  const showToast = useCallback<ShowToast>((message, kind = "success") => {
    const id = nextId.current++;
    setToasts((prev) => [...prev, { id, kind, message }].slice(-MAX_TOASTS));
  }, []);
  const dismiss = useCallback((id: number) => setToasts((prev) => prev.filter((toast) => toast.id !== id)), []);

  return (
    <ToastContext.Provider value={showToast}>
      {children}
      {/* Always in the page: screen readers only announce changes to a region that already exists.
          Below the header, so a toast never covers the open account menu. */}
      <div
        role="status"
        aria-label="Notifications"
        className="pointer-events-none fixed inset-x-4 top-20 z-30 flex flex-col items-end gap-2"
      >
        {toasts.map((toast) => (
          <ToastItem key={toast.id} toast={toast} onDismiss={dismiss} />
        ))}
      </div>
    </ToastContext.Provider>
  );
}

function ToastItem({ toast, onDismiss }: { toast: Toast; onDismiss: (id: number) => void }) {
  const { id, kind, message } = toast;
  const [isPaused, setIsPaused] = useState(false);

  useEffect(() => {
    if (isPaused) return;
    const timer = setTimeout(() => onDismiss(id), DURATION_MS[kind]);
    return () => clearTimeout(timer);
  }, [id, kind, isPaused, onDismiss]);

  return (
    <div
      onMouseEnter={() => setIsPaused(true)}
      onMouseLeave={() => setIsPaused(false)}
      onFocus={() => setIsPaused(true)}
      onBlur={() => setIsPaused(false)}
      className={`pointer-events-auto flex w-full max-w-sm items-start gap-3 rounded-lg border border-l-4 border-gray-200 bg-white py-3 pl-4 pr-2 text-sm text-gray-900 shadow-lg ${
        kind === "error" ? "border-l-red-600" : "border-l-green-600"
      }`}
    >
      <p className="min-w-0 flex-1 py-0.5 [overflow-wrap:anywhere]">{message}</p>
      <button
        type="button"
        onClick={() => onDismiss(id)}
        aria-label="Dismiss"
        className="shrink-0 rounded p-1 text-gray-600 hover:bg-gray-100 hover:text-gray-900"
      >
        <svg aria-hidden="true" fill="none" viewBox="0 0 24 24" strokeWidth={2} stroke="currentColor" className="h-4 w-4">
          <path strokeLinecap="round" d="M6 18 18 6M6 6l12 12" />
        </svg>
      </button>
    </div>
  );
}
