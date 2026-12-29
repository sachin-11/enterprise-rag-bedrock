import { expect, test, type Page, type Route } from "@playwright/test";

const EMPTY = "Ask about your documents";

/** Stands in for the backend. Like the real one, it saves a question to the chat the client names. */
class FakeApi {
  chats = new Map([["old", { title: "Old chat", messages: [{ role: "user", content: "Old question" }, { role: "assistant", content: "Old answer" }] }]]);
  asked: { query: string; conversation_id: string | null; document_id?: string }[] = [];
  opened: string[] = [];
  private held = new Map<string, Promise<void>>();

  /** Keeps the answer to this question back until the returned function is called. */
  hold(query: string): () => void {
    let release = () => {};
    this.held.set(query, new Promise((resolve) => (release = resolve)));
    return release;
  }

  async handle(route: Route) {
    const request = route.request();
    const { pathname } = new URL(request.url());
    const headers = {
      "Access-Control-Allow-Origin": new URL(request.headers()["origin"] ?? "http://localhost").origin,
      "Access-Control-Allow-Credentials": "true",
      "Access-Control-Allow-Headers": "content-type",
      "Access-Control-Allow-Methods": "GET, POST, DELETE",
    };
    const json = (body: unknown) => route.fulfill({ headers, json: body });

    if (pathname === "/auth/me") return json({ email: "a@example.com", tenant_id: "t", is_admin: false });
    if (pathname === "/documents") {
      return json({ documents: [{ document_id: "d1", filename: "policy.pdf", upload_timestamp: new Date().toISOString(), status: "ready" }] });
    }
    if (pathname === "/conversations") return json({ conversations: Array.from(this.chats, ([id, chat]) => summary(id, chat.title)) });
    if (pathname.startsWith("/conversations/")) {
      const id = pathname.split("/")[2];
      if (request.method() === "DELETE") {
        this.chats.delete(id);
        return json({});
      }
      this.opened.push(id);
      const chat = this.chats.get(id)!;
      return json({ ...summary(id, chat.title), messages: chat.messages.map((m) => ({ ...m, sources: [], created_at: new Date().toISOString() })) });
    }
    if (pathname === "/chat/query") {
      const body = request.postDataJSON();
      this.asked.push(body);
      await this.held.get(body.query);
      const id = body.conversation_id ?? `new-${this.chats.size}`;
      const answer = `Answer to ${body.query}`;
      if (!this.chats.has(id)) this.chats.set(id, { title: body.query, messages: [] });
      this.chats.get(id)!.messages.push({ role: "user", content: body.query }, { role: "assistant", content: answer });
      const events = [{ type: "token", text: answer }, { type: "conversation", conversation_id: id }, { type: "done" }];
      return route.fulfill({
        headers: { ...headers, "Content-Type": "text/event-stream" },
        body: events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(""),
      });
    }
    return route.fulfill({ status: 404, headers, json: { detail: `Not faked: ${pathname}` } });
  }
}

function summary(id: string, title: string) {
  const now = new Date().toISOString();
  return { conversation_id: id, title, created_at: now, updated_at: now };
}

let api: FakeApi;
test.beforeEach(async ({ page }) => {
  api = new FakeApi();
  await page.route("http://api.test/**", (route) => api.handle(route));
});

const sidebar = (page: Page) => page.getByRole("complementary", { name: "Chats" });
const newChat = (page: Page) => sidebar(page).getByRole("link", { name: "New chat" });
const chat = (page: Page) => page.getByRole("main");

async function ask(page: Page, question: string) {
  await page.getByRole("textbox").fill(question);
  await page.getByRole("textbox").press("Enter");
}

async function openOldChat(page: Page) {
  await page.goto("/chat/old");
  await expect(chat(page).getByText("Old answer")).toBeVisible();
}

/** The routes load slowly, as on a bad connection. */
async function slowRoutes(page: Page) {
  await page.route(/[?&]_rsc=/, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 2000));
    await route.continue().catch(() => {}); // the test may be over
  });
}

test("a question sent right after New chat starts a new chat", async ({ page }) => {
  await slowRoutes(page);
  await openOldChat(page);
  await newChat(page).click();
  await ask(page, "Fresh question");

  await expect.poll(() => api.asked.length).toBe(1);
  expect(api.asked[0].conversation_id).toBeNull();
  await expect(sidebar(page).getByRole("link", { name: "Fresh question" })).toBeVisible();
  await page.waitForTimeout(2500); // past the slow route
  await expect(chat(page).getByText("Answer to Fresh question")).toBeVisible();
  await expect(chat(page).getByText("Old answer")).toHaveCount(0);
  await expect(page).toHaveURL("/chat/new-1");
  expect(api.chats.get("old")!.messages).toHaveLength(2);
});

for (const from of ["a new chat", "a saved chat"]) {
  test(`a late answer in ${from} leaves the next chat alone`, async ({ page }) => {
    if (from === "a saved chat") await openOldChat(page);
    else await page.goto("/chat");
    const release = api.hold("Slow question");
    await ask(page, "Slow question");
    await expect.poll(() => api.asked.length).toBe(1);

    await newChat(page).click();
    await expect(chat(page).getByText(EMPTY)).toBeVisible();
    release();
    // The answer was saved, so the earlier chat is up to date in the sidebar.
    if (from === "a new chat") await expect(sidebar(page).getByRole("link", { name: "Slow question" })).toBeVisible();
    await page.waitForTimeout(300);
    await expect(page).toHaveURL("/chat");
    await expect(chat(page).getByText(EMPTY)).toBeVisible();

    await ask(page, "Next question");
    await expect(chat(page).getByText("Answer to Next question")).toBeVisible();
    expect(api.asked[1].conversation_id).toBeNull();
    await expect(chat(page).getByText("Slow question")).toHaveCount(0);
  });
}

test("the first answer changes the address without reloading the chat", async ({ page }) => {
  await page.goto("/chat");
  await expect(chat(page).getByText(EMPTY)).toBeVisible();
  await chat(page).evaluate((element) => element.setAttribute("data-same-view", ""));
  const routeRequests: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/chat/new-1") && request.url().includes("_rsc")) routeRequests.push(request.url());
  });
  await ask(page, "First question");

  await expect(page).toHaveURL("/chat/new-1");
  await expect(sidebar(page).getByRole("link", { name: "First question" })).toHaveAttribute("aria-current", "page");
  await page.waitForTimeout(500);
  await expect(page.locator("main[data-same-view]")).toBeVisible();
  await expect(chat(page).getByText("Answer to First question")).toBeVisible();
  expect(api.opened).toEqual([]);

  await ask(page, "Follow-up");
  await expect(chat(page).getByText("Answer to Follow-up")).toBeVisible();
  expect(api.asked[1].conversation_id).toBe("new-1");
  await expect(page.locator("main[data-same-view]")).toBeVisible();
});

test("New chat, back, forward and refresh work after the address changed", async ({ page }) => {
  await page.goto("/chat");
  await ask(page, "First question");
  await expect(page).toHaveURL("/chat/new-1");

  await newChat(page).click();
  await expect(page).toHaveURL("/chat");
  await expect(chat(page).getByText(EMPTY)).toBeVisible();

  await page.goBack();
  await expect(page).toHaveURL("/chat/new-1");
  await expect(chat(page).getByText("Answer to First question")).toBeVisible();
  await page.goForward();
  await expect(page).toHaveURL("/chat");
  await expect(chat(page).getByText(EMPTY)).toBeVisible();

  await ask(page, "Second question");
  await expect(page).toHaveURL("/chat/new-2");
  expect(api.asked[1].conversation_id).toBeNull();

  await page.reload();
  await expect(chat(page).getByText("Answer to Second question")).toBeVisible();
  await ask(page, "Follow-up");
  await expect(chat(page).getByText("Answer to Follow-up")).toBeVisible();
  expect(api.asked[2].conversation_id).toBe("new-2");
});

test("chats open from the sidebar, and back returns to the one before", async ({ page }) => {
  await page.goto("/chat");
  await ask(page, "First question");
  await expect(page).toHaveURL("/chat/new-1");

  await sidebar(page).getByRole("link", { name: "Old chat" }).click();
  await expect(page).toHaveURL("/chat/old");
  await expect(chat(page).getByText("Old answer")).toBeVisible();
  await expect(chat(page).getByText("First question")).toHaveCount(0);
  await ask(page, "Follow-up");
  await expect(chat(page).getByText("Answer to Follow-up")).toBeVisible();
  expect(api.asked[1].conversation_id).toBe("old");

  await page.goBack();
  await expect(page).toHaveURL("/chat/new-1");
  await expect(chat(page).getByText("Answer to First question")).toBeVisible();
  await expect(chat(page).getByText("Old answer")).toHaveCount(0);
});

test("a question about one document keeps it, and New chat drops it", async ({ page }) => {
  await page.goto("/chat?document=d1");
  await expect(page.getByText("Searching only policy.pdf")).toBeVisible();
  await ask(page, "First question");
  await expect(page).toHaveURL("/chat/new-1?document=d1");
  await expect(page.getByText("Searching only policy.pdf")).toBeVisible();

  await newChat(page).click();
  await expect(page).toHaveURL("/chat");
  await ask(page, "Second question");
  await expect(chat(page).getByText("Answer to Second question")).toBeVisible();
  expect(api.asked.map((body) => body.document_id)).toEqual(["d1", undefined]);
  expect(api.asked[1].conversation_id).toBeNull();
});

test("the chat link and other pages work after the address changed", async ({ page }) => {
  await page.goto("/chat");
  await ask(page, "First question");
  await expect(page).toHaveURL("/chat/new-1");

  const nav = page.getByRole("navigation", { name: "Main" });
  await nav.getByRole("link", { name: "Documents" }).click();
  await expect(page.getByRole("heading", { name: "Documents" })).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL("/chat/new-1");
  await expect(chat(page).getByText("Answer to First question")).toBeVisible();

  await nav.getByRole("link", { name: "Chat" }).click();
  await expect(page).toHaveURL("/chat");
  await expect(chat(page).getByText(EMPTY)).toBeVisible();
});

test("deleting the open chat starts a new one", async ({ page }) => {
  await openOldChat(page);
  await sidebar(page).getByRole("button", { name: /^Delete chat/ }).click();
  await page.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(page).toHaveURL("/chat");
  await expect(chat(page).getByText(EMPTY)).toBeVisible();
  await ask(page, "Fresh question");
  await expect(chat(page).getByText("Answer to Fresh question")).toBeVisible();
  expect(api.asked[0].conversation_id).toBeNull();
});

test("a blocked answer replaces the text shown before it", async ({ page }) => {
  await page.route("http://api.test/chat/query", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    const source = { chunk_id: "c1", doc_name: "policy.pdf", excerpt: "x", document_id: "d1" };
    const events = [
      { type: "sources", sources: [source] },
      { type: "token", text: "First part. " },
      { type: "blocked" },
      { type: "token", text: "I can't help with that request." },
      { type: "conversation", conversation_id: "blocked-chat" },
      { type: "done" },
    ];
    return route.fulfill({
      headers: {
        "Access-Control-Allow-Origin": "http://localhost:3210",
        "Access-Control-Allow-Credentials": "true",
        "Content-Type": "text/event-stream",
      },
      body: events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(""),
    });
  });
  await page.goto("/chat");
  await page.getByRole("button", { name: /^What is "policy.pdf" about/ }).click();
  await expect(page.getByText("I can't help with that request.")).toBeVisible();
  await expect(page.getByText("First part.")).toHaveCount(0);
});
