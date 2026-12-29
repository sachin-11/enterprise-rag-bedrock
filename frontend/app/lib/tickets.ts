import { apiFetch } from "./auth";

export interface Ticket {
  ticket_id: string;
  title: string;
  description: string;
  status: "draft" | "expired" | "cancelled" | "open" | "resolved";
  user_email: string;
  created_at: string;
}

async function readJson<T>(response: Response, fallback: string): Promise<T> {
  if (response.ok) return (await response.json()) as T;
  let message = `${fallback} (${response.status}).`;
  try {
    const body = await response.json();
    if (body?.detail) message = body.detail;
  } catch {
    // keep the fallback message
  }
  throw new Error(message);
}

export async function getTicket(ticketId: string): Promise<Ticket> {
  return readJson(await apiFetch(`/tickets/${ticketId}`), "Failed to load the ticket");
}

export async function answerDraft(ticketId: string, answer: "confirm" | "cancel"): Promise<Ticket> {
  return readJson(await apiFetch(`/tickets/${ticketId}/${answer}`, { method: "POST" }), "Failed to update the ticket");
}

export async function listOrgTickets(): Promise<{ enabled: boolean; tickets: Ticket[] }> {
  return readJson(await apiFetch("/admin/tickets"), "Failed to load tickets");
}

export async function resolveTicket(ticketId: string): Promise<Ticket> {
  return readJson(
    await apiFetch(`/admin/tickets/${ticketId}/resolve`, { method: "POST" }),
    "Failed to resolve the ticket",
  );
}
