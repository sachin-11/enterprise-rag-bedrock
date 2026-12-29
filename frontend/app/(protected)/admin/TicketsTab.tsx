"use client";

import { useState } from "react";
import { useToast } from "../../components/Toasts";
import { formatDate } from "../../lib/format";
import { listOrgTickets, resolveTicket, type Ticket } from "../../lib/tickets";
import { Empty, LIST, Loaded, Section, SMALL_BUTTON, useResource } from "./ui";

export function TicketsTab() {
  const resource = useResource(listOrgTickets);

  return (
    <Section title="Tickets" description="Support tickets your team created from chat. Open ones come first; up to 100 are shown.">
      <Loaded resource={resource}>
        {({ enabled, tickets }) =>
          !enabled ? (
            <Empty>Tickets aren&apos;t turned on for this app.</Empty>
          ) : tickets.length === 0 ? (
            <Empty>No tickets yet. Anyone can create one by asking in chat.</Empty>
          ) : (
            <ul className={LIST}>
              {tickets.map((ticket) => (
                <TicketItem
                  key={ticket.ticket_id}
                  ticket={ticket}
                  onChange={(updated) =>
                    resource.setData((previous) => ({
                      ...previous,
                      tickets: previous.tickets.map((t) => (t.ticket_id === updated.ticket_id ? updated : t)),
                    }))
                  }
                />
              ))}
            </ul>
          )
        }
      </Loaded>
    </Section>
  );
}

function TicketItem({ ticket, onChange }: { ticket: Ticket; onChange: (ticket: Ticket) => void }) {
  const showToast = useToast();
  const [isBusy, setIsBusy] = useState(false);

  const resolve = async () => {
    setIsBusy(true);
    try {
      onChange(await resolveTicket(ticket.ticket_id));
      showToast(`${ticket.ticket_id} is resolved.`);
    } catch (error) {
      showToast((error as Error).message, "error");
    } finally {
      setIsBusy(false);
    }
  };

  return (
    <li className="flex items-start justify-between gap-4 px-4 py-3">
      <div className="min-w-0">
        <p className="text-sm font-medium text-gray-900 [overflow-wrap:anywhere]">{ticket.title}</p>
        <p className="mt-1 whitespace-pre-wrap text-sm text-gray-700 [overflow-wrap:anywhere]">{ticket.description}</p>
        <p className="mt-1 text-xs text-gray-600">
          {ticket.ticket_id} · {ticket.user_email} · {formatDate(ticket.created_at)}
        </p>
      </div>
      {ticket.status === "open" ? (
        <button type="button" disabled={isBusy} onClick={() => void resolve()} className={`shrink-0 ${SMALL_BUTTON}`}>
          Mark as resolved
        </button>
      ) : (
        <span className="shrink-0 text-xs font-medium text-green-700">Resolved</span>
      )}
    </li>
  );
}
