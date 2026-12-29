import { expect, test } from "@playwright/test";

test("an admin connects a Google Drive folder and disconnects it", async ({ page }) => {
  const folder = {
    folder_id: "f1", name: "HR", is_syncing: true, last_synced_at: null as string | null, error: null, document_count: 0,
    problems: [] as { filename: string; reason: string }[],
  };
  let folders: (typeof folder)[] = [];
  let sent: unknown;
  let checks = 0;
  await page.route("http://api.test/**", async (route) => {
    const request = route.request();
    const headers = {
      "Access-Control-Allow-Origin": request.headers()["origin"] ?? "*",
      "Access-Control-Allow-Credentials": "true",
      "Access-Control-Allow-Headers": "content-type",
      "Access-Control-Allow-Methods": "GET, POST, DELETE",
    };
    const { pathname } = new URL(request.url());
    const method = request.method();
    const reply = (json: unknown, status = 200) => route.fulfill({ status, headers, json });
    const done = () => route.fulfill({ status: 204, headers });
    if (method === "OPTIONS") return done();
    if (pathname === "/auth/me") return reply({ email: "boss@example.com", tenant_id: "t", is_admin: true });
    if (pathname === "/admin/groups") return reply({ enabled: true, groups: [{ group_id: "group:1", name: "HR team", member_ids: [] }] });
    if (pathname === "/admin/drive-folders" && method === "GET") {
      const body = { enabled: true, account_email: "rag@project.iam.gserviceaccount.com", code: "rag-123", folders };
      // The sync finishes after the page has seen it running.
      folders = folders.map((f) => ({
        ...f, is_syncing: false, last_synced_at: new Date().toISOString(), document_count: 2,
        problems: [{ filename: "Budget.xlsx", reason: "Only PDF files are supported." }],
      }));
      return reply(body);
    }
    if (pathname === "/admin/drive-folders") {
      if (request.postDataJSON().url === "wrong") return reply({ detail: "This isn't a link to a Google Drive folder." }, 400);
      sent = request.postDataJSON();
      folders = [folder];
      return done();
    }
    if (pathname === "/admin/drive-folders/f1/sync") {
      checks += 1;
      return done();
    }
    if (pathname === "/admin/drive-folders/f1") {
      folders = [];
      return done();
    }
    return reply({ detail: "Not part of this test" }, 503);
  });

  await page.goto("/upload");
  await page.getByRole("button", { name: "Connect a folder" }).click();
  await expect(page.getByText("rag@project.iam.gserviceaccount.com")).toBeVisible();
  await expect(page.getByText("rag-123")).toBeVisible();
  await page.getByLabel("Folder link").fill("wrong");
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(page.getByText("This isn't a link to a Google Drive folder.")).toBeVisible();
  await page.getByLabel("Folder link").fill("https://drive.google.com/drive/folders/f1");
  await page.getByLabel("HR team").check();
  await page.getByRole("button", { name: "Connect", exact: true }).click();

  await expect(page.getByText("0 documents · Copying files…")).toBeVisible();
  expect(sent).toEqual({ url: "https://drive.google.com/drive/folders/f1", group_ids: ["group:1"] });
  await expect(page.getByText(/2 documents · Last checked/)).toBeVisible({ timeout: 8000 });
  await page.getByText("1 file needs attention").click();
  await expect(page.getByText("Budget.xlsx")).toBeVisible();

  await page.getByRole("button", { name: "Check HR now" }).click();
  await expect.poll(() => checks).toBe(1);
  await page.getByRole("button", { name: "Disconnect HR" }).click();
  await page.getByRole("button", { name: "Disconnect", exact: true }).last().click();
  await expect(page.getByText(/2 documents/)).toBeHidden();
  await expect(page.getByRole("button", { name: "Connect a folder" })).toBeVisible();
});
