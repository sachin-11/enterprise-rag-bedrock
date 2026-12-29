"use client";

import { useCallback, useEffect, useState } from "react";
import { answerDraft, getTicket, type Ticket } from "../../lib/tickets";

const STATUS_TEXT: Record<Exclude<Ticket["status"], "draft">, string> = {
  open: "Created. Your admin can see it now.",
  resolved: "Resolved by your admin.",
  cancelled: "Cancelled. No ticket was created.",
  expired: "This draft has expired. Ask for a new ticket.",
};

const BUTTON = "rounded-md px-3 py-1.5 text-xs font-medium shadow-sm transition-colors disabled:opacity-50";
const SECONDARY = `${BUTTON} border border-gray-300 bg-white text-gray-700 hover:bg-gray-50`;

/** Loads its own state, so a reopened chat shows what has happened to the ticket since. */
export function TicketCard({ ticketId }: { ticketId: string }) {
  const [ticket, setTicket] = useState<Ticket | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isBusy, setIsBusy] = useState(false);

  const load = useCallback(() => {
    setError(null);
    getTicket(ticketId).then(setTicket, (err: Error) => setError(err.message));
  }, [ticketId]);
  useEffect(load, [load]);

  const answer = async (choice: "confirm" | "cancel") => {
    setIsBusy(true);
    setError(null);
    try {
      setTicket(await answerDraft(ticketId, choice));
    } catch (err) {
      setError((err as Error).message);
      // It may have expired, or been answered in another tab.
      await getTicket(ticketId).then(setTicket, () => undefined);
    } finally {
      setIsBusy(false);
    }
  };

  return (
    <section aria-label={`Ticket ${ticketId}`} className="mt-2 rounded-lg border border-gray-200 bg-gray-50 p-3">
      {ticket ? (
        <>
          <p className="text-xs text-gray-600">{ticket.ticket_id}</p>
          <p className="mt-0.5 font-medium text-gray-900 [overflow-wrap:anywhere]">{ticket.title}</p>
          <p className="mt-1 whitespace-pre-wrap text-gray-700 [overflow-wrap:anywhere]">{ticket.description}</p>
          {ticket.status === "draft" && (
            <div className="mt-3 flex gap-2">
              <button
                type="button"
                disabled={isBusy}
                onClick={() => void answer("confirm")}
                className={`${BUTTON} bg-blue-600 text-white hover:bg-blue-700`}
              >
                Confirm
              </button>
              <button type="button" disabled={isBusy} onClick={() => void answer("cancel")} className={SECONDARY}>
                Cancel
              </button>
            </div>
          )}
        </>
      ) : (
        !error && <p className="text-xs text-gray-600">Loading the ticket…</p>
      )}
      <p role="status" className={ticket && ticket.status !== "draft" ? "mt-2 text-xs font-medium text-gray-700" : ""}>
        {ticket && ticket.status !== "draft" && STATUS_TEXT[ticket.status]}
      </p>
      {error && (
        <p role="alert" className="mt-2 text-xs text-red-600">
          {error}
        </p>
      )}
      {error && !ticket && (
        <button type="button" onClick={load} className={`mt-2 ${SECONDARY}`}>
          Try again
        </button>
      )}
    </section>
  );
}
