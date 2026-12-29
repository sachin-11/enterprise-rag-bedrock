import { apiFetch } from "./auth";

export interface Group {
  group_id: string;
  name: string;
  member_ids: string[];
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

export async function listGroups(): Promise<{ enabled: boolean; groups: Group[] }> {
  const response = await apiFetch("/admin/groups");
  if (response.status === 404) return { enabled: false, groups: [] }; // an API from before groups
  return (await check(response, "Failed to load groups")).json();
}

/** Creates a group, or with groupId replaces its name and members. */
export async function saveGroup(name: string, memberIds: string[], groupId?: string): Promise<Group> {
  const response = await apiFetch(groupId ? `/admin/groups/${encodeURIComponent(groupId)}` : "/admin/groups", {
    method: groupId ? "PUT" : "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, member_ids: memberIds }),
  });
  return (await check(response, "Failed to save the group")).json();
}

export async function deleteGroup(groupId: string): Promise<void> {
  await check(await apiFetch(`/admin/groups/${encodeURIComponent(groupId)}`, { method: "DELETE" }), "Failed to delete the group");
}
