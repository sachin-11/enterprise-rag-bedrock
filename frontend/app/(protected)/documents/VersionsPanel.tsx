"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ErrorState } from "../../components/ErrorState";
import {
  ALLOWED_EXTENSIONS,
  fileProblem,
  listVersions,
  openVersion,
  restoreVersion,
  uploadFile,
  type DocumentVersions,
  type UploadResponse,
} from "../../lib/documents";
import { formatDate } from "../../lib/format";

const BUTTON =
  "rounded-md border border-gray-300 bg-white px-3 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-50 disabled:opacity-50";

interface VersionsPanelProps {
  documentId: string;
  /** The document has a new newest version. */
  onReplaced: (version: number) => void;
  onClose: () => void;
}

/** Replaces a document's file and shows its earlier versions. Mounted only while it is open. */
export function VersionsPanel({ documentId, onReplaced, onClose }: VersionsPanelProps) {
  const [versions, setVersions] = useState<DocumentVersions | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [message, setMessage] = useState<{ text: string; isError: boolean } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const retry = useCallback(() => setAttempt((n) => n + 1), []);

  useEffect(() => {
    let cancelled = false;
    setLoadError(null);
    listVersions(documentId)
      .then((loaded) => {
        if (!cancelled) setVersions(loaded);
      })
      .catch((error: Error) => {
        if (!cancelled) setLoadError(error.message);
      });
    return () => {
      cancelled = true;
    };
  }, [documentId, attempt]);

  const replace = async (label: string, action: () => Promise<UploadResponse>) => {
    setBusy(label);
    setMessage(null);
    try {
      const result = await action();
      if (result.duplicate) setMessage({ text: "This is the same as the current version, so nothing changed.", isError: false });
      else onReplaced(result.version);
    } catch (error) {
      setMessage({ text: (error as Error).message, isError: true });
    } finally {
      setBusy(null);
    }
  };

  const handleFile = (file: File) => {
    const problem = fileProblem(file);
    if (problem) setMessage({ text: problem, isError: true });
    else
      void replace("Uploading…", () =>
        uploadFile(file, (percent) => setBusy(percent < 100 ? `Uploading… ${percent}%` : "Saving…"), documentId),
      );
  };

  const handleOpen = (version: number) => {
    setMessage(null);
    openVersion(documentId, version).catch((error: Error) => setMessage({ text: error.message, isError: true }));
  };

  if (loadError) {
    return (
      <div className="mt-3">
        <ErrorState title="Couldn't load versions" message={loadError} onRetry={retry} />
      </div>
    );
  }

  return (
    <div className="mt-3 rounded-md border border-gray-200 bg-gray-50 p-3">
      <p className="text-xs text-gray-600">
        A new version keeps the same sharing. Answers stop using the current file at once, and can use the new one when it is
        ready, usually in a few minutes.
      </p>

      {versions === null ? (
        <div role="status" aria-label="Loading versions" className="mt-3 h-12 animate-pulse rounded bg-gray-200/70" />
      ) : (
        <>
          <h3 className="mt-3 text-xs font-medium text-gray-700">Earlier versions</h3>
          {versions.earlier.length === 0 ? (
            <p className="mt-1 text-xs text-gray-600">None. This is the first version.</p>
          ) : (
            <ul className="mt-1 divide-y divide-gray-200">
              {versions.earlier.map(({ version, filename, replaced_at }) => (
                <li key={version} className="flex items-center justify-between gap-3 py-2">
                  <div className="min-w-0">
                    <p title={filename} className="truncate text-sm text-gray-900">
                      Version {version}: {filename}
                    </p>
                    <p className="text-xs text-gray-600">Replaced {formatDate(replaced_at)}</p>
                  </div>
                  <div className="flex shrink-0 gap-2">
                    <button type="button" onClick={() => handleOpen(version)} aria-label={`Open version ${version}`} className={BUTTON}>
                      Open
                    </button>
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => void replace("Restoring…", () => restoreVersion(documentId, version))}
                      aria-label={`Restore version ${version}`}
                      className={BUTTON}
                    >
                      Restore
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </>
      )}

      {message && (
        <p role={message.isError ? "alert" : "status"} className={`mt-2 text-xs ${message.isError ? "text-red-700" : "text-gray-700"}`}>
          {message.text}
        </p>
      )}
      <div className="mt-3 flex items-center gap-2">
        <input
          ref={inputRef}
          type="file"
          accept={ALLOWED_EXTENSIONS.join(",")}
          aria-label="New version"
          className="hidden"
          onChange={(event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (file) handleFile(file);
          }}
        />
        <button
          type="button"
          disabled={busy !== null}
          onClick={() => inputRef.current?.click()}
          className="rounded-md bg-blue-600 px-3 py-1.5 text-xs font-medium text-white shadow-sm hover:bg-blue-700 disabled:opacity-60"
        >
          {busy ?? "Upload new version"}
        </button>
        <button type="button" onClick={onClose} disabled={busy !== null} className={BUTTON}>
          Close
        </button>
      </div>
    </div>
  );
}
