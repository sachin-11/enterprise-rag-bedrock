"use client";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { ErrorState } from "../../components/ErrorState";

export interface Resource<T> {
  data: T | null;
  error: string | null;
  reload: () => void;
  /** Replaces the data after a change the page already knows about. */
  setData: (update: (previous: T) => T) => void;
}

/** Loads one section's data. `load` must keep the same identity between renders. */
export function useResource<T>(load: () => Promise<T>): Resource<T> {
  const [data, setDataState] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const latestRequestId = useRef(0);

  const reload = useCallback(() => {
    const requestId = ++latestRequestId.current;
    setError(null);
    load().then(
      (result) => {
        if (latestRequestId.current === requestId) setDataState(result);
      },
      (err: Error) => {
        if (latestRequestId.current === requestId) setError(err.message);
      },
    );
  }, [load]);

  useEffect(() => {
    reload();
    const requestId = latestRequestId;
    return () => {
      requestId.current++; // ignore an answer that arrives after leaving
    };
  }, [reload]);

  const setData = useCallback(
    (update: (previous: T) => T) => setDataState((previous) => (previous === null ? previous : update(previous))),
    [],
  );

  return { data, error, reload, setData };
}

export function Section({ title, description, children }: { title: string; description?: ReactNode; children: ReactNode }) {
  return (
    <section className="mb-8">
      <h2 className="text-base font-semibold text-gray-900">{title}</h2>
      {description && <p className="mt-0.5 max-w-3xl text-sm text-gray-600">{description}</p>}
      <div className="mt-3">{children}</div>
    </section>
  );
}

/** One section's loading, error and loaded states, independent of every other section. */
export function Loaded<T>({ resource, children }: { resource: Resource<T>; children: (data: T) => ReactNode }) {
  const { data, error, reload } = resource;
  if (error) return <ErrorState title="Couldn't load this section" message={error} onRetry={reload} />;
  if (data === null) {
    return (
      <div role="status" aria-label="Loading" className="space-y-2">
        {[0, 1].map((i) => (
          <div key={i} className="h-16 animate-pulse rounded-lg border border-gray-200 bg-gray-100" />
        ))}
      </div>
    );
  }
  return <>{children(data)}</>;
}

export function Empty({ children }: { children: ReactNode }) {
  return (
    <div className="rounded-lg border border-dashed border-gray-300 p-6 text-center text-sm text-gray-600">{children}</div>
  );
}

export interface Stat {
  label: string;
  value: string;
  isWarning?: boolean;
}

export function StatCards({ stats }: { stats: Stat[] }) {
  return (
    <dl className="grid grid-cols-2 gap-3 md:grid-cols-4">
      {stats.map((stat) => (
        <div key={stat.label} className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
          <dt className="text-xs font-medium text-gray-600">{stat.label}</dt>
          <dd className={`mt-1 text-xl font-semibold ${stat.isWarning ? "text-red-700" : "text-gray-900"}`}>{stat.value}</dd>
        </div>
      ))}
    </dl>
  );
}

export const LIST = "divide-y divide-gray-200 rounded-lg border border-gray-200 bg-white shadow-sm";
export const SMALL_BUTTON =
  "rounded-md border border-gray-300 bg-white px-3 py-1.5 text-xs font-medium text-gray-700 transition-colors hover:bg-gray-50 disabled:opacity-50";
export const PRIMARY_BUTTON =
  "shrink-0 rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white shadow-sm transition-colors hover:bg-blue-700 disabled:opacity-60";
export const INPUT =
  "min-w-0 flex-1 rounded-md border border-gray-300 bg-white px-3 py-2 text-sm text-gray-900 shadow-sm placeholder:text-gray-500 focus:border-blue-500 focus:outline-none focus:ring-1 focus:ring-blue-500 disabled:opacity-60";

// The API and this page deploy separately, so an older API can leave out a
// field. A dash beats a crash.
const isNumber = (value: number | null | undefined): value is number => typeof value === "number" && !Number.isNaN(value);

export const formatCost = (value: number | null | undefined) =>
  isNumber(value) ? `$${value.toFixed(value !== 0 && value < 1 ? 4 : 2)}` : "—";
export const formatSeconds = (value: number | null | undefined) => (isNumber(value) ? `${value.toFixed(1)}s` : "—");
export const formatPercent = (value: number | null | undefined) => (isNumber(value) ? `${Math.round(value * 100)}%` : "—");
export const formatScore = (value: number | null | undefined) => (isNumber(value) ? value.toFixed(2) : "—");
