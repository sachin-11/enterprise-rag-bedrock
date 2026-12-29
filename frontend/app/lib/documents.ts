import { apiFetch } from "./auth";

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
export const UPLOAD_URL = `${API_BASE}/documents/upload`;
export const SYNC_URL = `${API_BASE}/documents/sync-kb`;
export const LIST_URL = `${API_BASE}/documents`;
export const deleteDocumentUrl = (documentId: string) => `${API_BASE}/documents/${documentId}`;

export const ALLOWED_EXTENSIONS = [".pdf", ".docx"];
const MAX_FILE_BYTES = 20 * 1024 * 1024; // the API's limit

export interface UploadResponse {
  document_id: string;
  s3_key: string;
  status: string;
  duplicate: boolean;
}

/** Why the API would refuse this file, or null if it can be uploaded. */
export function fileProblem(file: File): string | null {
  const name = file.name.toLowerCase();
  if (!ALLOWED_EXTENSIONS.some((ext) => name.endsWith(ext))) return "Only PDF and Word (.docx) files are supported.";
  if (file.size > MAX_FILE_BYTES) return "This file is larger than 20 MB.";
  if (file.size === 0) return "This file is empty.";
  return null;
}

/** The same for two files with the same contents. */
export async function fileHash(file: File): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function uploadFile(file: File, onProgress: (percent: number) => void): Promise<UploadResponse> {
  return new Promise((resolve, reject) => {
    const formData = new FormData();
    formData.append("file", file);

    const xhr = new XMLHttpRequest();
    xhr.open("POST", UPLOAD_URL);
    // XHR is used here (not apiFetch) for upload-progress events, so the
    // session cookie is sent via withCredentials rather than fetch's
    // credentials:"include". Unlike apiFetch, this does not retry on a 401
    // from an expired session — an in-progress upload failing that way is
    // rare enough (60-minute token lifetime) that surfacing the error and
    // letting the user retry is an acceptable simplification.
    xhr.withCredentials = true;

    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) {
        onProgress(Math.round((event.loaded / event.total) * 100));
      }
    };

    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(xhr.responseText) as UploadResponse);
        } catch {
          reject(new Error("Received an invalid response from the server."));
        }
      } else {
        let message = `Upload failed (${xhr.status}).`;
        try {
          const body = JSON.parse(xhr.responseText) as { detail?: string };
          if (body?.detail) message = body.detail;
        } catch {
          // fall back to the default message above
        }
        reject(new Error(message));
      }
    };

    xhr.onerror = () => reject(new Error("Can't reach the server. Check your connection and try again."));

    xhr.send(formData);
  });
}

export async function syncKnowledgeBase(): Promise<void> {
  const response = await apiFetch("/documents/sync-kb", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });

  if (!response.ok) {
    let message = `Sync failed (${response.status}).`;
    try {
      const body = await response.json();
      if (body?.detail) message = body.detail;
    } catch {
      // fall back to the default message above
    }
    throw new Error(message);
  }
}

/** "uploaded" means the server doesn't know whether the document can be searched yet. */
export type DocumentStatus = "uploaded" | "processing" | "ready" | "failed";

export interface DocumentSummary {
  document_id: string;
  filename: string;
  upload_timestamp: string;
  status: DocumentStatus;
}

const STATUS_CHECK_MS = 5000;

/**
 * Makes uploaded documents searchable with one indexing job, which can take minutes.
 * Calls onReady for each document as soon as it is searchable, usually well before
 * the job ends. Resolves to what went wrong with the others, by document ID.
 */
export async function indexDocuments(
  documentIds: string[],
  onReady?: (documentId: string) => void,
): Promise<Map<string, string>> {
  const pending = new Set(documentIds);
  const checkStatuses = async () => {
    const documents = await listDocuments().catch(() => []);
    const statuses = new Map(documents.map((document) => [document.document_id, document.status]));
    for (const id of Array.from(pending)) {
      if (statuses.get(id) !== "ready") continue;
      pending.delete(id);
      onReady?.(id);
    }
    return statuses;
  };

  let isJobOver = false;
  let jobProblem: string | null = null;
  const job = syncKnowledgeBase()
    .catch((error: Error) => {
      jobProblem = error.message;
    })
    .finally(() => {
      isJobOver = true;
    });
  while (!isJobOver && pending.size > 0) {
    await Promise.race([job, new Promise((resolve) => setTimeout(resolve, STATUS_CHECK_MS))]);
    // "failed" can still be the result of an earlier job, so only "ready" counts until this one ends.
    if (!isJobOver) await checkStatuses();
  }
  if (pending.size === 0) return new Map();

  // Each file has its own result: the job can finish although one of them failed,
  // and a job that ran out of time can still have finished some.
  const statuses = await checkStatuses();
  const problems = new Map<string, string>();
  pending.forEach((id) => {
    if (jobProblem) problems.set(id, jobProblem);
    else if (statuses.get(id) === "failed") {
      problems.set(id, "This file couldn't be read. It may be damaged, empty or password-protected.");
    } else onReady?.(id); // the job succeeded; only the status couldn't be read
  });
  return problems;
}

/** Makes one uploaded document searchable. Resolves when it is. */
export async function indexDocument(documentId: string): Promise<void> {
  const problem = (await indexDocuments([documentId])).get(documentId);
  if (problem) throw new Error(problem);
}

export async function listDocuments(): Promise<DocumentSummary[]> {
  const response = await apiFetch("/documents");

  if (!response.ok) {
    let message = `Failed to load documents (${response.status}).`;
    try {
      const body = await response.json();
      if (body?.detail) message = body.detail;
    } catch {
      // fall back to the default message above
    }
    throw new Error(message);
  }

  const body = (await response.json()) as { documents: DocumentSummary[] };
  return body.documents;
}

export interface DocumentSharing {
  document_id: string;
  uploaded_by: string;
  shared_with: string[];
}

export async function getDocumentShares(documentId: string): Promise<DocumentSharing> {
  const response = await apiFetch(`/documents/${documentId}/shares`);

  if (!response.ok) {
    let message = `Failed to load document sharing (${response.status}).`;
    try {
      const body = await response.json();
      if (body?.detail) message = body.detail;
    } catch {
      // fall back to the default message above
    }
    throw new Error(message);
  }

  return (await response.json()) as DocumentSharing;
}

export async function updateDocumentShares(documentId: string, userIds: string[]): Promise<DocumentSharing> {
  const response = await apiFetch(`/documents/${documentId}/shares`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_ids: userIds }),
  });

  if (!response.ok) {
    let message = `Failed to update document sharing (${response.status}).`;
    try {
      const body = await response.json();
      if (body?.detail) message = body.detail;
    } catch {
      // fall back to the default message above
    }
    throw new Error(message);
  }

  return (await response.json()) as DocumentSharing;
}

export async function deleteDocument(documentId: string): Promise<void> {
  const response = await apiFetch(`/documents/${documentId}`, { method: "DELETE" });

  // A 404 means the document is already gone (e.g. a duplicate request from
  // a double-click raced an earlier successful delete) — that's the caller's
  // desired end state, not a failure, so treat it the same as success.
  if (response.status === 404) return;

  if (!response.ok) {
    let message = `Failed to delete document (${response.status}).`;
    try {
      const body = await response.json();
      if (body?.detail) message = body.detail;
    } catch {
      // fall back to the default message above
    }
    throw new Error(message);
  }
}

/** Opens the original document in a new tab, at the page that contains `excerpt`. Call it directly from a click. */
export async function openDocument(documentId: string, excerpt: string): Promise<void> {
  // Opened before the request: browsers block a tab opened later than the click.
  const tab = window.open("", "_blank");
  if (tab) tab.opener = null;
  try {
    const response = await apiFetch(`/documents/${encodeURIComponent(documentId)}/link`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ excerpt }),
    });
    if (!response.ok) {
      let message = `The document couldn't be opened (${response.status}).`;
      try {
        const body = await response.json();
        if (typeof body?.detail === "string") message = body.detail;
      } catch {
        // keep the default message
      }
      throw new Error(message);
    }
    const link = (await response.json()) as { url: string; is_download: boolean };
    if (link.is_download) {
      tab?.close();
      window.location.assign(link.url); // a download leaves this page as it is
    } else if (tab) {
      tab.location.replace(link.url);
    } else {
      throw new Error("Your browser blocked the new tab. Allow pop-ups for this site and try again.");
    }
  } catch (error) {
    tab?.close();
    throw error;
  }
}
