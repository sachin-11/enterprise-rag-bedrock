import { expect, test } from "@playwright/test";

test("an admin replaces a document and restores the earlier version", async ({ page }) => {
  const history = ["Leave policy.pdf"]; // by version
  let sent = "";
  await page.route("http://api.test/**", async (route) => {
    const request = route.request();
    const headers = {
      "Access-Control-Allow-Origin": request.headers()["origin"] ?? "*",
      "Access-Control-Allow-Credentials": "true",
      "Access-Control-Allow-Headers": "content-type",
      "Access-Control-Allow-Methods": "GET, POST",
    };
    const { pathname } = new URL(request.url());
    const now = new Date().toISOString();
    if (request.method() === "OPTIONS") return route.fulfill({ status: 204, headers });
    if (pathname === "/auth/me") return route.fulfill({ headers, json: { email: "a@example.com", tenant_id: "t", is_admin: true } });
    if (pathname === "/documents/sync-kb") return route.fulfill({ headers, json: { status: "COMPLETE" } });
    if (pathname === "/documents") {
      const document = { document_id: "d1", filename: history[history.length - 1], upload_timestamp: now, status: "ready", version: history.length };
      return route.fulfill({ headers, json: { documents: [document], can_replace: true } });
    }
    if (pathname === "/documents/d1/versions" && request.method() === "GET") {
      const earlier = history.slice(0, -1).map((filename, i) => ({ version: i + 1, filename, replaced_at: now })).reverse();
      return route.fulfill({ headers, json: { current_version: history.length, earlier } });
    }
    const restored = pathname.match(/^\/documents\/d1\/versions\/(\d+)\/restore$/);
    if (restored) history.push(history[Number(restored[1]) - 1]);
    else if (pathname === "/documents/d1/versions") {
      sent = request.postData() ?? "";
      history.push("Leave policy 2027.pdf");
    } else return route.fulfill({ status: 404, headers, json: { detail: "Not part of this test" } });
    return route.fulfill({ status: 201, headers, json: { document_id: "d1", duplicate: false, version: history.length } });
  });

  await page.goto("/documents");
  await page.getByRole("button", { name: "Versions of Leave policy.pdf" }).click();
  await expect(page.getByText("None. This is the first version.")).toBeVisible();
  const input = page.getByLabel("New version");
  await input.setInputFiles({ name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("x") });
  await expect(page.getByText("Only PDF, Word (.docx), Excel (.xlsx) and CSV files are supported.")).toBeVisible();
  await input.setInputFiles({ name: "Leave policy 2027.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF new") });

  await expect(page.getByText("Version 2", { exact: true })).toBeVisible();
  expect(sent).toContain("%PDF new");

  await page.getByRole("button", { name: "Versions of Leave policy 2027.pdf" }).click();
  await expect(page.getByText("Version 1: Leave policy.pdf")).toBeVisible();
  await page.getByRole("button", { name: "Restore version 1" }).click();
  await expect(page.getByText("Version 3", { exact: true })).toBeVisible();
  await expect(page.getByText("Leave policy.pdf", { exact: true })).toBeVisible();
});
