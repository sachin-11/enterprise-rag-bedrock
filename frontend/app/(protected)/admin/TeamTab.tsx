"use client";

import { useState, type FormEvent, type ReactNode } from "react";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { useToast } from "../../components/Toasts";
import { useAuth } from "../../context/AuthProvider";
import {
  cancelInvite,
  demoteFromAdmin,
  generateInvite,
  getAuditLog,
  getOrgMembers,
  getPendingInvites,
  promoteToAdmin,
  suspendUser,
  unsuspendUser,
  type InviteResult,
  type OrgMember,
  type PendingInvite,
} from "../../lib/admin";
import { formatDate } from "../../lib/format";
import {
  Empty,
  formatCost,
  formatSeconds,
  INPUT,
  LIST,
  Loaded,
  PRIMARY_BUTTON,
  Section,
  SMALL_BUTTON,
  useResource,
} from "./ui";
import { GroupsSection } from "./GroupsSection";

const USAGE_DAYS = 7;
const LOG_DAYS = 30;
const loadMembers = () => getOrgMembers(USAGE_DAYS);
const loadLog = () => getAuditLog(LOG_DAYS);

const ACTION_LABELS: Record<string, string> = {
  document_uploaded: "uploaded a document",
  document_replaced: "uploaded a new version of a document",
  document_deleted: "deleted a document",
  document_shared: "changed who can see a document",
  user_suspended: "suspended a member",
  user_unsuspended: "reactivated a member",
  user_promoted: "made a member an admin",
  user_demoted: "removed a member's admin access",
  invite_generated: "invited someone",
  invite_cancelled: "cancelled an invite",
  ticket_created: "created a ticket",
  api_token_created: "created an AI tool token",
  api_token_deleted: "deleted an AI tool token",
  ticket_resolved: "resolved a ticket",
  group_created: "created a group",
  group_updated: "changed a group",
  group_deleted: "deleted a group",
  drive_connected: "connected a Google Drive folder",
  drive_disconnected: "disconnected a Google Drive folder",
  drive_synced: "updated documents from a folder",
  eval_case_saved: "saved a test case from feedback",
  eval_case_deleted: "deleted a test case from feedback",
  copilot_retry: "retried a failed question with the assistant",
  copilot_notified: "had the assistant send an email",
  auto_retry_succeeded: "retried a failed question, and it worked",
  auto_retry_exhausted: "retried a failed question, but it still fails",
  auto_investigation_skipped: "skipped a retry because another ran recently",
  quality_alert: "found that answer quality had dropped",
};

export function TeamTab() {
  const members = useResource(loadMembers);
  const invites = useResource(getPendingInvites);
  const log = useResource(loadLog);
  const showToast = useToast();

  return (
    <>
      <InviteSection onChange={invites.reload}>
        {(forgetInvite) => (
          <Loaded resource={invites}>
            {(rows) =>
              rows.length === 0 ? (
                <p className="text-sm text-gray-600">No open invites.</p>
              ) : (
                <ul className="divide-y divide-gray-100">
                  {rows.map((invite) => (
                    <InviteItem
                      key={invite.invite_id}
                      invite={invite}
                      onCancelled={() => {
                        invites.setData((prev) => prev.filter((row) => row.invite_id !== invite.invite_id));
                        forgetInvite(invite.email);
                        showToast(`The invite for ${invite.email} was cancelled.`);
                      }}
                    />
                  ))}
                </ul>
              )
            }
          </Loaded>
        )}
      </InviteSection>

      <Section title="Members" description={`Usage is from the last ${USAGE_DAYS} days.`}>
        <Loaded resource={members}>
          {(rows) => (
            <ul className={LIST}>
              {rows.map((member) => (
                <MemberItem
                  key={member.sub}
                  member={member}
                  onChanged={(change) => {
                    members.setData((prev) => prev.map((m) => (m.sub === member.sub ? { ...m, ...change } : m)));
                    log.reload();
                  }}
                />
              ))}
            </ul>
          )}
        </Loaded>
      </Section>

      <GroupsSection members={members.data} onChanged={log.reload} />

      <Section title="Activity" description={`Admin actions and automatic ones from the last ${LOG_DAYS} days.`}>
        <Loaded resource={log}>
          {(events) =>
            events.length === 0 ? (
              <Empty>No activity in the last {LOG_DAYS} days.</Empty>
            ) : (
              <ul className={LIST}>
                {events.map((event, index) => (
                  <li key={`${event.created_at}-${index}`} className="px-4 py-2.5">
                    <p className="text-sm text-gray-900 [overflow-wrap:anywhere]">
                      <span className="font-medium">{event.actor_email}</span>{" "}
                      {ACTION_LABELS[event.action] ?? event.action.replaceAll("_", " ")}
                      {event.target && <span className="text-gray-600">: {event.target}</span>}
                    </p>
                    <p className="mt-0.5 text-xs text-gray-600 [overflow-wrap:anywhere]">
                      {formatDate(event.created_at)}
                      {event.details && ` · ${event.details}`}
                    </p>
                  </li>
                ))}
              </ul>
            )
          }
        </Loaded>
      </Section>
    </>
  );
}

interface InviteSectionProps {
  onChange: () => void;
  /** The open invites. Call the argument when an invite is cancelled, so its link isn't left on screen. */
  children: (forgetInvite: (email: string) => void) => ReactNode;
}

function InviteSection({ onChange, children }: InviteSectionProps) {
  const { user } = useAuth();
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState<(InviteResult & { email: string }) | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isSending, setIsSending] = useState(false);
  const [isCopied, setIsCopied] = useState(false);

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setSent(null);
    setIsCopied(false);
    setIsSending(true);
    try {
      const result = await generateInvite(email.trim());
      setSent({ ...result, email: email.trim() });
      setEmail("");
      onChange();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setIsSending(false);
    }
  };

  const copy = async () => {
    if (!sent) return;
    try {
      await navigator.clipboard.writeText(sent.invite_url);
      setIsCopied(true);
    } catch {
      // Not allowed by the browser. The link is still on screen to select.
    }
  };

  return (
    <Section
      title="Invite a teammate"
      description={`They get a link to join ${user?.tenant_id} as a member. It works for 7 days. They see no documents until you share some.`}
    >
      <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
        <form onSubmit={(event) => void handleSubmit(event)} className="flex items-center gap-2">
          <input
            type="email"
            required
            aria-label="Teammate's email"
            placeholder="teammate@example.com"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            className={INPUT}
          />
          <button type="submit" disabled={isSending} className={PRIMARY_BUTTON}>
            {isSending ? "Sending…" : "Send invite"}
          </button>
        </form>
        {error && (
          <p role="alert" className="mt-2 text-sm text-red-700">
            {error}
          </p>
        )}

        {sent && (
          <div
            role="status"
            className={`mt-3 rounded-md border p-3 text-sm ${
              sent.email_sent ? "border-green-200 bg-green-50 text-green-900" : "border-amber-200 bg-amber-50 text-amber-900"
            }`}
          >
            <p className="font-medium [overflow-wrap:anywhere]">
              {sent.email_sent ? `Invite sent to ${sent.email}` : `The invite for ${sent.email} is ready, but the email couldn't be sent`}
            </p>
            <p className="mt-0.5">{sent.email_sent ? "You can also share this link:" : "Send them this link yourself:"}</p>
            <div className="mt-2 flex items-center gap-2">
              <input
                readOnly
                aria-label="Invite link"
                value={sent.invite_url}
                onFocus={(event) => event.target.select()}
                className={INPUT}
              />
              <button type="button" onClick={() => void copy()} className={SMALL_BUTTON}>
                {isCopied ? "Copied" : "Copy"}
              </button>
            </div>
          </div>
        )}

        <h3 className="mb-1 mt-4 border-t border-gray-100 pt-3 text-sm font-medium text-gray-900">Open invites</h3>
        {children((cancelledEmail) =>
          setSent((prev) => (prev?.email.toLowerCase() === cancelledEmail.toLowerCase() ? null : prev)),
        )}
      </div>
    </Section>
  );
}

function InviteItem({ invite, onCancelled }: { invite: PendingInvite; onCancelled: () => void }) {
  const [isCancelling, setIsCancelling] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const cancel = async () => {
    setIsCancelling(true);
    setError(null);
    try {
      await cancelInvite(invite.invite_id);
      onCancelled();
    } catch (err) {
      setError((err as Error).message);
      setIsCancelling(false);
    }
  };

  return (
    <li className="py-2 text-sm">
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="truncate text-gray-900">{invite.email}</p>
          <p className="text-xs text-gray-600">
            Expires {new Date(invite.expires_at).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}
          </p>
        </div>
        <button
          type="button"
          onClick={() => void cancel()}
          disabled={isCancelling}
          aria-label={`Cancel invite for ${invite.email}`}
          className={SMALL_BUTTON}
        >
          {isCancelling ? "Cancelling…" : "Cancel"}
        </button>
      </div>
      {error && (
        <p role="alert" className="mt-1 text-xs text-red-700">
          {error}
        </p>
      )}
    </li>
  );
}

interface MemberAction {
  title: string;
  text: string;
  confirmLabel: string;
  busyLabel: string;
  isDestructive: boolean;
  /** Shown when it worked. */
  done: string;
  run: () => Promise<void>;
  change: Partial<OrgMember>;
}

function memberActions(member: OrgMember): { admin: MemberAction; access: MemberAction } {
  const { sub, email } = member;
  return {
    admin: member.is_admin
      ? {
          title: "Remove admin access?",
          text: `${email} will no longer manage documents, members or this page.`,
          confirmLabel: "Remove admin",
          busyLabel: "Removing…",
          isDestructive: true,
          done: `${email} is no longer an admin.`,
          run: () => demoteFromAdmin(sub),
          change: { is_admin: false },
        }
      : {
          title: "Make this member an admin?",
          text: `${email} will see every document in the workspace and can manage documents and members.`,
          confirmLabel: "Make admin",
          busyLabel: "Saving…",
          isDestructive: false,
          done: `${email} is now an admin.`,
          run: () => promoteToAdmin(sub),
          change: { is_admin: true },
        },
    access: member.enabled
      ? {
          title: "Suspend this member?",
          text: `${email} won't be able to log in until you reactivate them.`,
          confirmLabel: "Suspend",
          busyLabel: "Suspending…",
          isDestructive: true,
          done: `${email} is suspended.`,
          run: () => suspendUser(sub),
          change: { enabled: false },
        }
      : {
          title: "Reactivate this member?",
          text: `${email} will be able to log in again.`,
          confirmLabel: "Reactivate",
          busyLabel: "Reactivating…",
          isDestructive: false,
          done: `${email} can log in again.`,
          run: () => unsuspendUser(sub),
          change: { enabled: true },
        },
  };
}

const BADGE = "shrink-0 rounded-full px-2 py-0.5 text-xs font-medium";

function MemberItem({ member, onChanged }: { member: OrgMember; onChanged: (change: Partial<OrgMember>) => void }) {
  const [confirming, setConfirming] = useState<MemberAction | null>(null);
  const actions = memberActions(member);
  const showToast = useToast();

  return (
    <li className="flex flex-col gap-3 px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2">
          <p title={member.email} className="min-w-0 truncate text-sm font-medium text-gray-900">
            {member.email}
          </p>
          {member.is_self && <span className={`${BADGE} bg-gray-100 text-gray-700`}>You</span>}
          {member.is_admin && <span className={`${BADGE} bg-blue-100 text-blue-800`}>Admin</span>}
          {!member.enabled && <span className={`${BADGE} bg-red-100 text-red-800`}>Suspended</span>}
        </div>
        <p className="mt-0.5 text-xs text-gray-600">
          {member.query_count === null
            ? "Usage isn't available right now"
            : `${member.query_count.toLocaleString()} questions · ${formatCost(member.total_cost)}${
                member.avg_latency_s === null ? "" : ` · ${formatSeconds(member.avg_latency_s)} average`
              }`}
        </p>
      </div>

      {!member.is_self && (
        <div className="flex shrink-0 gap-2">
          {[actions.admin, actions.access].map((action) => (
            <button
              key={action.confirmLabel}
              type="button"
              onClick={() => setConfirming(action)}
              aria-label={`${action.confirmLabel}: ${member.email}`}
              className={SMALL_BUTTON}
            >
              {action.confirmLabel}
            </button>
          ))}
        </div>
      )}

      {confirming && (
        <ConfirmDialog
          title={confirming.title}
          confirmLabel={confirming.confirmLabel}
          busyLabel={confirming.busyLabel}
          isDestructive={confirming.isDestructive}
          onConfirm={async () => {
            await confirming.run();
            onChanged(confirming.change);
            showToast(confirming.done);
          }}
          onClose={() => setConfirming(null)}
        >
          {confirming.text}
        </ConfirmDialog>
      )}
    </li>
  );
}
