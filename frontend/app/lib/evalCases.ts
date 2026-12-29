import { apiFetch } from "./auth";

export interface DownvotedAnswer {
  run_id: string;
  question: string;
  answer: string;
  comment: string | null;
  is_follow_up: boolean;
  asked_at: string | null;
}

/** answerable=false: the documents don't say, so the right answer is to say so. */
export interface CorrectAnswer {
  answerable: boolean;
  expected_answer: string;
}

export interface EvalCase extends CorrectAnswer {
  run_id: string;
  question: string;
  is_follow_up: boolean;
  created_at: string;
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

export async function listDownvotedAnswers(days: number): Promise<{ enabled: boolean; answers: DownvotedAnswer[] }> {
  return (await check(await apiFetch(`/admin/downvoted-answers?days=${days}`), "Failed to load answers")).json();
}

export async function dismissAnswer(runId: string): Promise<void> {
  await check(await apiFetch(`/admin/downvoted-answers/${runId}/dismiss`, { method: "POST" }), "Failed to ignore the answer");
}

export async function listEvalCases(): Promise<{ cases: EvalCase[] }> {
  return (await check(await apiFetch("/admin/eval-cases"), "Failed to load test cases")).json();
}

export async function saveEvalCase(runId: string, answer: CorrectAnswer): Promise<EvalCase> {
  const response = await apiFetch(`/admin/eval-cases/${runId}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(answer),
  });
  return (await check(response, "Failed to save the test case")).json();
}

/** Deletes a test case, or brings back an ignored answer. */
export async function deleteEvalCase(runId: string): Promise<void> {
  await check(await apiFetch(`/admin/eval-cases/${runId}`, { method: "DELETE" }), "Failed to delete the test case");
}
