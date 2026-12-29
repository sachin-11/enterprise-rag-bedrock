"use client";

import { useState, type FormEvent } from "react";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import MarkdownContent from "../../components/MarkdownContent";
import { useToast } from "../../components/Toasts";
import {
  deleteEvalCase,
  dismissAnswer,
  listDownvotedAnswers,
  listEvalCases,
  saveEvalCase,
  type CorrectAnswer,
  type DownvotedAnswer,
  type EvalCase,
} from "../../lib/evalCases";
import { formatDate } from "../../lib/format";
import { Empty, INPUT, LIST, Loaded, PRIMARY_BUTTON, Section, SMALL_BUTTON, useResource } from "./ui";

const DAYS = 30;
const MAX_ANSWER_CHARS = 4000;
const loadAnswers = () => listDownvotedAnswers(DAYS);

/** Downvoted answers waiting for review, and the test cases made from them. */
export function FeedbackCases() {
  const answers = useResource(loadAnswers);
  const cases = useResource(listEvalCases);

  const handleCreated = (created: EvalCase) => {
    answers.setData((previous) => ({
      ...previous,
      answers: previous.answers.filter((answer) => answer.run_id !== created.run_id),
    }));
    cases.setData((previous) => ({ cases: [created, ...previous.cases.filter((c) => c.run_id !== created.run_id)] }));
  };

  return (
    <>
      <Section
        title="Answers with a thumbs down"
        description={`From the last ${DAYS} days, newest first, up to 20. Write the correct answer to make a test case, so the next quality test shows whether the mistake is fixed.`}
      >
        <Loaded resource={answers}>
          {(data) =>
            !data.enabled ? (
              <Empty>Test cases from feedback aren&apos;t turned on for this app.</Empty>
            ) : data.answers.length === 0 ? (
              <Empty>None left to review.</Empty>
            ) : (
              <ul className={LIST}>
                {data.answers.map((answer) => (
                  <AnswerItem key={answer.run_id} answer={answer} onCreated={handleCreated} />
                ))}
              </ul>
            )
          }
        </Loaded>
      </Section>

      {answers.data?.enabled && (
        <Section
          title="Test cases from feedback"
          description="Each is asked again as the person who asked it, on the documents they can open."
        >
          <Loaded resource={cases}>
            {(data) =>
              data.cases.length === 0 ? (
                <Empty>No test cases yet.</Empty>
              ) : (
                <ul className={LIST}>
                  {data.cases.map((item) => (
                    <CaseItem
                      key={item.run_id}
                      item={item}
                      onChanged={(updated) =>
                        cases.setData((previous) => ({
                          cases: previous.cases.map((c) => (c.run_id === updated.run_id ? updated : c)),
                        }))
                      }
                      onDeleted={() => {
                        cases.setData((previous) => ({ cases: previous.cases.filter((c) => c.run_id !== item.run_id) }));
                        answers.reload();
                      }}
                    />
                  ))}
                </ul>
              )
            }
          </Loaded>
        </Section>
      )}
    </>
  );
}

function Question({ text, isFollowUp }: { text: string; isFollowUp: boolean }) {
  return (
    <p className="text-sm font-medium text-gray-900 [overflow-wrap:anywhere]">
      {text}
      {isFollowUp && <span className="ml-2 text-xs font-normal text-gray-600">(asked later in a conversation)</span>}
    </p>
  );
}

function AnswerItem({ answer, onCreated }: { answer: DownvotedAnswer; onCreated: (created: EvalCase) => void }) {
  const showToast = useToast();
  const [isWriting, setIsWriting] = useState(false);
  const [isIgnored, setIsIgnored] = useState(false);
  const [isBusy, setIsBusy] = useState(false);

  const setIgnored = async (ignore: boolean) => {
    setIsBusy(true);
    try {
      await (ignore ? dismissAnswer(answer.run_id) : deleteEvalCase(answer.run_id));
      setIsIgnored(ignore);
    } catch (error) {
      showToast((error as Error).message, "error");
    } finally {
      setIsBusy(false);
    }
  };

  if (isIgnored) {
    return (
      <li className="flex items-center justify-between gap-4 px-4 py-3">
        <p className="min-w-0 truncate text-sm text-gray-600">Ignored: {answer.question}</p>
        <button type="button" disabled={isBusy} onClick={() => void setIgnored(false)} className={`shrink-0 ${SMALL_BUTTON}`}>
          Undo
        </button>
      </li>
    );
  }

  return (
    <li className="px-4 py-3">
      <Question text={answer.question} isFollowUp={answer.is_follow_up} />
      <div className="mt-1 text-sm text-gray-700">
        {answer.answer ? <MarkdownContent content={answer.answer} /> : <p className="text-gray-600">No answer was given.</p>}
      </div>
      {answer.comment && (
        <p className="mt-1 text-sm text-gray-700 [overflow-wrap:anywhere]">User&apos;s comment: {answer.comment}</p>
      )}
      <p className="mt-1 text-xs text-gray-600">{answer.asked_at && formatDate(answer.asked_at)}</p>
      {isWriting ? (
        <CorrectAnswerForm
          runId={answer.run_id}
          onSaved={(created) => {
            showToast("Test case saved.");
            onCreated(created);
          }}
          onCancel={() => setIsWriting(false)}
        />
      ) : (
        <div className="mt-2 flex gap-2">
          <button type="button" disabled={isBusy} onClick={() => setIsWriting(true)} className={SMALL_BUTTON}>
            Write the correct answer
          </button>
          <button type="button" disabled={isBusy} onClick={() => void setIgnored(true)} className={SMALL_BUTTON}>
            Ignore
          </button>
        </div>
      )}
    </li>
  );
}

interface CaseItemProps {
  item: EvalCase;
  onChanged: (updated: EvalCase) => void;
  onDeleted: () => void;
}

function CaseItem({ item, onChanged, onDeleted }: CaseItemProps) {
  const [isEditing, setIsEditing] = useState(false);
  const [isConfirming, setIsConfirming] = useState(false);

  return (
    <li className="px-4 py-3">
      <Question text={item.question} isFollowUp={item.is_follow_up} />
      {isEditing ? (
        <CorrectAnswerForm
          runId={item.run_id}
          initial={item}
          onSaved={(updated) => {
            setIsEditing(false);
            onChanged(updated);
          }}
          onCancel={() => setIsEditing(false)}
        />
      ) : (
        <>
          <p className="mt-1 whitespace-pre-wrap text-sm text-gray-700 [overflow-wrap:anywhere]">
            {item.answerable ? `Correct answer: ${item.expected_answer}` : "The app should say the documents don't have this."}
          </p>
          <p className="mt-1 text-xs text-gray-600">Added {formatDate(item.created_at)}</p>
          <div className="mt-2 flex gap-2">
            <button type="button" onClick={() => setIsEditing(true)} className={SMALL_BUTTON}>
              Edit
            </button>
            <button type="button" onClick={() => setIsConfirming(true)} className={SMALL_BUTTON}>
              Delete
            </button>
          </div>
        </>
      )}
      {isConfirming && (
        <ConfirmDialog
          title="Delete this test case?"
          confirmLabel="Delete test case"
          busyLabel="Deleting…"
          onConfirm={async () => {
            await deleteEvalCase(item.run_id);
            onDeleted();
          }}
          onClose={() => setIsConfirming(false)}
        >
          The correct answer you wrote is deleted too.
        </ConfirmDialog>
      )}
    </li>
  );
}

interface CorrectAnswerFormProps {
  runId: string;
  initial?: CorrectAnswer;
  onSaved: (saved: EvalCase) => void;
  onCancel: () => void;
}

function CorrectAnswerForm({ runId, initial, onSaved, onCancel }: CorrectAnswerFormProps) {
  const showToast = useToast();
  const [answerable, setAnswerable] = useState(initial?.answerable ?? true);
  const [text, setText] = useState(initial?.expected_answer ?? "");
  const [isBusy, setIsBusy] = useState(false);

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setIsBusy(true);
    try {
      onSaved(await saveEvalCase(runId, { answerable, expected_answer: answerable ? text.trim() : "" }));
    } catch (error) {
      showToast((error as Error).message, "error");
      setIsBusy(false);
    }
  };

  return (
    <form onSubmit={(event) => void handleSubmit(event)} className="mt-3 flex flex-col gap-3">
      <label className="flex flex-col gap-1 text-sm font-medium text-gray-900">
        Correct answer
        <textarea
          rows={3}
          maxLength={MAX_ANSWER_CHARS}
          autoFocus
          value={text}
          disabled={!answerable || isBusy}
          onChange={(event) => setText(event.target.value)}
          className={`${INPUT} font-normal`}
        />
      </label>
      <label className="flex items-center gap-2 text-sm text-gray-700">
        <input
          type="checkbox"
          checked={!answerable}
          disabled={isBusy}
          onChange={(event) => setAnswerable(!event.target.checked)}
        />
        The documents don&apos;t have this, so the app should say so
      </label>
      <div className="flex gap-2">
        <button type="submit" disabled={isBusy || (answerable && !text.trim())} className={PRIMARY_BUTTON}>
          {isBusy ? "Saving…" : "Save test case"}
        </button>
        <button type="button" disabled={isBusy} onClick={onCancel} className={SMALL_BUTTON}>
          Cancel
        </button>
      </div>
    </form>
  );
}
