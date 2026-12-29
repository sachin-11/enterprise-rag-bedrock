import { expect, test, type Page } from "@playwright/test";

interface Options {
  isEnabled?: boolean;
  /** False: the browser doesn't keep the API's cookie. */
  keepsCookie?: boolean;
}

/** Stands in for the backend. Returns the paths that were requested with POST. */
async function fakeApi(page: Page, { isEnabled = true, keepsCookie = true }: Options = {}): Promise<string[]> {
  const posted: string[] = [];
  let hasSession = false;
  await page.route("http://api.test/**", async (route) => {
    const request = route.request();
    const headers = {
      "Access-Control-Allow-Origin": request.headers()["origin"] ?? "*",
      "Access-Control-Allow-Credentials": "true",
      "Access-Control-Allow-Headers": "content-type",
      "Access-Control-Allow-Methods": "GET, POST, DELETE",
    };
    const { pathname } = new URL(request.url());
    const json = (body: unknown, status = 200) => route.fulfill({ status, headers, json: body });
    if (request.method() === "POST") posted.push(pathname);

    if (pathname === "/auth/demo" && request.method() === "GET") return json({ enabled: isEnabled });
    if (pathname === "/auth/demo") {
      hasSession = keepsCookie;
      return route.fulfill({ status: 204, headers });
    }
    if (pathname === "/auth/logout") {
      hasSession = false;
      return json({ message: "Logged out." });
    }
    if (!hasSession) return json({ detail: "Not authenticated" }, 401);
    if (pathname === "/auth/me") {
      return json({ email: "visitor@example.com", tenant_id: "demo_company", is_admin: false, is_demo: true });
    }
    if (pathname === "/documents") {
      return json({ documents: [{ document_id: "d1", filename: "PTO.pdf", upload_timestamp: new Date().toISOString(), status: "ready" }] });
    }
    if (pathname === "/conversations") return json({ conversations: [] });
    if (pathname === "/chat/query") return json({ detail: "The demo's question limit for today is reached." }, 429);
    return json({ detail: `Not faked: ${pathname}` }, 404);
  });
  return posted;
}

test("a visitor tries the demo and leaves it to sign up", async ({ page }) => {
  await fakeApi(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Try the demo" }).click();
  await expect(page).toHaveURL(/\/chat$/);
  await expect(page.getByText("Don't enter private information.")).toBeVisible();
  await expect(page.getByRole("list", { name: "Suggested questions" }).getByRole("button")).toHaveCount(6);

  await page.getByRole("button", { name: "Account" }).click();
  await expect(page.getByText("Demo visitor")).toBeVisible();
  await expect(page.getByRole("link", { name: "Connect AI tools" })).toHaveCount(0);
  await page.keyboard.press("Escape");

  await page.getByRole("button", { name: /gym memberships/ }).click();
  await expect(page.getByText("The demo's question limit for today is reached.")).toBeVisible();

  await page.getByRole("button", { name: "Sign up to use your own" }).click();
  await expect(page).toHaveURL(/\/signup$/);
  await expect(page.getByRole("heading", { name: /sign up|create/i })).toBeVisible();
});

test("the login page offers the demo, and leaving it returns there", async ({ page }) => {
  const posted = await fakeApi(page);
  await page.goto("/login");
  await page.getByRole("button", { name: "Try the demo" }).click();
  await expect(page).toHaveURL(/\/chat$/);
  await page.getByRole("button", { name: "Account" }).click();
  await page.getByRole("button", { name: "Leave the demo" }).click();
  await expect(page).toHaveURL(/\/login$/);
  expect(posted).toContain("/auth/logout");
});

test("a browser that blocks the cookie gets an explanation", async ({ page }) => {
  await fakeApi(page, { keepsCookie: false });
  await page.goto("/");
  await page.getByRole("button", { name: "Try the demo" }).click();
  await expect(page.getByText(/^Your browser blocks the demo's cookie/)).toBeVisible();
  await expect(page).toHaveURL(/\/$/);
});

test("the button is hidden while the demo is off", async ({ page }) => {
  await fakeApi(page, { isEnabled: false });
  const status = page.waitForResponse("http://api.test/auth/demo");
  await page.goto("/");
  await status;
  await expect(page.getByRole("link", { name: "Sign up" }).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Try the demo" })).toHaveCount(0);
});
