"use client";

import { useCallback, useEffect, useState } from "react";
import { ErrorState } from "../../components/ErrorState";
import { getOrgMembers, type OrgMember } from "../../lib/admin";
import { getDocumentShares, updateDocumentShares } from "../../lib/documents";

interface SharePanelProps {
  documentId: string;
  onSaved: () => void;
  onClose: () => void;
}

/** Chooses which members can use a document. Mounted only while it is open, so it always shows current sharing. */
export function SharePanel({ documentId, onSaved, onClose }: SharePanelProps) {
  const [members, setMembers] = useState<OrgMember[]>([]);
  // Null until the current sharing has loaded: saving before that would remove people's access.
  const [selected, setSelected] = useState<string[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const retry = useCallback(() => setAttempt((n) => n + 1), []);

  useEffect(() => {
    let cancelled = false;
    setLoadError(null);
    Promise.all([getOrgMembers(), getDocumentShares(documentId)])
      .then(([orgMembers, sharing]) => {
        if (cancelled) return;
        setMembers(orgMembers.filter((member) => !member.is_self));
        setSelected(sharing.shared_with);
      })
      .catch((error: Error) => {
        if (!cancelled) setLoadError(error.message);
      });
    return () => {
      cancelled = true;
    };
  }, [documentId, attempt]);

  const toggle = (sub: string) =>
    setSelected((prev) => prev && (prev.includes(sub) ? prev.filter((id) => id !== sub) : [...prev, sub]));

  const save = async () => {
    if (!selected) return;
    setIsSaving(true);
    setSaveError(null);
    try {
      await updateDocumentShares(documentId, selected);
      onSaved();
    } catch (error) {
      setSaveError(error instanceof Error ? error.message : "Sharing couldn't be saved. Please try again.");
      setIsSaving(false);
    }
  };

  if (loadError) {
    return (
      <div className="mt-3">
        <ErrorState title="Couldn't load sharing" message={loadError} onRetry={retry} />
      </div>
    );
  }

  return (
    <div className="mt-3 rounded-md border border-gray-200 bg-gray-50 p-3">
      {selected === null ? (
        <div role="status" aria-label="Loading members" className="h-16 animate-pulse rounded bg-gray-200/70" />
      ) : (
        <>
          <fieldset disabled={isSaving}>
            <legend className="mb-2 text-xs font-medium text-gray-700">Share with</legend>
            {members.length === 0 ? (
              <p className="text-xs text-gray-600">There are no other members in your workspace yet.</p>
            ) : (
              <div className="space-y-1.5">
                {members.map((member) => (
                  <label key={member.sub} className="flex items-center gap-2 text-sm text-gray-700">
                    <input
                      type="checkbox"
                      checked={selected.includes(member.sub)}
                      onChange={() => toggle(member.sub)}
                      className="h-4 w-4 rounded border-gray-300"
                    />
                    <span className="min-w-0 truncate">{member.email}</span>
                  </label>
                ))}
              </div>
            )}
          </fieldset>
          {saveError && (
            <p role="alert" className="mt-2 text-xs text-red-700">
              {saveError}
            </p>
          )}
          <div className="mt-3 flex items-center gap-2">
            {members.length > 0 && (
              <button
                type="button"
                onClick={() => void save()}
                disabled={isSaving}
                className="rounded-md bg-blue-600 px-3 py-1.5 text-xs font-medium text-white shadow-sm hover:bg-blue-700 disabled:opacity-60"
              >
                {isSaving ? "Saving…" : "Save"}
              </button>
            )}
            <button
              type="button"
              onClick={onClose}
              className="rounded-md border border-gray-300 bg-white px-3 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-50"
            >
              {members.length > 0 ? "Cancel" : "Close"}
            </button>
          </div>
        </>
      )}
    </div>
  );
}
