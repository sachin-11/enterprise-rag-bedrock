import { expect, test } from "@playwright/test";

test("an admin turns a downvoted answer into a test case", async ({ page }) => {
  const asked = (run_id: string, question: string) => ({
    run_id, question, answer: "Ten days.", comment: null, is_follow_up: false, asked_at: new Date().toISOString(),
  });
  const downvoted = [asked("r1", "How many leave days?"), asked("r2", "Who won the match?")];
  const reviewed = new Set<string>();
  const cases = new Map<string, object>();
  await page.route("http://api.test/**", async (route) => {
    const request = route.request();
    const headers = {
      "Access-Control-Allow-Origin": request.headers()["origin"] ?? "*",
      "Access-Control-Allow-Credentials": "true",
      "Access-Control-Allow-Headers": "content-type",
      "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE",
    };
    const { pathname } = new URL(request.url());
    const method = request.method();
    if (method === "OPTIONS") return route.fulfill({ status: 204, headers });
    if (pathname === "/auth/me") return route.fulfill({ headers, json: { email: "a@example.com", tenant_id: "t", is_admin: true } });
    if (pathname === "/admin/downvoted-answers")
      return route.fulfill({ headers, json: { enabled: true, answers: downvoted.filter((a) => !reviewed.has(a.run_id)) } });
    if (pathname === "/admin/eval-cases") return route.fulfill({ headers, json: { cases: Array.from(cases.values()) } });
    const runId = pathname.match(/\/(r\d)/)?.[1];
    if (!runId) return route.fulfill({ status: 503, headers, json: { detail: "Not part of this test" } });
    if (method === "DELETE") {
      reviewed.delete(runId);
      cases.delete(runId);
      return route.fulfill({ status: 204, headers });
    }
    reviewed.add(runId);
    if (method === "POST") return route.fulfill({ status: 204, headers });
    const { question } = downvoted.find((a) => a.run_id === runId)!;
    const saved = { run_id: runId, question, is_follow_up: false, created_at: new Date().toISOString(), ...request.postDataJSON() };
    cases.set(runId, saved);
    return route.fulfill({ headers, json: saved });
  });

  await page.goto("/admin?tab=quality");
  const leave = page.getByRole("listitem").filter({ hasText: "How many leave days?" });
  await leave.getByRole("button", { name: "Write the correct answer" }).click();
  await expect(leave.getByRole("button", { name: "Save test case" })).toBeDisabled();
  await leave.getByLabel("Correct answer").fill("Twenty days.");
  await leave.getByRole("button", { name: "Save test case" }).click();
  await expect(leave.getByText("Correct answer: Twenty days.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Write the correct answer" })).toHaveCount(1);

  await page.getByRole("button", { name: "Ignore" }).click();
  await page.getByRole("button", { name: "Undo" }).click();
  await page.getByRole("button", { name: "Ignore" }).click();
  await expect(page.getByText("Ignored: Who won the match?")).toBeVisible();

  await page.reload();
  await expect(page.getByText("None left to review.")).toBeVisible();
  await leave.getByRole("button", { name: "Edit" }).click();
  await leave.getByRole("checkbox").check();
  await leave.getByRole("button", { name: "Save test case" }).click();
  await expect(leave.getByText("The app should say the documents don't have this.")).toBeVisible();

  await leave.getByRole("button", { name: "Delete" }).click();
  await page.getByRole("button", { name: "Delete test case" }).click();
  await expect(page.getByText("No test cases yet.")).toBeVisible();
  await expect(leave.getByRole("button", { name: "Write the correct answer" })).toBeVisible();
});
