"use client";

import { useState, type FormEvent } from "react";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { useToast } from "../../components/Toasts";
import { formatDate } from "../../lib/format";
import { createToken, deleteToken, listTokens, MCP_URL, type AccessToken, type CreatedToken } from "../../lib/tokens";
import { Empty, INPUT, LIST, Loaded, PRIMARY_BUTTON, Section, SMALL_BUTTON, useResource } from "../admin/ui";

export default function ConnectPage() {
  const resource = useResource(listTokens);
  const showToast = useToast();
  const [created, setCreated] = useState<CreatedToken | null>(null);
  const [deleting, setDeleting] = useState<AccessToken | null>(null);

  const setTokens = (update: (tokens: AccessToken[]) => AccessToken[]) =>
    resource.setData((previous) => ({ ...previous, tokens: update(previous.tokens) }));

  return (
    <main className="flex min-h-0 flex-1 flex-col items-center overflow-y-auto px-4 py-10 sm:px-6">
      <div className="w-full max-w-3xl">
        <h1 className="text-xl font-semibold text-gray-900">Connect AI tools</h1>
        <p className="mb-8 mt-1 text-sm text-gray-600">
          Let an AI tool such as Claude Code search the documents you can read. It can&apos;t change anything, and it
          loses access to a document when you do. The tool&apos;s provider receives the passages it finds.
        </p>

        <Loaded resource={resource}>
          {({ enabled, tokens }) =>
            !enabled ? (
              <Empty>Connecting AI tools isn&apos;t turned on for this app.</Empty>
            ) : (
              <>
                <Section title="New token" description="Use a separate token for each tool. It works for 90 days.">
                  <NewTokenForm
                    onCreated={({ token, ...view }) => {
                      setCreated({ token, ...view });
                      setTokens((previous) => [view, ...previous]);
                    }}
                  />
                  {created && <CreatedTokenBox created={created} onDone={() => setCreated(null)} />}
                </Section>

                <Section title="Your tokens">
                  {tokens.length === 0 ? (
                    <Empty>No tokens yet.</Empty>
                  ) : (
                    <ul className={LIST}>
                      {tokens.map((token) => (
                        <li key={token.token_id} className="flex items-center justify-between gap-4 px-4 py-3">
                          <div className="min-w-0">
                            <p className="truncate text-sm font-medium text-gray-900">{token.name}</p>
                            <p className="mt-0.5 text-xs text-gray-600">
                              {token.last_used_at ? `Last used: ${formatDate(token.last_used_at)}` : "Never used"} ·{" "}
                              {new Date(token.expires_at) > new Date() ? "Expires" : "Expired"}:{" "}
                              {formatDate(token.expires_at)}
                            </p>
                          </div>
                          <button
                            type="button"
                            onClick={() => setDeleting(token)}
                            aria-label={`Delete token “${token.name}”`}
                            className={SMALL_BUTTON}
                          >
                            Delete
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                </Section>
              </>
            )
          }
        </Loaded>
      </div>

      {deleting && (
        <ConfirmDialog
          title="Delete this token?"
          confirmLabel="Delete"
          busyLabel="Deleting…"
          onConfirm={async () => {
            await deleteToken(deleting.token_id);
            setTokens((previous) => previous.filter((token) => token.token_id !== deleting.token_id));
            if (created?.token_id === deleting.token_id) setCreated(null);
            showToast(`“${deleting.name}” was deleted.`);
          }}
          onClose={() => setDeleting(null)}
        >
          The tool that uses “{deleting.name}” loses access to your documents at once.
        </ConfirmDialog>
      )}
    </main>
  );
}

function NewTokenForm({ onCreated }: { onCreated: (created: CreatedToken) => void }) {
  const [name, setName] = useState("");
  const [isBusy, setIsBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setIsBusy(true);
    setError(null);
    try {
      onCreated(await createToken(name.trim()));
      setName("");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setIsBusy(false);
    }
  };

  return (
    <form onSubmit={(event) => void submit(event)}>
      <div className="flex gap-2">
        <input
          value={name}
          onChange={(event) => setName(event.target.value)}
          maxLength={60}
          disabled={isBusy}
          aria-label="Token name"
          placeholder="For example: Claude Code on my laptop"
          className={INPUT}
        />
        <button type="submit" disabled={isBusy || !name.trim()} className={PRIMARY_BUTTON}>
          {isBusy ? "Creating…" : "Create token"}
        </button>
      </div>
      {error && (
        <p role="alert" className="mt-2 text-sm text-red-700">
          {error}
        </p>
      )}
    </form>
  );
}

function CreatedTokenBox({ created, onDone }: { created: CreatedToken; onDone: () => void }) {
  const command = `claude mcp add --transport http company-docs ${MCP_URL} --header "Authorization: Bearer ${created.token}"`;
  return (
    <div role="status" className="mt-4 rounded-lg border border-green-200 bg-green-50 p-4 text-sm text-green-900">
      <p className="font-medium">Copy the token for “{created.name}” now. It won&apos;t be shown again.</p>
      <p className="mt-1">Anyone who has it can search your documents, so keep it like a password.</p>
      <CopyField label="Token" value={created.token} />
      <CopyField label="Command for Claude Code" value={command} />
      <p className="mt-3">
        For another tool, add an HTTP MCP server at <code className="break-all">{MCP_URL}</code> with the header{" "}
        <code>Authorization: Bearer</code> and the token.
      </p>
      <button type="button" onClick={onDone} className={`mt-3 ${SMALL_BUTTON}`}>
        Done
      </button>
    </div>
  );
}

function CopyField({ label, value }: { label: string; value: string }) {
  const showToast = useToast();
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      showToast(`${label} copied.`);
    } catch {
      showToast("Copying isn't allowed here. Select the text and copy it yourself.", "error");
    }
  };
  return (
    <div className="mt-3">
      <p className="text-xs font-medium">{label}</p>
      <div className="mt-1 flex items-start gap-2">
        <code className="min-w-0 flex-1 break-all rounded-md border border-green-200 bg-white px-2 py-1.5 text-xs text-gray-900">
          {value}
        </code>
        <button type="button" onClick={() => void copy()} aria-label={`Copy: ${label}`} className={SMALL_BUTTON}>
          Copy
        </button>
      </div>
    </div>
  );
}
