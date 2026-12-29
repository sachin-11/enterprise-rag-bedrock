import { expect, test } from "@playwright/test";

test("a token is shown once and can be deleted", async ({ page }) => {
  const now = new Date();
  const view = { token_id: "t1", name: "Laptop", created_at: now.toISOString(), expires_at: new Date(+now + 90 * 86_400_000).toISOString(), last_used_at: null };
  let tokens: (typeof view)[] = [];
  await page.route("http://api.test/**", async (route) => {
    const request = route.request();
    const headers = {
      "Access-Control-Allow-Origin": request.headers()["origin"] ?? "*",
      "Access-Control-Allow-Credentials": "true",
      "Access-Control-Allow-Headers": "content-type",
      "Access-Control-Allow-Methods": "GET, POST, DELETE",
    };
    const { pathname } = new URL(request.url());
    if (pathname === "/auth/me") return route.fulfill({ headers, json: { email: "a@example.com", tenant_id: "t", is_admin: false } });
    if (request.method() === "POST") {
      tokens = [view];
      return route.fulfill({ status: 201, headers, json: { ...view, token: "rag_secret" } });
    }
    if (request.method() === "DELETE") {
      tokens = [];
      return route.fulfill({ status: 204, headers });
    }
    return route.fulfill({ headers, json: { enabled: true, tokens } });
  });

  await page.goto("/connect");
  await page.getByLabel("Token name").fill("Laptop");
  await page.getByRole("button", { name: "Create token" }).click();
  await expect(page.getByText("rag_secret", { exact: true })).toBeVisible();
  await expect(page.getByText(/^claude mcp add .*http:\/\/api\.test\/mcp .*Bearer rag_secret"$/)).toBeVisible();

  await page.reload();
  await expect(page.getByText("Never used")).toBeVisible();
  await expect(page.getByText("rag_secret")).toHaveCount(0);

  await page.getByRole("button", { name: "Delete token “Laptop”" }).click();
  await page.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(page.getByText("No tokens yet.")).toBeVisible();
});
