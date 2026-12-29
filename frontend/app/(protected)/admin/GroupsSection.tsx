"use client";

import { useState, type FormEvent } from "react";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { useToast } from "../../components/Toasts";
import type { OrgMember } from "../../lib/admin";
import { deleteGroup, listGroups, saveGroup, type Group } from "../../lib/groups";
import { Empty, INPUT, LIST, Loaded, PRIMARY_BUTTON, Section, SMALL_BUTTON, useResource } from "./ui";

interface GroupsSectionProps {
  /** Null until they have loaded. */
  members: OrgMember[] | null;
  onChanged: () => void;
}

/** Groups of members to share documents with. Hidden when groups are turned off. */
export function GroupsSection({ members, onChanged }: GroupsSectionProps) {
  const resource = useResource(listGroups);
  const [editing, setEditing] = useState<string | null>(null); // a group's ID, or "new"
  const [deleting, setDeleting] = useState<Group | null>(null);
  const showToast = useToast();

  if (!resource.error && !resource.data?.enabled) return null;

  const handleSaved = (saved: Group) => {
    resource.setData((previous) => ({
      ...previous,
      groups: [...previous.groups.filter((group) => group.group_id !== saved.group_id), saved].sort((a, b) =>
        a.name.localeCompare(b.name),
      ),
    }));
    setEditing(null);
    showToast(`${saved.name} was saved.`);
    onChanged();
  };

  const describe = (group: Group) => {
    if (group.member_ids.length === 0) return "No members yet";
    const emails = (members ?? []).filter((m) => group.member_ids.includes(m.sub)).map((m) => m.email);
    return emails.length > 0 ? emails.join(", ") : `${group.member_ids.length} in this group`;
  };

  return (
    <Section
      title="Groups"
      description="Share a document with a group, and everyone in it can use the document. Adding or removing someone takes effect right away."
    >
      <Loaded resource={resource}>
        {({ groups }) => (
          <>
            {groups.length === 0 ? (
              <Empty>No groups yet.</Empty>
            ) : (
              <ul className={LIST}>
                {groups.map((group) => (
                  <li key={group.group_id} className="px-4 py-3">
                    {editing === group.group_id && members ? (
                      <GroupForm group={group} members={members} onSaved={handleSaved} onClose={() => setEditing(null)} />
                    ) : (
                      <div className="flex items-center justify-between gap-3">
                        <div className="min-w-0">
                          <p className="truncate text-sm font-medium text-gray-900">{group.name}</p>
                          <p className="mt-0.5 text-xs text-gray-600 [overflow-wrap:anywhere]">{describe(group)}</p>
                        </div>
                        <div className="flex shrink-0 gap-2">
                          <button
                            type="button"
                            onClick={() => setEditing(group.group_id)}
                            disabled={!members}
                            aria-label={`Edit ${group.name}`}
                            className={SMALL_BUTTON}
                          >
                            Edit
                          </button>
                          <button
                            type="button"
                            onClick={() => setDeleting(group)}
                            aria-label={`Delete ${group.name}`}
                            className={SMALL_BUTTON}
                          >
                            Delete
                          </button>
                        </div>
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            )}

            <div className="mt-3">
              {editing === "new" && members ? (
                <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
                  <GroupForm members={members} onSaved={handleSaved} onClose={() => setEditing(null)} />
                </div>
              ) : (
                <button type="button" onClick={() => setEditing("new")} disabled={!members} className={SMALL_BUTTON}>
                  New group
                </button>
              )}
            </div>
          </>
        )}
      </Loaded>

      {deleting && (
        <ConfirmDialog
          title="Delete this group?"
          confirmLabel="Delete group"
          busyLabel="Deleting…"
          isDestructive
          onConfirm={async () => {
            await deleteGroup(deleting.group_id);
            resource.setData((previous) => ({
              ...previous,
              groups: previous.groups.filter((group) => group.group_id !== deleting.group_id),
            }));
            showToast(`${deleting.name} was deleted.`);
            onChanged();
          }}
          onClose={() => setDeleting(null)}
        >
          {`Members of ${deleting.name} lose access to documents that were shared only with this group. No document or account is deleted.`}
        </ConfirmDialog>
      )}
    </Section>
  );
}

interface GroupFormProps {
  group?: Group;
  members: OrgMember[];
  onSaved: (group: Group) => void;
  onClose: () => void;
}

function GroupForm({ group, members, onSaved, onClose }: GroupFormProps) {
  const [name, setName] = useState(group?.name ?? "");
  const [selected, setSelected] = useState(group?.member_ids ?? []);
  const [error, setError] = useState<string | null>(null);
  const [isSaving, setIsSaving] = useState(false);

  const toggle = (sub: string) =>
    setSelected((previous) => (previous.includes(sub) ? previous.filter((id) => id !== sub) : [...previous, sub]));

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setIsSaving(true);
    setError(null);
    try {
      onSaved(await saveGroup(name.trim(), selected, group?.group_id));
    } catch (err) {
      setError((err as Error).message);
      setIsSaving(false);
    }
  };

  return (
    <form onSubmit={(event) => void handleSubmit(event)}>
      <fieldset disabled={isSaving}>
        <div className="flex">
          <input
            required
            autoFocus
            maxLength={60}
            aria-label="Group name"
            placeholder="Group name, such as HR"
            value={name}
            onChange={(event) => setName(event.target.value)}
            className={INPUT}
          />
        </div>
        <div className="mt-3 max-h-60 space-y-1.5 overflow-y-auto">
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
      </fieldset>
      {error && (
        <p role="alert" className="mt-2 text-sm text-red-700">
          {error}
        </p>
      )}
      <div className="mt-3 flex items-center gap-2">
        <button type="submit" disabled={isSaving || !name.trim()} className={PRIMARY_BUTTON}>
          {isSaving ? "Saving…" : "Save group"}
        </button>
        <button type="button" onClick={onClose} disabled={isSaving} className={SMALL_BUTTON}>
          Cancel
        </button>
      </div>
    </form>
  );
}
