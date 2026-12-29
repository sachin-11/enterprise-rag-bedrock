import { apiFetch } from "./auth";

/** Where AI tools connect to. */
export const MCP_URL = `${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/mcp`;

export interface AccessToken {
  token_id: string;
  name: string;
  created_at: string;
  expires_at: string;
  last_used_at: string | null;
}

export interface CreatedToken extends AccessToken {
  /** Sent only in the answer that creates it. */
  token: string;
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

export async function listTokens(): Promise<{ enabled: boolean; tokens: AccessToken[] }> {
  return (await check(await apiFetch("/mcp/tokens"), "Failed to load your tokens")).json();
}

export async function createToken(name: string): Promise<CreatedToken> {
  const response = await apiFetch("/mcp/tokens", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  return (await check(response, "Failed to create the token")).json();
}

export async function deleteToken(tokenId: string): Promise<void> {
  const response = await apiFetch(`/mcp/tokens/${encodeURIComponent(tokenId)}`, { method: "DELETE" });
  if (response.status === 404) return; // already gone
  await check(response, "Failed to delete the token");
}
