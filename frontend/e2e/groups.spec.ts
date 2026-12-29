import { expect, test } from "@playwright/test";

test("an admin makes a group and shares a document with it", async ({ page }) => {
  const member = (sub: string, is_self = false) => ({
    sub, email: `${sub}@example.com`, is_self, is_admin: is_self, enabled: true, query_count: 0, total_cost: 0, avg_latency_s: null,
  });
  let groups: { group_id: string; name: string; member_ids: string[] }[] = [];
  let sharing = { document_id: "d1", uploaded_by: "boss", shared_with: ["bob"], shared_with_groups: [] as string[] };
  await page.route("http://api.test/**", async (route) => {
    const request = route.request();
    const headers = {
      "Access-Control-Allow-Origin": request.headers()["origin"] ?? "*",
      "Access-Control-Allow-Credentials": "true",
      "Access-Control-Allow-Headers": "content-type",
      "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE",
    };
    const pathname = decodeURIComponent(new URL(request.url()).pathname);
    const method = request.method();
    const reply = (json: unknown, status = 200) => route.fulfill({ status, headers, json });
    if (method === "OPTIONS") return route.fulfill({ status: 204, headers });
    if (pathname === "/auth/me") return reply({ email: "boss@example.com", tenant_id: "t", is_admin: true });
    if (pathname === "/admin/users") return reply({ members: [member("boss", true), member("alice"), member("bob")] });
    if (pathname === "/admin/groups" && method === "GET") return reply({ enabled: true, groups });
    if (pathname === "/admin/groups") {
      groups = [{ group_id: "group:1", ...request.postDataJSON() }];
      return reply(groups[0], 201);
    }
    if (pathname === "/admin/groups/group:1" && method === "PUT") {
      if (request.postDataJSON().name === "Sales") return reply({ detail: "There is already a group with this name." }, 400);
      groups = [{ group_id: "group:1", ...request.postDataJSON() }];
      return reply(groups[0]);
    }
    if (pathname === "/admin/groups/group:1") {
      groups = [];
      return route.fulfill({ status: 204, headers });
    }
    if (pathname === "/documents")
      return reply({ documents: [{ document_id: "d1", filename: "Leave.pdf", upload_timestamp: new Date().toISOString(), status: "ready" }], can_replace: false });
    if (pathname === "/documents/d1/shares") {
      if (method === "PUT") {
        const { user_ids, group_ids } = request.postDataJSON();
        sharing = { ...sharing, shared_with: user_ids, shared_with_groups: group_ids };
      }
      return reply(sharing);
    }
    if (pathname === "/documents/sync-kb") return reply({ status: "COMPLETE" });
    return reply({ detail: "Not part of this test" }, 503);
  });

  await page.goto("/admin?tab=team");
  await page.getByRole("button", { name: "New group" }).click();
  await page.getByLabel("Group name").fill("HR");
  await page.getByLabel("alice@example.com", { exact: true }).check();
  await page.getByRole("button", { name: "Save group" }).click();
  await page.getByRole("button", { name: "Edit HR" }).click();
  await page.getByLabel("Group name").fill("Sales");
  await page.getByRole("button", { name: "Save group" }).click();
  await expect(page.getByText("There is already a group with this name.")).toBeVisible();
  await page.getByLabel("Group name").fill("People team");
  await page.getByLabel("bob@example.com", { exact: true }).check();
  await page.getByRole("button", { name: "Save group" }).click();
  await expect(page.getByText("alice@example.com, bob@example.com")).toBeVisible();

  await page.goto("/documents");
  await page.getByRole("button", { name: /share/i }).first().click();
  await expect(page.getByLabel("bob@example.com")).toBeChecked();
  await page.getByLabel("People team (group, 2 members)").check();
  await page.getByLabel("bob@example.com").uncheck();
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect.poll(() => sharing).toMatchObject({ shared_with: [], shared_with_groups: ["group:1"] });

  await page.goto("/admin?tab=team");
  await page.getByRole("button", { name: "Delete People team" }).click();
  await page.getByRole("button", { name: "Delete group" }).click();
  await expect(page.getByText("No groups yet.")).toBeVisible();
});
