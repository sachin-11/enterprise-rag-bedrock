import { apiFetch } from "./auth";

export interface DriveFolder {
  folder_id: string;
  name: string;
  is_syncing: boolean;
  last_synced_at: string | null;
  error: string | null;
  document_count: number;
  /** Files that aren't kept as documents. */
  problems: { filename: string; reason: string }[];
}

export interface DriveFolders {
  enabled: boolean;
  account_email: string;
  /** Must be in a folder's description before it can be connected. */
  code: string;
  folders: DriveFolder[];
}

async function check(response: Response, fallback: string): Promise<Response> {
  if (response.ok) return response;
  let message = `${fallback} (${response.status}).`;
  try {
    const body = await response.json();
    if (typeof body?.detail === "string") message = body.detail;
  } catch {
    // keep the fallback message
  }
  throw new Error(message);
}

export async function listDriveFolders(): Promise<DriveFolders> {
  const response = await apiFetch("/admin/drive-folders");
  // A 404 is an API from before Drive folders.
  if (response.status === 404) return { enabled: false, account_email: "", code: "", folders: [] };
  return (await check(response, "Failed to load Google Drive folders")).json();
}

/** Connects a folder and starts its first sync. */
export async function connectDriveFolder(url: string, groupIds: string[]): Promise<void> {
  const response = await apiFetch("/admin/drive-folders", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url, group_ids: groupIds }),
  });
  await check(response, "Failed to connect the folder");
}

export async function syncDriveFolder(folderId: string): Promise<void> {
  const path = `/admin/drive-folders/${encodeURIComponent(folderId)}/sync`;
  await check(await apiFetch(path, { method: "POST" }), "Failed to start the sync");
}

export async function disconnectDriveFolder(folderId: string): Promise<void> {
  const path = `/admin/drive-folders/${encodeURIComponent(folderId)}`;
  await check(await apiFetch(path, { method: "DELETE" }), "Failed to disconnect the folder");
}
