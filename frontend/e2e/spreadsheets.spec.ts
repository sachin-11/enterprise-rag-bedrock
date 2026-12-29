import { expect, test } from "@playwright/test";

const SQL = 'SELECT "salesperson", SUM("amount_usd") FROM d1.robot_sales_2026 GROUP BY 1';

test("a calculated answer shows how it was calculated", async ({ page }) => {
  await page.route("http://api.test/**", async (route) => {
    const request = route.request();
    const { pathname } = new URL(request.url());
    const headers = {
      "Access-Control-Allow-Origin": request.headers()["origin"] ?? "*",
      "Access-Control-Allow-Credentials": "true",
      "Access-Control-Allow-Headers": "content-type",
    };
    const json = (body: unknown) => route.fulfill({ headers, json: body });
    if (pathname === "/auth/me") return json({ email: "a@example.com", tenant_id: "t", is_admin: true });
    if (pathname === "/documents") {
      return json({ documents: [{ document_id: "d1", filename: "Robot Sales 2026.csv", upload_timestamp: new Date().toISOString(), status: "ready" }] });
    }
    if (pathname === "/conversations") return json({ conversations: [] });
    if (pathname === "/chat/query") {
      const sources = [
        { chunk_id: "t", doc_name: "Robot Sales 2026.csv", excerpt: "Calculated from 140 rows. Left out 1 total row.", document_id: "d1", sql: SQL },
        { chunk_id: "p", doc_name: "Policy.pdf", excerpt: "Bonus rules.", document_id: "d2", sql: null },
      ];
      const events = [
        { type: "status", stage: "calculating" },
        { type: "sources", sources },
        { type: "token", text: "Daniel Cruz sold the most: $191,850 [1]. The bonus rules apply [2]." },
        { type: "conversation", conversation_id: "c1" },
        { type: "done" },
      ];
      return route.fulfill({
        headers: { ...headers, "Content-Type": "text/event-stream" },
        body: events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(""),
      });
    }
    return route.fulfill({ status: 404, headers, json: { detail: `Not faked: ${pathname}` } });
  });
  await page.goto("/chat");
  await expect(page.getByRole("button", { name: /totals of the number columns in "Robot Sales/ })).toBeVisible();
  await page.getByRole("textbox").fill("Who sold the most in March?");
  await page.getByRole("textbox").press("Enter");
  await expect(page.getByText("$191,850")).toBeVisible();

  const query = page.getByText(SQL);
  const details = page.getByText("How this was calculated");
  await page.getByText("Sources (2)").click();
  await expect(page.getByText("Left out 1 total row.")).toBeVisible();
  await expect(details).toHaveCount(1); // not for the passage from a document
  await expect(query).toBeHidden();
  await details.click();
  await expect(query).toBeVisible();
});
