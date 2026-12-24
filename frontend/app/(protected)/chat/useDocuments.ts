import { useCallback, useEffect, useState } from "react";
import { listDocuments, type DocumentSummary } from "../../lib/documents";

export interface DocumentsState {
  data: DocumentSummary[] | null;
  error: string | null;
  retry: () => void;
}

/** The user's documents, loaded once needed and again whenever reloadKey changes. */
export function useDocuments(isNeeded: boolean, reloadKey: string | null): DocumentsState {
  const [data, setData] = useState<DocumentSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const retry = useCallback(() => setAttempt((n) => n + 1), []);

  useEffect(() => {
    if (!isNeeded) return;
    let cancelled = false;
    setError(null);
    setData(null);
    listDocuments()
      .then((documents) => {
        if (!cancelled) setData(documents);
      })
      .catch((err: Error) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
    };
  }, [isNeeded, reloadKey, attempt]);

  return { data, error, retry };
}
