"use client";

import { useEffect, useState, type FormEvent } from "react";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { ErrorState } from "../../components/ErrorState";
import { useToast } from "../../components/Toasts";
import {
  connectDriveFolder,
  disconnectDriveFolder,
  listDriveFolders,
  syncDriveFolder,
  type DriveFolder,
} from "../../lib/drive";
import { formatDate } from "../../lib/format";
import { listGroups } from "../../lib/groups";
import { INPUT, PRIMARY_BUTTON, SMALL_BUTTON, useResource } from "../admin/ui";

const POLL_MS = 4000;

/** Google Drive folders whose files are kept as documents. Hidden when Drive is turned off. */
export function DriveFolders() {
  const { data, error, reload } = useResource(listDriveFolders);
  const [isConnecting, setIsConnecting] = useState(false);
  const [disconnecting, setDisconnecting] = useState<DriveFolder | null>(null);
  const showToast = useToast();

  // `data` is new after every load, so this repeats until no folder is syncing.
  useEffect(() => {
    if (!data?.folders.some((folder) => folder.is_syncing)) return;
    const timer = setTimeout(reload, POLL_MS);
    return () => clearTimeout(timer);
  }, [data, reload]);

  if (!data && !error) return null;
  if (data && !data.enabled) return null;

  return (
    <section className="mt-6 w-full max-w-2xl rounded-xl border border-gray-200 bg-white p-6 shadow-sm sm:p-8">
      <h2 className="mb-1 text-base font-semibold text-gray-900">Google Drive folders</h2>
      <p className="mb-4 text-sm text-gray-600">
        PDF, Word and Google Docs files in a connected folder become documents. Changes in the folder appear here on
        their own, and removing a file from it deletes the document.
      </p>

      {!data ? (
        <ErrorState title="Couldn't load Google Drive folders" message={error!} onRetry={reload} />
      ) : (
        <>
          {data.folders.length > 0 && (
            <ul className="mb-4 divide-y divide-gray-200 rounded-lg border border-gray-200">
              {data.folders.map((folder) => (
                <FolderRow
                  key={folder.folder_id}
                  folder={folder}
                  onChanged={reload}
                  onDisconnect={() => setDisconnecting(folder)}
                />
              ))}
            </ul>
          )}
          {isConnecting ? (
            <ConnectForm
              accountEmail={data.account_email}
              code={data.code}
              onClose={() => setIsConnecting(false)}
              onConnected={() => {
                setIsConnecting(false);
                showToast("The folder is connected. Its files are being copied.");
                reload();
              }}
            />
          ) : (
            <button type="button" onClick={() => setIsConnecting(true)} className={SMALL_BUTTON}>
              Connect a folder
            </button>
          )}
        </>
      )}

      {disconnecting && (
        <ConfirmDialog
          title="Disconnect this folder?"
          confirmLabel="Disconnect"
          busyLabel="Disconnecting…"
          isDestructive
          onConfirm={async () => {
            await disconnectDriveFolder(disconnecting.folder_id);
            showToast(`${disconnecting.name} is disconnected.`);
            reload();
          }}
          onClose={() => setDisconnecting(null)}
        >
          {`Documents from ${disconnecting.name} stay here, but no longer change with the folder.`}
        </ConfirmDialog>
      )}
    </section>
  );
}

interface FolderRowProps {
  folder: DriveFolder;
  onChanged: () => void;
  onDisconnect: () => void;
}

function FolderRow({ folder, onChanged, onDisconnect }: FolderRowProps) {
  const [isStarting, setIsStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const sync = async () => {
    setIsStarting(true);
    setError(null);
    try {
      await syncDriveFolder(folder.folder_id);
      onChanged();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setIsStarting(false);
    }
  };

  const count = folder.document_count === 1 ? "1 document" : `${folder.document_count} documents`;
  const status = folder.is_syncing
    ? "Copying files…"
    : folder.last_synced_at
      ? `Last checked ${formatDate(folder.last_synced_at)}`
      : "Not checked yet";
  const message = error ?? folder.error;

  return (
    <li className="px-4 py-3 text-sm">
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0">
          <p title={folder.name} className="truncate font-medium text-gray-900">
            {folder.name}
          </p>
          <p role="status" className="mt-0.5 text-xs text-gray-600">
            {count} · {status}
          </p>
        </div>
        <div className="flex shrink-0 gap-2">
          <button
            type="button"
            onClick={() => void sync()}
            disabled={isStarting || folder.is_syncing}
            aria-label={`Check ${folder.name} now`}
            className={SMALL_BUTTON}
          >
            Check now
          </button>
          <button type="button" onClick={onDisconnect} aria-label={`Disconnect ${folder.name}`} className={SMALL_BUTTON}>
            Disconnect
          </button>
        </div>
      </div>
      {message && (
        <p role="alert" className="mt-2 text-red-700">
          {message}
        </p>
      )}
      {folder.problems.length > 0 && (
        <details className="mt-2 text-xs text-gray-700">
          <summary className="cursor-pointer font-medium">
            {folder.problems.length === 1 ? "1 file needs attention" : `${folder.problems.length} files need attention`}
          </summary>
          <ul className="mt-1 space-y-1">
            {folder.problems.map(({ filename, reason }, index) => (
              <li key={index} className="[overflow-wrap:anywhere]">
                <span className="font-medium">{filename}</span>: {reason}
              </li>
            ))}
          </ul>
        </details>
      )}
    </li>
  );
}

interface ConnectFormProps {
  accountEmail: string;
  code: string;
  onConnected: () => void;
  onClose: () => void;
}

function ConnectForm({ accountEmail, code, onConnected, onClose }: ConnectFormProps) {
  const groups = useResource(listGroups);
  const [url, setUrl] = useState("");
  const [groupIds, setGroupIds] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [isSaving, setIsSaving] = useState(false);

  const toggle = (id: string) =>
    setGroupIds((previous) => (previous.includes(id) ? previous.filter((other) => other !== id) : [...previous, id]));

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setIsSaving(true);
    setError(null);
    try {
      await connectDriveFolder(url.trim(), groupIds);
      onConnected();
    } catch (err) {
      setError((err as Error).message);
      setIsSaving(false);
    }
  };

  return (
    <form onSubmit={(event) => void handleSubmit(event)} className="rounded-lg border border-gray-200 bg-gray-50 p-4 text-sm">
      <ol className="list-decimal space-y-2 pl-5 text-gray-700">
        <li>
          In Google Drive, share the folder with this address as a viewer:
          <code className="mt-1 block select-all text-xs text-gray-900 [overflow-wrap:anywhere]">{accountEmail}</code>
        </li>
        <li>
          Add this code to the folder&apos;s description, and leave it there. It shows that the folder is yours:
          <code className="mt-1 block select-all text-xs text-gray-900">{code}</code>
        </li>
        <li>Paste the folder&apos;s link. Files in its subfolders aren&apos;t included.</li>
      </ol>
      <fieldset disabled={isSaving} className="mt-3">
        <div className="flex">
          <input
            required
            aria-label="Folder link"
            placeholder="https://drive.google.com/drive/folders/…"
            maxLength={500}
            value={url}
            onChange={(event) => setUrl(event.target.value)}
            className={INPUT}
          />
        </div>
        {groups.error && <p className="mt-3 text-red-700">Groups couldn&apos;t be loaded. You can still connect the folder.</p>}
        {groups.data && groups.data.groups.length > 0 && (
          <div className="mt-3 space-y-1.5">
            <p className="text-xs font-medium text-gray-700">Share its documents with</p>
            {groups.data.groups.map((group) => (
              <label key={group.group_id} className="flex items-center gap-2 text-gray-700">
                <input
                  type="checkbox"
                  checked={groupIds.includes(group.group_id)}
                  onChange={() => toggle(group.group_id)}
                  className="h-4 w-4 rounded border-gray-300"
                />
                <span className="min-w-0 truncate">{group.name}</span>
              </label>
            ))}
          </div>
        )}
      </fieldset>
      {error && (
        <p role="alert" className="mt-3 text-red-700 [overflow-wrap:anywhere]">
          {error}
        </p>
      )}
      <div className="mt-3 flex items-center gap-2">
        <button type="submit" disabled={isSaving || !url.trim()} className={PRIMARY_BUTTON}>
          {isSaving ? "Connecting…" : "Connect"}
        </button>
        <button type="button" onClick={onClose} disabled={isSaving} className={SMALL_BUTTON}>
          Cancel
        </button>
      </div>
    </form>
  );
}
