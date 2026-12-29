const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export interface AuthUser {
  email: string;
  tenant_id: string;
  is_admin: boolean;
  /** A visitor of the public demo, who has no account. */
  is_demo?: boolean;
}

async function parseErrorMessage(response: Response, fallback: string): Promise<string> {
  try {
    const body = await response.json();
    if (body?.detail) return body.detail;
  } catch {
    // fall back to the default message below
  }
  return fallback;
}

// Reads that take longer than this fail with a message instead of leaving a
// loading placeholder on screen forever. Admin reads query LangSmith, which is
// slower. Writes have no limit here: indexing can take minutes.
const READ_TIMEOUT_MS = 30_000;
const ADMIN_READ_TIMEOUT_MS = 60_000;

/** Fired when the session has ended and can't be renewed; AuthProvider listens. */
export const SESSION_EXPIRED_EVENT = "session-expired";

/** fetch() whose failures carry a message that can be shown to the user. */
async function request(url: string, init: RequestInit): Promise<Response> {
  try {
    return await fetch(url, { ...init, credentials: "include" });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error; // the caller cancelled it
    if (error instanceof DOMException && error.name === "TimeoutError") {
      throw new Error("The server took too long to respond. Please try again.");
    }
    throw new Error("Can't reach the server. Check your connection and try again.");
  }
}

// Coalesces concurrent 401s (e.g. several components fetching on mount) into
// a single /auth/refresh call instead of one per failed request.
let refreshInFlight: Promise<boolean> | null = null;

/** False means the session has ended. A refresh that couldn't be completed throws instead. */
function refreshSession(): Promise<boolean> {
  if (!refreshInFlight) {
    refreshInFlight = request(`${API_BASE}/auth/refresh`, {
      method: "POST",
      signal: AbortSignal.timeout(READ_TIMEOUT_MS),
    })
      .then((response) => {
        if (response.ok) return true;
        if (response.status === 401) return false;
        throw new Error("The server is having trouble right now. Please try again.");
      })
      .finally(() => {
        refreshInFlight = null;
      });
  }
  return refreshInFlight;
}

/**
 * fetch() wrapper for calls that expect an authenticated session: sends the
 * session cookie, and on a 401 (expired IdToken) makes one attempt to
 * silently refresh it via the RefreshToken cookie before retrying once.
 * Not used for signup/login themselves — a 401 there means wrong
 * credentials, not an expired session, so retrying via refresh is pointless.
 */
export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const url = path.startsWith("http") ? path : `${API_BASE}${path}`;
  const isRead = (init.method ?? "GET") === "GET" && !init.signal;
  const send = () =>
    request(
      url,
      isRead
        ? {
            ...init,
            signal: AbortSignal.timeout(path.startsWith("/admin") ? ADMIN_READ_TIMEOUT_MS : READ_TIMEOUT_MS),
          }
        : init,
    );

  const response = await send();
  if (response.status !== 401) return response;

  if (!(await refreshSession())) {
    window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT));
    return response;
  }
  return send();
}

export async function signup(email: string, password: string, orgSlug: string): Promise<void> {
  const response = await request(`${API_BASE}/auth/signup`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password, org_slug: orgSlug }),
  });
  if (!response.ok) throw new Error(await parseErrorMessage(response, `Signup failed (${response.status}).`));
}

export async function confirmSignup(email: string, confirmationCode: string): Promise<void> {
  const response = await request(`${API_BASE}/auth/confirm`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, confirmation_code: confirmationCode }),
  });
  if (!response.ok) throw new Error(await parseErrorMessage(response, `Confirmation failed (${response.status}).`));
}

export async function login(email: string, password: string): Promise<AuthUser> {
  const response = await request(`${API_BASE}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  });
  if (!response.ok) throw new Error(await parseErrorMessage(response, `Login failed (${response.status}).`));
  return (await response.json()) as AuthUser;
}

export async function forgotPassword(email: string): Promise<void> {
  const response = await request(`${API_BASE}/auth/forgot-password`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email }),
  });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to start password reset (${response.status}).`));
  }
}

export async function resetPassword(email: string, confirmationCode: string, newPassword: string): Promise<void> {
  const response = await request(`${API_BASE}/auth/reset-password`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, confirmation_code: confirmationCode, new_password: newPassword }),
  });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Password reset failed (${response.status}).`));
  }
}

export interface InvitePreview {
  org_slug: string;
  email?: string; // missing until the backend with email-bound invites is deployed
}

export async function getInvitePreview(token: string): Promise<InvitePreview> {
  const response = await request(`${API_BASE}/auth/invite-preview?token=${encodeURIComponent(token)}`, {
    signal: AbortSignal.timeout(READ_TIMEOUT_MS),
  });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `This invite link is invalid (${response.status}).`));
  }
  return (await response.json()) as InvitePreview;
}

export async function joinOrg(token: string, email: string, password: string): Promise<void> {
  const response = await request(`${API_BASE}/auth/join`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token, email, password }),
  });
  if (!response.ok) throw new Error(await parseErrorMessage(response, `Failed to join (${response.status}).`));
}

/** False also when it can't be found out: the page works without the demo. */
export async function isDemoEnabled(): Promise<boolean> {
  try {
    const response = await request(`${API_BASE}/auth/demo`, { signal: AbortSignal.timeout(READ_TIMEOUT_MS) });
    return response.ok && ((await response.json()) as { enabled: boolean }).enabled;
  } catch {
    return false;
  }
}

export async function startDemo(): Promise<AuthUser> {
  const response = await request(`${API_BASE}/auth/demo`, {
    method: "POST",
    signal: AbortSignal.timeout(READ_TIMEOUT_MS),
  });
  if (!response.ok) throw new Error(await parseErrorMessage(response, `The demo couldn't be started (${response.status}).`));
  const user = await me();
  // The API is on another site, and some browsers don't keep cookies from there.
  if (!user) throw new Error("Your browser blocks the demo's cookie. Try Chrome or Edge on a computer.");
  return user;
}

export async function logout(): Promise<void> {
  const response = await request(`${API_BASE}/auth/logout`, {
    method: "POST",
    signal: AbortSignal.timeout(READ_TIMEOUT_MS),
  });
  if (!response.ok) throw new Error("The server is having trouble right now. Please try again.");
}

/** Restores the session from the httpOnly cookie on page load. Returns null if not logged in. */
export async function me(): Promise<AuthUser | null> {
  const response = await apiFetch("/auth/me");
  if (response.status === 401 || response.status === 403) return null;
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to load session (${response.status}).`));
  }
  return (await response.json()) as AuthUser;
}
