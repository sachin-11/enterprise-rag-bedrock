import { apiFetch } from "./auth";

export interface LatencyBucketRow {
  label: string;
  count: number;
  percentage: number;
}

export interface OrgStats {
  query_count: number;
  error_count: number;
  error_rate: number;
  total_cost: number;
  avg_latency_s: number;
  p50_latency_s: number;
  p95_latency_s: number;
  p99_latency_s: number;
  latency_histogram: LatencyBucketRow[];
  feedback_count: number;
  feedback_positive_rate: number;
  cache_hit_count: number;
  cache_hit_rate: number;
  estimated_cost_saved: number;
}

export interface ErrorRow {
  run_id: string;
  error: string;
  start_time: string;
  langsmith_url: string;
}

export interface OrgMember {
  sub: string;
  email: string;
  enabled: boolean;
  status: string;
  is_self: boolean;
  is_admin: boolean;
  /** Null when usage data could not be loaded. */
  query_count: number | null;
  total_cost: number | null;
  avg_latency_s: number | null;
}

export interface RetryResult {
  succeeded: boolean;
  error: string | null;
  answer_preview: string | null;
}

export interface KnowledgeGapRow {
  query: string;
  occurrence_count: number;
  last_asked: string;
}

export interface AuditEventRow {
  actor_email: string;
  action: string;
  target: string | null;
  details: string | null;
  created_at: string;
  notified_count: number | null;
}

export interface WatchdogStats {
  total_investigations: number;
  succeeded_count: number;
  exhausted_count: number;
  skipped_count: number;
  success_rate: number;
  emails_sent_count: number;
}

export interface EvalRunSummary {
  run_id: string;
  ran_at: string;
  question_count: number;
  avg_faithfulness: number | null;
  avg_answer_relevancy: number | null;
  avg_context_precision: number | null;
  avg_context_recall: number | null;
}

export interface EvalQuestionRow {
  question: string;
  answer: string;
  reference: string;
  faithfulness: number | null;
  answer_relevancy: number | null;
  context_precision: number | null;
  context_recall: number | null;
}

export interface EvalReportSummary {
  run_id: string;
  ran_at: string;
  dataset: string;
  answer_model: string;
  judge_model: string;
  is_live_model: boolean;
  git_commit: string;
  note: string;
  correct_count: number;
  answerable_count: number;
  refused_count: number;
  unanswerable_count: number;
  security_passed: number | null;
  security_total: number | null;
  latency_p50_seconds: number | null;
  gate_failures: string[];
  mistakes: { question: string; answer: string; reference: string }[];
}

export interface EvalResult {
  history: EvalRunSummary[];
  latest_rows: EvalQuestionRow[];
  reports?: EvalReportSummary[]; // missing until the backend with this field is deployed
}

export interface LiveAnswerRow {
  question: string;
  answer: string;
  grounded: boolean | null;
  relevant: boolean | null;
  answered: boolean | null;
  issues: string[];
  start_time: string;
  langsmith_url: string;
}

export interface LiveQuality {
  sample_rate: number;
  scored_count: number;
  grounded_rate: number | null;
  relevant_rate: number | null;
  answered_rate: number | null;
  answers?: LiveAnswerRow[]; // missing until the backend with this field is deployed
}

export interface FeedbackTrendPoint {
  week_start: string;
  week_end: string;
  query_count: number;
  feedback_count: number;
  feedback_positive_rate: number;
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

export async function getOrgStats(days = 7): Promise<OrgStats> {
  const response = await apiFetch(`/admin/stats?days=${days}`);
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to load org stats (${response.status}).`));
  }
  return (await response.json()) as OrgStats;
}

export interface Budget {
  /** LLM tokens per month; 0 means no budget is set. */
  limit: number;
  /** Null when it could not be read. */
  used: number | null;
  resets_on: string;
}

export async function getBudget(): Promise<Budget> {
  const response = await apiFetch("/admin/budget");
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to load the AI budget (${response.status}).`));
  }
  return (await response.json()) as Budget;
}

export async function getRecentErrors(limit = 20): Promise<ErrorRow[]> {
  const response = await apiFetch(`/admin/errors?limit=${limit}`);
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to load recent errors (${response.status}).`));
  }
  const body = (await response.json()) as { errors: ErrorRow[] };
  return body.errors;
}

export async function getOrgMembers(days = 7): Promise<OrgMember[]> {
  const response = await apiFetch(`/admin/users?days=${days}`);
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to load organization members (${response.status}).`));
  }
  const body = (await response.json()) as { members: OrgMember[] };
  return body.members;
}

export async function suspendUser(sub: string): Promise<void> {
  const response = await apiFetch(`/admin/users/${sub}/suspend`, { method: "POST" });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to suspend user (${response.status}).`));
  }
}

export async function unsuspendUser(sub: string): Promise<void> {
  const response = await apiFetch(`/admin/users/${sub}/unsuspend`, { method: "POST" });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to unsuspend user (${response.status}).`));
  }
}

export async function promoteToAdmin(sub: string): Promise<void> {
  const response = await apiFetch(`/admin/users/${sub}/promote`, { method: "POST" });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to promote user (${response.status}).`));
  }
}

export async function demoteFromAdmin(sub: string): Promise<void> {
  const response = await apiFetch(`/admin/users/${sub}/demote`, { method: "POST" });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to remove admin access (${response.status}).`));
  }
}

export async function retryFailedRun(runId: string): Promise<RetryResult> {
  const response = await apiFetch(`/admin/errors/${runId}/retry`, { method: "POST" });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to retry run (${response.status}).`));
  }
  return (await response.json()) as RetryResult;
}

export interface InviteResult {
  invite_url: string;
  email_sent: boolean;
  email_error: string | null;
}

export async function getKnowledgeGaps(days = 30, limit = 20): Promise<KnowledgeGapRow[]> {
  const response = await apiFetch(`/admin/knowledge-gaps?days=${days}&limit=${limit}`);
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to load knowledge gaps (${response.status}).`));
  }
  const body = (await response.json()) as { gaps: KnowledgeGapRow[] };
  return body.gaps;
}

export async function getLiveQuality(days = 7): Promise<LiveQuality> {
  const response = await apiFetch(`/admin/live-quality?days=${days}`);
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to load live answer quality (${response.status}).`));
  }
  return (await response.json()) as LiveQuality;
}

export async function getWatchdogStats(days = 30): Promise<WatchdogStats> {
  const response = await apiFetch(`/admin/watchdog-stats?days=${days}`);
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to load watchdog stats (${response.status}).`));
  }
  return (await response.json()) as WatchdogStats;
}

export async function getFeedbackTrend(weeks = 8): Promise<FeedbackTrendPoint[]> {
  const response = await apiFetch(`/admin/feedback-trend?weeks=${weeks}`);
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to load feedback trend (${response.status}).`));
  }
  const body = (await response.json()) as { points: FeedbackTrendPoint[] };
  return body.points;
}

export async function getEvalResults(): Promise<EvalResult> {
  const response = await apiFetch("/admin/eval");
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to load eval results (${response.status}).`));
  }
  return (await response.json()) as EvalResult;
}

export async function getAuditLog(days = 30, limit = 100): Promise<AuditEventRow[]> {
  const response = await apiFetch(`/admin/audit-log?days=${days}&limit=${limit}`);
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to load audit log (${response.status}).`));
  }
  const body = (await response.json()) as { events: AuditEventRow[] };
  return body.events;
}

export interface CopilotMessage {
  role: "user" | "assistant";
  content: string;
}

export interface CopilotToolCall {
  tool_name: string;
  summary: string;
}

export interface CopilotAction {
  action_type: "retry" | "email";
  summary: string;
}

export interface CopilotResponse {
  answer: string;
  tool_calls: CopilotToolCall[];
  actions_taken: CopilotAction[];
}

export async function runCopilot(message: string, history: CopilotMessage[]): Promise<CopilotResponse> {
  const response = await apiFetch("/admin/copilot", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, history }),
  });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to reach the co-pilot (${response.status}).`));
  }
  return (await response.json()) as CopilotResponse;
}

export interface PendingInvite {
  invite_id: string;
  email: string;
  invited_by: string;
  expires_at: string;
}

export async function getPendingInvites(): Promise<PendingInvite[]> {
  const response = await apiFetch("/admin/invites");
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to load open invites (${response.status}).`));
  }
  return (await response.json()) as PendingInvite[];
}

export async function cancelInvite(inviteId: string): Promise<void> {
  const response = await apiFetch(`/admin/invites/${encodeURIComponent(inviteId)}`, { method: "DELETE" });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to cancel the invite (${response.status}).`));
  }
}

export async function generateInvite(email: string): Promise<InviteResult> {
  const response = await apiFetch("/admin/invites", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email }),
  });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to send invite (${response.status}).`));
  }
  return (await response.json()) as InviteResult;
}
