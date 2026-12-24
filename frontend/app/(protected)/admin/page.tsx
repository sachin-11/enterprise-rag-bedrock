"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { EvalReports } from "../../components/EvalReports";
import MarkdownContent from "../../components/MarkdownContent";
import { useAuth } from "../../context/AuthProvider";
import {
  cancelInvite,
  demoteFromAdmin,
  generateInvite,
  getAuditLog,
  getEvalResults,
  getFeedbackTrend,
  getKnowledgeGaps,
  getLiveQuality,
  getOrgMembers,
  getOrgStats,
  getPendingInvites,
  getRecentErrors,
  getWatchdogStats,
  promoteToAdmin,
  retryFailedRun,
  runCopilot,
  suspendUser,
  unsuspendUser,
  type AuditEventRow,
  type CopilotAction,
  type CopilotMessage,
  type CopilotToolCall,
  type ErrorRow,
  type EvalResult,
  type FeedbackTrendPoint,
  type InviteResult,
  type KnowledgeGapRow,
  type LiveQuality,
  type OrgMember,
  type OrgStats,
  type PendingInvite,
  type RetryResult,
  type WatchdogStats,
} from "../../lib/admin";

const DAYS = 7;
// Knowledge gaps benefit from a longer lookback than the rest of the
// dashboard — a rare-but-important missing-doc question might not repeat
// within just the last week.
const KNOWLEDGE_GAPS_DAYS = 30;
const AUDIT_LOG_DAYS = 30;

const AUDIT_ACTION_LABELS: Record<string, string> = {
  document_uploaded: "uploaded a document",
  document_deleted: "deleted a document",
  document_shared: "updated document sharing",
  user_suspended: "suspended a member",
  user_unsuspended: "unsuspended a member",
  user_promoted: "promoted a member to admin",
  user_demoted: "removed a member's admin access",
  invite_generated: "generated an invite",
  invite_cancelled: "cancelled an invite",
  copilot_retry: "co-pilot retried a failed query",
  copilot_notified: "co-pilot sent a notification email",
  auto_retry_succeeded: "auto-watchdog retried a failed query and it now succeeds",
  auto_retry_exhausted: "auto-watchdog retried a failed query, still failing, notified admins",
  auto_investigation_skipped: "auto-watchdog skipped (another investigation ran recently)",
  quality_alert: "found that live answer quality had dropped",
};

type MemberRowState = "idle" | "working" | "error";
type RetryRowState = "idle" | "retrying" | "succeeded" | "failed";

interface CopilotDisplayMessage extends CopilotMessage {
  toolCalls?: CopilotToolCall[];
  actionsTaken?: CopilotAction[];
}

// Guards against a field the frontend expects being absent from the
// response — e.g. the backend and frontend deploy independently (Railway +
// Vercel here), so there's a window where an older backend hasn't shipped a
// field a newer frontend already reads. Rendering "—" beats crashing the
// whole page on a bare `undefined.toFixed()`.
function formatCost(value: number | null | undefined): string {
  if (typeof value !== "number" || Number.isNaN(value)) return "—";
  return `$${value.toFixed(value < 1 ? 4 : 2)}`;
}

function formatSeconds(value: number | null | undefined): string {
  if (typeof value !== "number" || Number.isNaN(value)) return "—";
  return `${value.toFixed(2)}s`;
}

function formatPercent(value: number | null | undefined): string {
  if (typeof value !== "number" || Number.isNaN(value)) return "—";
  return `${(value * 100).toFixed(0)}%`;
}

function formatScore(value: number | null | undefined): string {
  if (typeof value !== "number" || Number.isNaN(value)) return "—";
  return value.toFixed(2);
}

function LiveCheck({ label, passed }: { label: string; passed: boolean | null }) {
  const color = passed === null ? "text-gray-400" : passed ? "text-green-700" : "text-red-600";
  return (
    <span className={color}>
      {label}: {passed === null ? "not scored" : passed ? "Yes" : "No"}
    </span>
  );
}

// Below this, a ragas score reads as a real quality problem rather than
// ordinary judge-LLM noise — colors the eval table's cells so a regression
// is visible at a glance instead of requiring someone to read every number.
const EVAL_SCORE_WARN_THRESHOLD = 0.5;

function evalScoreClass(value: number | null): string {
  return value !== null && value < EVAL_SCORE_WARN_THRESHOLD ? "font-medium text-red-600" : "text-gray-700";
}

// A week-over-week drop this large is the "satisfaction dropped 20%"
// scenario, not normal week-to-week noise in a small feedback sample.
const FEEDBACK_DROP_WARN_THRESHOLD = 0.15;

export default function AdminPage() {
  const { user } = useAuth();
  const router = useRouter();

  const [stats, setStats] = useState<OrgStats | null>(null);
  const [errors, setErrors] = useState<ErrorRow[] | null>(null);
  const [members, setMembers] = useState<OrgMember[] | null>(null);
  const [knowledgeGaps, setKnowledgeGaps] = useState<KnowledgeGapRow[] | null>(null);
  const [auditLog, setAuditLog] = useState<AuditEventRow[] | null>(null);
  const [watchdogStats, setWatchdogStats] = useState<WatchdogStats | null>(null);
  const [evalResult, setEvalResult] = useState<EvalResult | null>(null);
  const [feedbackTrend, setFeedbackTrend] = useState<FeedbackTrendPoint[] | null>(null);
  const [liveQuality, setLiveQuality] = useState<LiveQuality | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [memberRowStates, setMemberRowStates] = useState<Record<string, MemberRowState>>({});
  const [memberRowErrors, setMemberRowErrors] = useState<Record<string, string>>({});
  const [retryRowStates, setRetryRowStates] = useState<Record<string, RetryRowState>>({});
  const [retryResults, setRetryResults] = useState<Record<string, RetryResult>>({});

  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteResult, setInviteResult] = useState<InviteResult | null>(null);
  const [inviteError, setInviteError] = useState<string | null>(null);
  const [isSendingInvite, setIsSendingInvite] = useState(false);
  const [inviteCopied, setInviteCopied] = useState(false);
  const [pendingInvites, setPendingInvites] = useState<PendingInvite[]>([]);
  const [cancellingInviteId, setCancellingInviteId] = useState<string | null>(null);

  const [copilotMessages, setCopilotMessages] = useState<CopilotDisplayMessage[]>([]);
  const [copilotInput, setCopilotInput] = useState("");
  const [isCopilotLoading, setIsCopilotLoading] = useState(false);
  const [copilotError, setCopilotError] = useState<string | null>(null);

  useEffect(() => {
    if (user && !user.is_admin) router.replace("/chat");
  }, [user, router]);

  const load = useCallback(() => {
    setLoadError(null);
    // allSettled, not all: one panel's endpoint being unavailable (e.g. a
    // backend deploy that's lagging behind the frontend) must not blank out
    // every other panel that loaded fine — each setter below runs
    // independently of whether its sibling calls succeeded.
    Promise.allSettled([
      getOrgStats(DAYS),
      getRecentErrors(20),
      getOrgMembers(DAYS),
      getKnowledgeGaps(KNOWLEDGE_GAPS_DAYS),
      getAuditLog(AUDIT_LOG_DAYS),
      getWatchdogStats(AUDIT_LOG_DAYS),
      getEvalResults(),
      getFeedbackTrend(),
      getLiveQuality(DAYS),
      getPendingInvites(),
    ]).then(([statsR, errorsR, membersR, gapsR, auditR, watchdogR, evalR, feedbackTrendR, liveR, invitesR]) => {
      if (statsR.status === "fulfilled") setStats(statsR.value);
      if (errorsR.status === "fulfilled") setErrors(errorsR.value);
      if (membersR.status === "fulfilled") setMembers(membersR.value);
      if (gapsR.status === "fulfilled") setKnowledgeGaps(gapsR.value);
      if (auditR.status === "fulfilled") setAuditLog(auditR.value);
      if (watchdogR.status === "fulfilled") setWatchdogStats(watchdogR.value);
      if (evalR.status === "fulfilled") setEvalResult(evalR.value);
      if (feedbackTrendR.status === "fulfilled") setFeedbackTrend(feedbackTrendR.value);
      if (liveR.status === "fulfilled") setLiveQuality(liveR.value);
      if (invitesR.status === "fulfilled") setPendingInvites(invitesR.value);

      const failures = [
        statsR,
        errorsR,
        membersR,
        gapsR,
        auditR,
        watchdogR,
        evalR,
        feedbackTrendR,
        liveR,
        invitesR,
      ].filter((result): result is PromiseRejectedResult => result.status === "rejected");
      if (failures.length > 0) {
        setLoadError(failures.map((failure) => (failure.reason as Error).message).join(" · "));
      }
    });
  }, []);

  useEffect(() => {
    if (user?.is_admin) load();
  }, [user, load]);

  const handleSuspendToggle = (member: OrgMember) => {
    setMemberRowStates((prev) => ({ ...prev, [member.sub]: "working" }));
    setMemberRowErrors((prev) => {
      const next = { ...prev };
      delete next[member.sub];
      return next;
    });

    const action = member.enabled ? suspendUser : unsuspendUser;
    action(member.sub)
      .then(() => {
        setMembers((prev) =>
          prev ? prev.map((m) => (m.sub === member.sub ? { ...m, enabled: !m.enabled } : m)) : prev,
        );
        setMemberRowStates((prev) => ({ ...prev, [member.sub]: "idle" }));
      })
      .catch((error: Error) => {
        setMemberRowStates((prev) => ({ ...prev, [member.sub]: "error" }));
        setMemberRowErrors((prev) => ({ ...prev, [member.sub]: error.message }));
      });
  };

  const handleAdminToggle = (member: OrgMember) => {
    setMemberRowStates((prev) => ({ ...prev, [member.sub]: "working" }));
    setMemberRowErrors((prev) => {
      const next = { ...prev };
      delete next[member.sub];
      return next;
    });

    const action = member.is_admin ? demoteFromAdmin : promoteToAdmin;
    action(member.sub)
      .then(() => {
        setMembers((prev) =>
          prev ? prev.map((m) => (m.sub === member.sub ? { ...m, is_admin: !m.is_admin } : m)) : prev,
        );
        setMemberRowStates((prev) => ({ ...prev, [member.sub]: "idle" }));
      })
      .catch((error: Error) => {
        setMemberRowStates((prev) => ({ ...prev, [member.sub]: "error" }));
        setMemberRowErrors((prev) => ({ ...prev, [member.sub]: error.message }));
      });
  };

  const handleRetry = (runId: string) => {
    setRetryRowStates((prev) => ({ ...prev, [runId]: "retrying" }));
    retryFailedRun(runId)
      .then((result) => {
        setRetryResults((prev) => ({ ...prev, [runId]: result }));
        setRetryRowStates((prev) => ({ ...prev, [runId]: result.succeeded ? "succeeded" : "failed" }));
      })
      .catch((error: Error) => {
        setRetryResults((prev) => ({ ...prev, [runId]: { succeeded: false, error: error.message, answer_preview: null } }));
        setRetryRowStates((prev) => ({ ...prev, [runId]: "failed" }));
      });
  };

  const handleSendInvite = (event: React.FormEvent) => {
    event.preventDefault();
    setInviteError(null);
    setIsSendingInvite(true);
    generateInvite(inviteEmail)
      .then((result) => {
        setInviteResult(result);
        setIsSendingInvite(false);
        // The invite was created either way, so a failed refresh only leaves the list stale.
        getPendingInvites().then(setPendingInvites).catch(() => {});
      })
      .catch((error: Error) => {
        setInviteError(error.message);
        setIsSendingInvite(false);
      });
  };

  const handleCopyInvite = () => {
    if (!inviteResult) return;
    navigator.clipboard
      .writeText(inviteResult.invite_url)
      .then(() => {
        setInviteCopied(true);
        setTimeout(() => setInviteCopied(false), 2000);
      })
      .catch(() => {
        // Clipboard write can fail (e.g. no permission) — the link is still
        // visible and selectable in the input, so this isn't fatal.
      });
  };

  const handleCancelInvite = (invite: PendingInvite) => {
    setInviteError(null);
    setCancellingInviteId(invite.invite_id);
    cancelInvite(invite.invite_id)
      .then(() => {
        setPendingInvites((prev) => prev.filter((row) => row.invite_id !== invite.invite_id));
        // Don't leave a link on screen that no longer works.
        if (invite.email === inviteEmail.trim().toLowerCase()) setInviteResult(null);
      })
      .catch((error: Error) => setInviteError(error.message))
      .finally(() => setCancellingInviteId(null));
  };

  const resetInvite = () => {
    setInviteResult(null);
    setInviteError(null);
  };

  const handleCopilotSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    const question = copilotInput.trim();
    if (!question || isCopilotLoading) return;

    const history: CopilotMessage[] = copilotMessages.map(({ role, content }) => ({ role, content }));
    setCopilotMessages((prev) => [...prev, { role: "user", content: question }]);
    setCopilotInput("");
    setCopilotError(null);
    setIsCopilotLoading(true);

    runCopilot(question, history)
      .then((result) => {
        setCopilotMessages((prev) => [
          ...prev,
          { role: "assistant", content: result.answer, toolCalls: result.tool_calls, actionsTaken: result.actions_taken },
        ]);
        setIsCopilotLoading(false);
      })
      .catch((error: Error) => {
        setCopilotError(error.message);
        setIsCopilotLoading(false);
      });
  };

  if (!user?.is_admin) return null;

  return (
    <main className="min-h-0 flex-1 overflow-y-auto px-6 py-10">
      <div className="mx-auto w-full max-w-5xl">
        <h1 className="mb-1 text-xl font-semibold text-gray-900">Admin dashboard</h1>
        <p className="mb-6 text-sm text-gray-500">
          Cost, latency, and error diagnostics for <span className="font-medium text-gray-700">{user.tenant_id}</span> — last {DAYS} days.
        </p>

        {loadError && (
          <div className="mb-6 rounded-lg border border-red-200 bg-red-50 p-4">
            <p className="text-sm font-medium text-red-800">Some dashboard panels failed to load</p>
            <p className="mt-1 text-sm text-red-600">{loadError}</p>
            <button
              onClick={load}
              className="mt-3 rounded-md bg-red-600 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-red-700"
            >
              Retry
            </button>
          </div>
        )}

        {/* Invite teammate */}
        <section className="mb-8 rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
          <h2 className="mb-1 text-sm font-semibold text-gray-900">Invite a teammate</h2>
          <p className="mb-3 text-xs text-gray-500">
            Enter their email — we&apos;ll send them a link to join{" "}
            <span className="font-medium text-gray-700">{user.tenant_id}</span> as a member (valid 7 days). They
            won&apos;t see any document until you share it with them.
          </p>

          {!inviteResult && (
            <form onSubmit={handleSendInvite} className="flex items-center gap-2">
              <input
                type="email"
                required
                placeholder="teammate@example.com"
                value={inviteEmail}
                onChange={(event) => setInviteEmail(event.target.value)}
                className="flex-1 rounded-md border border-gray-300 px-3 py-2 text-xs text-gray-900 shadow-sm focus:border-blue-500 focus:outline-none focus:ring-1 focus:ring-blue-500"
              />
              <button
                type="submit"
                disabled={isSendingInvite}
                className="shrink-0 rounded-md bg-gradient-to-br from-blue-600 to-indigo-600 px-4 py-2 text-xs font-medium text-white shadow-sm transition-all hover:shadow-md disabled:opacity-60"
              >
                {isSendingInvite ? "Sending…" : "Send invite"}
              </button>
            </form>
          )}

          {inviteResult?.email_sent && (
            <div className="rounded-md border border-green-200 bg-green-50 p-3">
              <p className="text-xs font-medium text-green-800">Invite sent to {inviteEmail}</p>
              <div className="mt-2 flex items-center gap-2">
                <input
                  readOnly
                  value={inviteResult.invite_url}
                  onFocus={(event) => event.target.select()}
                  className="flex-1 rounded-md border border-green-300 bg-white px-3 py-2 text-xs text-gray-700"
                />
                <button
                  onClick={handleCopyInvite}
                  className="shrink-0 rounded-md border border-green-300 bg-white px-3 py-2 text-xs font-medium text-green-700 transition-colors hover:bg-green-50"
                >
                  {inviteCopied ? "Copied!" : "Copy"}
                </button>
              </div>
              <button onClick={resetInvite} className="mt-2 text-xs font-medium text-blue-600 hover:underline">
                Invite someone else
              </button>
            </div>
          )}

          {inviteResult && !inviteResult.email_sent && (
            <div className="rounded-md border border-amber-200 bg-amber-50 p-3">
              <p className="text-xs font-medium text-amber-800">Couldn&apos;t email this automatically</p>
              <p className="mt-1 text-xs text-amber-700">{inviteResult.email_error}</p>
              <p className="mt-2 text-xs text-amber-600">Copy this link and send it yourself instead:</p>
              <div className="mt-2 flex items-center gap-2">
                <input
                  readOnly
                  value={inviteResult.invite_url}
                  onFocus={(event) => event.target.select()}
                  className="flex-1 rounded-md border border-amber-300 bg-white px-3 py-2 text-xs text-gray-700"
                />
                <button
                  onClick={handleCopyInvite}
                  className="shrink-0 rounded-md border border-amber-300 bg-white px-3 py-2 text-xs font-medium text-amber-700 transition-colors hover:bg-amber-50"
                >
                  {inviteCopied ? "Copied!" : "Copy"}
                </button>
              </div>
              <button onClick={resetInvite} className="mt-2 text-xs font-medium text-blue-600 hover:underline">
                Try again
              </button>
            </div>
          )}

          {inviteError && <p className="mt-2 text-xs text-red-600">{inviteError}</p>}

          {pendingInvites.length > 0 && (
            <div className="mt-4 border-t border-gray-100 pt-3">
              <p className="text-xs font-medium text-gray-700">Open invites</p>
              <ul className="divide-y divide-gray-100">
                {pendingInvites.map((invite) => (
                  <li key={invite.invite_id} className="flex items-center justify-between gap-3 py-2 text-xs">
                    <span className="min-w-0 truncate text-gray-900">{invite.email}</span>
                    <span className="flex shrink-0 items-center gap-3 text-gray-500">
                      Expires {new Date(invite.expires_at).toLocaleDateString()}
                      <button
                        onClick={() => handleCancelInvite(invite)}
                        disabled={cancellingInviteId === invite.invite_id}
                        className="font-medium text-red-600 hover:underline disabled:opacity-50"
                      >
                        {cancellingInviteId === invite.invite_id ? "Cancelling…" : "Cancel"}
                      </button>
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </section>

        {/* Admin co-pilot */}
        <section className="mb-8 rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
          <h2 className="mb-1 text-sm font-semibold text-gray-900">Ask the co-pilot</h2>
          <p className="mb-3 text-xs text-gray-500">
            Ask about errors, knowledge gaps, or usage — it can pull the same data as the panels below, retry a
            specific failing query, and email you if it finds something worth flagging. This conversation isn&apos;t
            saved; it resets on reload.
          </p>

          {copilotMessages.length > 0 && (
            <div className="mb-3 max-h-96 space-y-3 overflow-y-auto rounded-md border border-gray-100 bg-gray-50 p-3">
              {copilotMessages.map((message, index) => (
                <div key={index} className={message.role === "user" ? "text-right" : "text-left"}>
                  <div
                    className={
                      message.role === "user"
                        ? "inline-block max-w-[85%] rounded-lg bg-blue-600 px-3 py-2 text-left text-xs text-white"
                        : "inline-block max-w-[85%] rounded-lg border border-gray-200 bg-white px-3 py-2 text-xs text-gray-800"
                    }
                  >
                    <p className="whitespace-pre-wrap">{message.content}</p>
                  </div>
                  {message.role === "assistant" && (message.toolCalls?.length || message.actionsTaken?.length) ? (
                    <div className="mt-1 space-y-1 text-left">
                      {message.toolCalls && message.toolCalls.length > 0 && (
                        <p className="text-[11px] text-gray-400">
                          Checked: {message.toolCalls.map((t) => t.tool_name).join(", ")}
                        </p>
                      )}
                      {message.actionsTaken?.map((action, actionIndex) => (
                        <p
                          key={actionIndex}
                          className={
                            action.action_type === "email"
                              ? "text-[11px] font-medium text-amber-700"
                              : "text-[11px] font-medium text-blue-700"
                          }
                        >
                          {action.action_type === "email" ? "Sent email" : "Retried query"}: {action.summary}
                        </p>
                      ))}
                    </div>
                  ) : null}
                </div>
              ))}
              {isCopilotLoading && (
                <div className="flex items-center gap-1.5 text-xs text-gray-500">
                  <span className="h-3 w-3 animate-spin rounded-full border-2 border-gray-300 border-t-gray-600" />
                  Investigating…
                </div>
              )}
            </div>
          )}

          <form onSubmit={handleCopilotSubmit} className="flex items-center gap-2">
            <input
              type="text"
              placeholder="e.g. why did our error rate spike this week?"
              value={copilotInput}
              onChange={(event) => setCopilotInput(event.target.value)}
              disabled={isCopilotLoading}
              className="flex-1 rounded-md border border-gray-300 px-3 py-2 text-xs text-gray-900 shadow-sm focus:border-blue-500 focus:outline-none focus:ring-1 focus:ring-blue-500 disabled:opacity-60"
            />
            <button
              type="submit"
              disabled={isCopilotLoading || !copilotInput.trim()}
              className="shrink-0 rounded-md bg-gradient-to-br from-blue-600 to-indigo-600 px-4 py-2 text-xs font-medium text-white shadow-sm transition-all hover:shadow-md disabled:opacity-60"
            >
              Ask
            </button>
          </form>
          {copilotError && <p className="mt-2 text-xs text-red-600">{copilotError}</p>}
        </section>

        {/* Stat cards */}
        <div className="mb-8 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
          {[
            { label: "Queries", value: stats ? stats.query_count.toLocaleString() : null },
            { label: "Total cost", value: stats ? formatCost(stats.total_cost) : null },
            {
              label: "Avg / p95 / p99 latency",
              value: stats
                ? `${formatSeconds(stats.avg_latency_s)} / ${formatSeconds(stats.p95_latency_s)} / ${formatSeconds(stats.p99_latency_s)}`
                : null,
            },
            { label: "Error rate", value: stats ? `${(stats.error_rate * 100).toFixed(1)}%` : null },
            {
              label: "Helpful",
              value: stats
                ? stats.feedback_count === 0
                  ? "No feedback yet"
                  : `${(stats.feedback_positive_rate * 100).toFixed(0)}% (${stats.feedback_count})`
                : null,
            },
            {
              label: "Cache hits",
              value: stats ? `${stats.cache_hit_count.toLocaleString()} (${(stats.cache_hit_rate * 100).toFixed(0)}%)` : null,
            },
            {
              label: "Cost saved by cache",
              value: stats ? formatCost(stats.estimated_cost_saved) : null,
            },
          ].map((card) => (
            <div key={card.label} className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
              <p className="text-xs font-medium uppercase tracking-wide text-gray-500">{card.label}</p>
              {card.value === null ? (
                <div className="mt-2 h-6 w-16 animate-pulse rounded bg-gray-100" />
              ) : (
                <p className="mt-1 text-xl font-semibold text-gray-900">{card.value}</p>
              )}
            </div>
          ))}
        </div>

        {/* Latency distribution */}
        <section className="mb-8">
          <h2 className="mb-1 text-sm font-semibold text-gray-900">Latency distribution</h2>
          <p className="mb-3 text-xs text-gray-500">
            How many queries fell into each response-time bucket — a single average or percentile can hide a slow
            tail that a distribution makes obvious.
          </p>

          {stats === null && !loadError && (
            <div className="space-y-2">
              {[0, 1, 2].map((i) => (
                <div key={i} className="h-6 animate-pulse rounded bg-gray-100" />
              ))}
            </div>
          )}

          {stats !== null && (stats.query_count === 0 || !stats.latency_histogram?.length) && (
            <div className="rounded-lg border border-dashed border-gray-300 p-6 text-center">
              <p className="text-sm text-gray-500">
                {stats.query_count === 0
                  ? `No queries in the last ${DAYS} days.`
                  : "Latency distribution isn't available yet — this needs the latest backend deployed."}
              </p>
            </div>
          )}

          {stats !== null && stats.query_count > 0 && !!stats.latency_histogram?.length && (
            <div className="space-y-2 rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
              {stats.latency_histogram.map((bucket) => (
                <div key={bucket.label} className="flex items-center gap-3">
                  <span className="w-24 shrink-0 text-xs text-gray-600">{bucket.label}</span>
                  <div className="h-4 flex-1 overflow-hidden rounded bg-gray-100">
                    <div
                      className="h-full rounded bg-blue-500"
                      style={{ width: `${Math.max(bucket.percentage * 100, bucket.count > 0 ? 2 : 0)}%` }}
                    />
                  </div>
                  <span className="w-28 shrink-0 text-right text-xs text-gray-500">
                    {bucket.count.toLocaleString()} ({(bucket.percentage * 100).toFixed(1)}%)
                  </span>
                </div>
              ))}
            </div>
          )}
        </section>

        {/* Recent errors */}
        <section className="mb-8">
          <h2 className="mb-3 text-sm font-semibold text-gray-900">Recent errors</h2>

          {errors === null && !loadError && (
            <div className="space-y-2">
              {[0, 1].map((i) => (
                <div key={i} className="h-14 animate-pulse rounded-lg border border-gray-200 bg-gray-50" />
              ))}
            </div>
          )}

          {errors !== null && errors.length === 0 && (
            <div className="rounded-lg border border-dashed border-gray-300 p-6 text-center">
              <p className="text-sm text-gray-500">No errors in the last {DAYS} days.</p>
            </div>
          )}

          {errors !== null && errors.length > 0 && (
            <ul className="divide-y divide-gray-200 rounded-lg border border-gray-200 bg-white shadow-sm">
              {errors.map((row) => {
                const rowState = retryRowStates[row.run_id] ?? "idle";
                const result = retryResults[row.run_id];
                return (
                  <li key={row.run_id} className="px-4 py-3">
                    <div className="flex items-start justify-between gap-4">
                      <div className="min-w-0">
                        <p className="truncate text-sm font-medium text-gray-900">{row.error}</p>
                        <p className="mt-0.5 text-xs text-gray-500">
                          {new Date(row.start_time).toLocaleString()} ·{" "}
                          <a
                            href={row.langsmith_url}
                            target="_blank"
                            rel="noreferrer"
                            className="text-blue-600 hover:underline"
                          >
                            View trace
                          </a>
                        </p>
                      </div>

                      <div className="flex shrink-0 items-center gap-2">
                        {rowState === "idle" && (
                          <button
                            onClick={() => handleRetry(row.run_id)}
                            className="rounded-md border border-gray-300 px-3 py-1.5 text-xs font-medium text-gray-600 transition-colors hover:bg-gray-50"
                          >
                            Retry
                          </button>
                        )}
                        {rowState === "retrying" && (
                          <span className="flex items-center gap-1.5 text-xs text-gray-500">
                            <span className="h-3 w-3 animate-spin rounded-full border-2 border-gray-300 border-t-gray-600" />
                            Retrying…
                          </span>
                        )}
                        {rowState === "succeeded" && (
                          <span className="rounded-full bg-green-50 px-2.5 py-1 text-xs font-medium text-green-700">
                            Fixed
                          </span>
                        )}
                        {rowState === "failed" && (
                          <span className="rounded-full bg-red-50 px-2.5 py-1 text-xs font-medium text-red-700">
                            Still failing
                          </span>
                        )}
                      </div>
                    </div>
                    {(rowState === "succeeded" || rowState === "failed") && result && (
                      <p className="mt-2 truncate text-xs text-gray-500">
                        {result.succeeded ? result.answer_preview : result.error}
                      </p>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </section>

        {/* Error watchdog */}
        <section className="mb-8">
          <h2 className="mb-1 text-sm font-semibold text-gray-900">Error watchdog</h2>
          <p className="mb-3 text-xs text-gray-500">
            Automatic activity from the last {AUDIT_LOG_DAYS} days — every time a real user&apos;s query failed, it
            retried up to 3 times before giving up and emailing the admins. Individual events are in the audit log
            below.
          </p>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            {[
              { label: "Investigations", value: watchdogStats ? watchdogStats.total_investigations.toLocaleString() : null },
              {
                label: "Success rate",
                value: watchdogStats
                  ? watchdogStats.total_investigations === 0
                    ? "—"
                    : `${(watchdogStats.success_rate * 100).toFixed(0)}%`
                  : null,
              },
              { label: "Auto-fixed", value: watchdogStats ? watchdogStats.succeeded_count.toLocaleString() : null },
              { label: "Escalated", value: watchdogStats ? watchdogStats.exhausted_count.toLocaleString() : null },
              { label: "Emails sent", value: watchdogStats ? watchdogStats.emails_sent_count.toLocaleString() : null },
              { label: "Skipped (cooldown)", value: watchdogStats ? watchdogStats.skipped_count.toLocaleString() : null },
            ].map((card) => (
              <div key={card.label} className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
                <p className="text-xs font-medium uppercase tracking-wide text-gray-500">{card.label}</p>
                {card.value === null ? (
                  <div className="mt-2 h-6 w-16 animate-pulse rounded bg-gray-100" />
                ) : (
                  <p className="mt-1 text-xl font-semibold text-gray-900">{card.value}</p>
                )}
              </div>
            ))}
          </div>
        </section>

        {/* Feedback trend */}
        <section className="mb-8">
          <h2 className="mb-1 text-sm font-semibold text-gray-900">Feedback trend</h2>
          <p className="mb-3 text-xs text-gray-500">
            Thumbs-up rate per week — a single window&apos;s aggregate rate can&apos;t show a drop against prior
            weeks; this can. A red bar means it fell more than {(FEEDBACK_DROP_WARN_THRESHOLD * 100).toFixed(0)}{" "}
            points versus the week before.
          </p>

          {feedbackTrend === null && !loadError && (
            <div className="space-y-2">
              {[0, 1].map((i) => (
                <div key={i} className="h-6 animate-pulse rounded bg-gray-100" />
              ))}
            </div>
          )}

          {feedbackTrend !== null && feedbackTrend.every((point) => point.feedback_count === 0) && (
            <div className="rounded-lg border border-dashed border-gray-300 p-6 text-center">
              <p className="text-sm text-gray-500">No feedback recorded in the last {feedbackTrend.length} weeks.</p>
            </div>
          )}

          {feedbackTrend !== null && feedbackTrend.some((point) => point.feedback_count > 0) && (
            <div className="space-y-2 rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
              {feedbackTrend.map((point, index) => {
                const previous = index > 0 ? feedbackTrend[index - 1] : null;
                const dropped =
                  previous !== null &&
                  previous.feedback_count > 0 &&
                  point.feedback_count > 0 &&
                  previous.feedback_positive_rate - point.feedback_positive_rate >= FEEDBACK_DROP_WARN_THRESHOLD;
                return (
                  <div key={point.week_start} className="flex items-center gap-3">
                    <span className="w-28 shrink-0 text-xs text-gray-600">
                      {new Date(point.week_start).toLocaleDateString()}
                    </span>
                    <div className="h-4 flex-1 overflow-hidden rounded bg-gray-100">
                      {point.feedback_count > 0 && (
                        <div
                          className={`h-full rounded ${dropped ? "bg-red-500" : "bg-green-500"}`}
                          style={{ width: `${Math.max(point.feedback_positive_rate * 100, 2)}%` }}
                        />
                      )}
                    </div>
                    <span
                      className={`w-36 shrink-0 text-right text-xs ${dropped ? "font-medium text-red-600" : "text-gray-500"}`}
                    >
                      {point.feedback_count === 0
                        ? "No feedback"
                        : `${(point.feedback_positive_rate * 100).toFixed(0)}% (${point.feedback_count})`}
                      {dropped && " ↓"}
                    </span>
                  </div>
                );
              })}
            </div>
          )}
        </section>

        {/* Live answer quality */}
        <section className="mb-8">
          <h2 className="mb-1 text-sm font-semibold text-gray-900">Live answer quality</h2>
          <p className="mb-3 text-xs text-gray-500">
            A sample of real answers from the last {DAYS} days, checked by an LLM judge against the documents they
            used. The judge can be wrong, so read a flagged answer before acting on it.
          </p>

          {liveQuality === null && !loadError && (
            <div className="h-14 animate-pulse rounded-lg border border-gray-200 bg-gray-50" />
          )}

          {liveQuality !== null && liveQuality.scored_count === 0 && (
            <div className="rounded-lg border border-dashed border-gray-300 p-6 text-center">
              <p className="text-sm text-gray-500">
                {liveQuality.sample_rate > 0
                  ? `No answers checked yet. ${formatPercent(liveQuality.sample_rate)} of new answers will be.`
                  : "Live checks are off. Set ONLINE_EVAL_SAMPLE_RATE on the backend to turn them on."}
              </p>
            </div>
          )}

          {liveQuality !== null && liveQuality.scored_count > 0 && (
            <>
              <div className="mb-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
                {[
                  { label: "Answers checked", value: String(liveQuality.scored_count) },
                  { label: "Supported by documents", value: formatPercent(liveQuality.grounded_rate) },
                  { label: "Addressed the question", value: formatPercent(liveQuality.relevant_rate) },
                  { label: "Gave the requested fact", value: formatPercent(liveQuality.answered_rate) },
                ].map((card) => (
                  <div key={card.label} className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
                    <p className="text-xs font-medium uppercase tracking-wide text-gray-500">{card.label}</p>
                    <p className="mt-1 text-xl font-semibold text-gray-900">{card.value}</p>
                  </div>
                ))}
              </div>

              {(liveQuality.answers ?? []).length > 0 && (
                <>
                  <p className="mb-2 text-xs font-medium text-gray-700">
                    Recent questions (flagged answers first, up to 20)
                  </p>
                  <ul className="divide-y divide-gray-200 rounded-lg border border-gray-200 bg-white shadow-sm">
                    {(liveQuality.answers ?? []).map((row) => (
                      <li key={row.langsmith_url} className="px-4 py-3">
                        <p className="text-sm font-medium text-gray-900">{row.question}</p>
                        <div className="mt-1 text-xs text-gray-600">
                          <MarkdownContent content={row.answer} />
                        </div>
                        {row.issues.length > 0 && (
                          <ul className="mt-1 list-disc pl-4 text-xs text-red-600">
                            {row.issues.map((issue, index) => (
                              <li key={index}>{issue}</li>
                            ))}
                          </ul>
                        )}
                        <div className="mt-2 flex flex-wrap gap-3 text-[11px]">
                          <LiveCheck label="Supported by documents" passed={row.grounded} />
                          <LiveCheck label="Addressed the question" passed={row.relevant} />
                          <LiveCheck label="Gave the requested fact" passed={row.answered} />
                        </div>
                        <p className="mt-1 text-xs text-gray-400">
                          {new Date(row.start_time).toLocaleString()} ·{" "}
                          <a
                            href={row.langsmith_url}
                            target="_blank"
                            rel="noreferrer"
                            className="text-blue-600 underline hover:text-blue-700"
                          >
                            View in LangSmith
                          </a>
                        </p>
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </>
          )}
        </section>

        {/* Answer quality tests */}
        {evalResult?.reports && evalResult.reports.length > 0 && (
          <section className="mb-8">
            <h2 className="mb-1 text-sm font-semibold text-gray-900">Answer quality tests</h2>
            <p className="mb-3 text-xs text-gray-500">
              Fixed test questions about a made-up company, run through the real chat pipeline and graded by a separate
              model. Not live traffic. &quot;Dev&quot; questions were used for tuning; &quot;holdout&quot; questions were
              not.
            </p>
            <EvalReports reports={evalResult.reports} />
          </section>
        )}

        {/* RAG quality eval */}
        <section className="mb-8">
          <h2 className="mb-1 text-sm font-semibold text-gray-900">Ragas scores</h2>
          <p className="mb-3 text-xs text-gray-500">
            Ragas scores from <code className="rounded bg-gray-100 px-1 py-0.5">scripts/run_eval.py</code> against
            the fixed test set — not live traffic, so this only updates when someone runs the eval script.
            {evalResult !== null && evalResult.history.length > 0 && (
              <>
                {" "}
                Last run:{" "}
                {new Date(evalResult.history[evalResult.history.length - 1].ran_at).toLocaleString()}.
              </>
            )}
          </p>

          {evalResult === null && !loadError && (
            <div className="space-y-2">
              {[0, 1].map((i) => (
                <div key={i} className="h-14 animate-pulse rounded-lg border border-gray-200 bg-gray-50" />
              ))}
            </div>
          )}

          {evalResult !== null && evalResult.history.length === 0 && (
            <div className="rounded-lg border border-dashed border-gray-300 p-6 text-center">
              <p className="text-sm text-gray-500">
                No eval runs yet — run{" "}
                <code className="rounded bg-gray-100 px-1 py-0.5">poetry run python scripts/run_eval.py</code> to
                generate one.
              </p>
            </div>
          )}

          {evalResult !== null && evalResult.history.length > 0 && (
            <>
              {(() => {
                const latestRun = evalResult.history[evalResult.history.length - 1];
                return (
                  <div className="mb-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
                    {[
                      { label: "Faithfulness", value: latestRun.avg_faithfulness },
                      { label: "Answer relevancy", value: latestRun.avg_answer_relevancy },
                      { label: "Context precision", value: latestRun.avg_context_precision },
                      { label: "Context recall", value: latestRun.avg_context_recall },
                    ].map((card) => (
                      <div key={card.label} className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
                        <p className="text-xs font-medium uppercase tracking-wide text-gray-500">{card.label}</p>
                        <p className={`mt-1 text-xl font-semibold ${evalScoreClass(card.value)}`}>
                          {formatScore(card.value)}
                        </p>
                      </div>
                    ))}
                  </div>
                );
              })()}

              {evalResult.history.length > 1 && (
                <div className="mb-4 overflow-x-auto rounded-lg border border-gray-200 bg-white shadow-sm">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-gray-200 text-gray-500">
                      <tr>
                        <th className="px-4 py-2 font-medium">Run</th>
                        <th className="px-4 py-2 font-medium">Questions</th>
                        <th className="px-4 py-2 font-medium">Faithfulness</th>
                        <th className="px-4 py-2 font-medium">Answer relevancy</th>
                        <th className="px-4 py-2 font-medium">Context precision</th>
                        <th className="px-4 py-2 font-medium">Context recall</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-gray-100">
                      {[...evalResult.history].reverse().map((run) => (
                        <tr key={run.run_id}>
                          <td className="px-4 py-2 text-gray-700">{new Date(run.ran_at).toLocaleString()}</td>
                          <td className="px-4 py-2 text-gray-700">{run.question_count}</td>
                          <td className={`px-4 py-2 ${evalScoreClass(run.avg_faithfulness)}`}>
                            {formatScore(run.avg_faithfulness)}
                          </td>
                          <td className={`px-4 py-2 ${evalScoreClass(run.avg_answer_relevancy)}`}>
                            {formatScore(run.avg_answer_relevancy)}
                          </td>
                          <td className={`px-4 py-2 ${evalScoreClass(run.avg_context_precision)}`}>
                            {formatScore(run.avg_context_precision)}
                          </td>
                          <td className={`px-4 py-2 ${evalScoreClass(run.avg_context_recall)}`}>
                            {formatScore(run.avg_context_recall)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              <p className="mb-2 text-xs font-medium text-gray-700">Latest run — per question</p>
              <ul className="divide-y divide-gray-200 rounded-lg border border-gray-200 bg-white shadow-sm">
                {evalResult.latest_rows.map((row, index) => (
                  <li key={index} className="px-4 py-3">
                    <p className="text-sm font-medium text-gray-900">{row.question}</p>
                    <div className="mt-1 text-xs text-gray-600">
                      <MarkdownContent content={row.answer} />
                    </div>
                    <p className="mt-1 text-xs text-gray-400">Reference: {row.reference}</p>
                    <div className="mt-2 flex flex-wrap gap-3 text-[11px]">
                      <span className={evalScoreClass(row.faithfulness)}>Faithfulness {formatScore(row.faithfulness)}</span>
                      <span className={evalScoreClass(row.answer_relevancy)}>
                        Relevancy {formatScore(row.answer_relevancy)}
                      </span>
                      <span className={evalScoreClass(row.context_precision)}>
                        Precision {formatScore(row.context_precision)}
                      </span>
                      <span className={evalScoreClass(row.context_recall)}>Recall {formatScore(row.context_recall)}</span>
                    </div>
                  </li>
                ))}
              </ul>
            </>
          )}
        </section>

        {/* Knowledge gaps */}
        <section className="mb-8">
          <h2 className="mb-1 text-sm font-semibold text-gray-900">Knowledge gaps</h2>
          <p className="mb-3 text-xs text-gray-500">
            Questions from the last {KNOWLEDGE_GAPS_DAYS} days that got zero relevant documents back — the
            strongest signal for what&apos;s missing from your knowledge base.
          </p>

          {knowledgeGaps === null && !loadError && (
            <div className="space-y-2">
              {[0, 1].map((i) => (
                <div key={i} className="h-14 animate-pulse rounded-lg border border-gray-200 bg-gray-50" />
              ))}
            </div>
          )}

          {knowledgeGaps !== null && knowledgeGaps.length === 0 && (
            <div className="rounded-lg border border-dashed border-gray-300 p-6 text-center">
              <p className="text-sm text-gray-500">No knowledge gaps in the last {KNOWLEDGE_GAPS_DAYS} days.</p>
            </div>
          )}

          {knowledgeGaps !== null && knowledgeGaps.length > 0 && (
            <ul className="divide-y divide-gray-200 rounded-lg border border-gray-200 bg-white shadow-sm">
              {knowledgeGaps.map((gap, index) => (
                <li key={`${gap.query}-${index}`} className="flex items-center justify-between gap-4 px-4 py-3">
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium text-gray-900">{gap.query}</p>
                    <p className="mt-0.5 text-xs text-gray-500">Last asked {new Date(gap.last_asked).toLocaleString()}</p>
                  </div>
                  <span className="shrink-0 rounded-full bg-amber-50 px-2.5 py-1 text-xs font-medium text-amber-700">
                    {gap.occurrence_count}×
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>

        {/* Members */}
        <section>
          <h2 className="mb-3 text-sm font-semibold text-gray-900">Team members</h2>

          {members === null && !loadError && (
            <div className="space-y-2">
              {[0, 1, 2].map((i) => (
                <div key={i} className="h-14 animate-pulse rounded-lg border border-gray-200 bg-gray-50" />
              ))}
            </div>
          )}

          {members !== null && (
            <ul className="divide-y divide-gray-200 rounded-lg border border-gray-200 bg-white shadow-sm">
              {members.map((member) => {
                const rowState = memberRowStates[member.sub] ?? "idle";
                return (
                  <li key={member.sub} className="flex items-center justify-between gap-4 px-4 py-3">
                    <div className="min-w-0">
                      <p className="flex items-center gap-2 truncate text-sm font-medium text-gray-900">
                        {member.email}
                        {member.is_self && (
                          <span className="rounded-full bg-gray-100 px-2 py-0.5 text-[11px] font-medium text-gray-500">
                            You
                          </span>
                        )}
                        {member.is_admin && (
                          <span className="rounded-full bg-blue-50 px-2 py-0.5 text-[11px] font-medium text-blue-600">
                            Admin
                          </span>
                        )}
                        {!member.enabled && (
                          <span className="rounded-full bg-red-50 px-2 py-0.5 text-[11px] font-medium text-red-600">
                            Suspended
                          </span>
                        )}
                      </p>
                      <p className="mt-0.5 text-xs text-gray-500">
                        {member.query_count.toLocaleString()} queries · {formatCost(member.total_cost)}
                        {member.avg_latency_s !== null && ` · ${formatSeconds(member.avg_latency_s)} avg`}
                      </p>
                      {rowState === "error" && (
                        <p className="mt-1 text-xs text-red-600">{memberRowErrors[member.sub]}</p>
                      )}
                    </div>

                    <div className="flex shrink-0 items-center gap-2">
                      {member.is_self ? (
                        <span className="text-xs text-gray-400">—</span>
                      ) : rowState === "working" ? (
                        <span className="flex items-center gap-1.5 text-xs text-gray-500">
                          <span className="h-3 w-3 animate-spin rounded-full border-2 border-gray-300 border-t-gray-600" />
                          Working…
                        </span>
                      ) : (
                        <>
                          <button
                            onClick={() => handleAdminToggle(member)}
                            className="rounded-md border border-gray-300 px-3 py-1.5 text-xs font-medium text-gray-600 transition-colors hover:border-blue-300 hover:bg-blue-50 hover:text-blue-700"
                          >
                            {member.is_admin ? "Remove admin" : "Make admin"}
                          </button>
                          {member.enabled ? (
                            <button
                              onClick={() => handleSuspendToggle(member)}
                              className="rounded-md border border-gray-300 px-3 py-1.5 text-xs font-medium text-gray-600 transition-colors hover:border-red-300 hover:bg-red-50 hover:text-red-700"
                            >
                              Suspend
                            </button>
                          ) : (
                            <button
                              onClick={() => handleSuspendToggle(member)}
                              className="rounded-md bg-gradient-to-br from-blue-600 to-indigo-600 px-3 py-1.5 text-xs font-medium text-white shadow-sm transition-all hover:shadow-md"
                            >
                              Unsuspend
                            </button>
                          )}
                        </>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </section>

        {/* Audit log */}
        <section className="mt-8">
          <h2 className="mb-1 text-sm font-semibold text-gray-900">Audit log</h2>
          <p className="mb-3 text-xs text-gray-500">
            Admin actions from the last {AUDIT_LOG_DAYS} days — who did what, and when.
          </p>

          {auditLog === null && !loadError && (
            <div className="space-y-2">
              {[0, 1, 2].map((i) => (
                <div key={i} className="h-12 animate-pulse rounded-lg border border-gray-200 bg-gray-50" />
              ))}
            </div>
          )}

          {auditLog !== null && auditLog.length === 0 && (
            <div className="rounded-lg border border-dashed border-gray-300 p-6 text-center">
              <p className="text-sm text-gray-500">No admin activity in the last {AUDIT_LOG_DAYS} days.</p>
            </div>
          )}

          {auditLog !== null && auditLog.length > 0 && (
            <ul className="divide-y divide-gray-200 rounded-lg border border-gray-200 bg-white shadow-sm">
              {auditLog.map((event, index) => (
                <li key={`${event.created_at}-${index}`} className="px-4 py-2.5">
                  <p className="text-sm text-gray-900">
                    <span className="font-medium">{event.actor_email}</span>{" "}
                    {AUDIT_ACTION_LABELS[event.action] ?? event.action}
                    {event.target && <span className="text-gray-600"> — {event.target}</span>}
                  </p>
                  <p className="mt-0.5 text-xs text-gray-500">
                    {new Date(event.created_at).toLocaleString()}
                    {event.details && ` · ${event.details}`}
                  </p>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </main>
  );
}
