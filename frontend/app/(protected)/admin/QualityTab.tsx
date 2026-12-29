"use client";

import { EvalReports } from "../../components/EvalReports";
import MarkdownContent from "../../components/MarkdownContent";
import {
  getEvalResults,
  getFeedbackTrend,
  getKnowledgeGaps,
  getLiveQuality,
  type EvalResult,
  type FeedbackTrendPoint,
  type LiveQuality,
} from "../../lib/admin";
import { formatDate } from "../../lib/format";
import { FeedbackCases } from "./FeedbackCases";
import { Empty, formatPercent, formatScore, LIST, Loaded, Section, StatCards, useResource } from "./ui";

const LIVE_DAYS = 7;
// Longer than the rest: an important missing document may be asked for only rarely.
const GAP_DAYS = 30;
// A weekly fall this large is more than the usual noise of a few ratings.
const FEEDBACK_DROP_WARNING = 0.15;
// Below this a score is a real problem, not noise from the model that grades.
const LOW_SCORE = 0.5;

const loadLiveQuality = () => getLiveQuality(LIVE_DAYS);
const loadFeedback = () => getFeedbackTrend();
const loadGaps = () => getKnowledgeGaps(GAP_DAYS);

export function QualityTab() {
  const live = useResource(loadLiveQuality);
  const gaps = useResource(loadGaps);
  const feedback = useResource(loadFeedback);
  const tests = useResource(getEvalResults);

  return (
    <>
      <Section
        title="Live answer quality"
        description={`Real answers from the last ${LIVE_DAYS} days, checked by a second AI model against the documents they used. It can be wrong, so read a flagged answer before acting on it.`}
      >
        <Loaded resource={live}>{(data) => <LiveAnswers quality={data} />}</Loaded>
      </Section>

      <FeedbackCases />

      <Section
        title="Questions your documents didn't answer"
        description={`Questions from the last ${GAP_DAYS} days with no closely matching passage. They show which documents may be missing.`}
      >
        <Loaded resource={gaps}>
          {(rows) =>
            rows.length === 0 ? (
              <Empty>None in the last {GAP_DAYS} days.</Empty>
            ) : (
              <ul className={LIST}>
                {rows.map((gap) => (
                  <li key={gap.query} className="flex items-center justify-between gap-4 px-4 py-3">
                    <div className="min-w-0">
                      <p className="break-words text-sm font-medium text-gray-900">{gap.query}</p>
                      <p className="mt-0.5 text-xs text-gray-600">Last asked {formatDate(gap.last_asked)}</p>
                    </div>
                    <span className="shrink-0 rounded-full bg-amber-100 px-2.5 py-1 text-xs font-medium text-amber-900">
                      Asked {gap.occurrence_count}×
                    </span>
                  </li>
                ))}
              </ul>
            )
          }
        </Loaded>
      </Section>

      <Section
        title="Ratings by week"
        description="How many rated answers got a thumbs up. Red means a clear fall from the week before."
      >
        <Loaded resource={feedback}>{(points) => <FeedbackTrend points={points} />}</Loaded>
      </Section>

      <Section
        title="Answer quality tests"
        description="Fixed questions about a made-up company, answered by this app and graded by another model. This isn't live traffic. “Dev” questions were used for tuning; “holdout” questions were not."
      >
        <Loaded resource={tests}>{(result) => <Tests result={result} />}</Loaded>
      </Section>
    </>
  );
}

function LiveAnswers({ quality }: { quality: LiveQuality }) {
  if (quality.scored_count === 0) {
    return (
      <Empty>
        {quality.sample_rate > 0
          ? `No answers checked yet. ${formatPercent(quality.sample_rate)} of new answers will be.`
          : "Checking of live answers is turned off."}
      </Empty>
    );
  }
  const answers = quality.answers ?? [];
  return (
    <>
      <StatCards
        stats={[
          { label: "Answers checked", value: String(quality.scored_count) },
          { label: "Supported by documents", value: formatPercent(quality.grounded_rate) },
          { label: "Addressed the question", value: formatPercent(quality.relevant_rate) },
          { label: "Gave the requested fact", value: formatPercent(quality.answered_rate) },
        ]}
      />
      {answers.length > 0 && (
        <>
          <h3 className="mb-2 mt-4 text-sm font-medium text-gray-900">Recent answers, flagged ones first</h3>
          <ul className={LIST}>
            {answers.map((row) => (
              <li key={row.langsmith_url} className="px-4 py-3">
                <p className="break-words text-sm font-medium text-gray-900">{row.question}</p>
                <div className="mt-1 text-sm text-gray-700">
                  <MarkdownContent content={row.answer} />
                </div>
                {row.issues.length > 0 && (
                  <ul className="mt-1 list-disc pl-4 text-xs text-red-700">
                    {row.issues.map((issue, index) => (
                      <li key={index}>{issue}</li>
                    ))}
                  </ul>
                )}
                <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs">
                  <Check label="Supported by documents" passed={row.grounded} />
                  <Check label="Addressed the question" passed={row.relevant} />
                  <Check label="Gave the requested fact" passed={row.answered} />
                </div>
                <p className="mt-1.5 text-xs text-gray-600">
                  {formatDate(row.start_time)} · <TraceLink href={row.langsmith_url} />
                </p>
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}

function Check({ label, passed }: { label: string; passed: boolean | null }) {
  const color = passed === null ? "text-gray-600" : passed ? "text-green-800" : "font-medium text-red-700";
  return (
    <span className={color}>
      {label}: {passed === null ? "not checked" : passed ? "Yes" : "No"}
    </span>
  );
}

export function TraceLink({ href }: { href: string }) {
  return (
    <a href={href} target="_blank" rel="noreferrer" className="text-blue-700 underline hover:text-blue-800">
      View in LangSmith
    </a>
  );
}

function FeedbackTrend({ points }: { points: FeedbackTrendPoint[] }) {
  if (points.every((point) => point.feedback_count === 0)) {
    return <Empty>No ratings in the last {points.length} weeks.</Empty>;
  }
  return (
    <ul className="space-y-2 rounded-lg border border-gray-200 bg-white p-4 text-xs text-gray-700 shadow-sm">
      {points.map((point, index) => {
        const previous = points[index - 1];
        const hasFallen =
          previous !== undefined &&
          previous.feedback_count > 0 &&
          point.feedback_count > 0 &&
          previous.feedback_positive_rate - point.feedback_positive_rate >= FEEDBACK_DROP_WARNING;
        const week = new Date(point.week_start).toLocaleDateString(undefined, { day: "numeric", month: "short" });
        return (
          <li key={point.week_start} className="flex items-center gap-3">
            <span className="w-20 shrink-0">From {week}</span>
            <div aria-hidden="true" className="h-4 flex-1 overflow-hidden rounded bg-gray-100">
              {point.feedback_count > 0 && (
                <div
                  className={`h-full rounded ${hasFallen ? "bg-red-500" : "bg-green-600"}`}
                  style={{ width: `${Math.max(point.feedback_positive_rate * 100, 2)}%` }}
                />
              )}
            </div>
            <span className={`w-24 shrink-0 text-right ${hasFallen ? "font-medium text-red-700" : ""}`}>
              {point.feedback_count === 0
                ? "No ratings"
                : `${formatPercent(point.feedback_positive_rate)} of ${point.feedback_count}${hasFallen ? " ↓" : ""}`}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

const isLow = (score: number | null) => score !== null && score < LOW_SCORE;

function Tests({ result }: { result: EvalResult }) {
  const reports = result.reports ?? [];
  const latest = result.history[result.history.length - 1];
  if (reports.length === 0 && !latest) return <Empty>No tests have been run yet.</Empty>;

  return (
    <>
      {reports.length > 0 && <EvalReports reports={reports} />}

      {latest && (
        <>
          <h3 className="mb-2 mt-6 text-sm font-medium text-gray-900">
            Ragas scores <span className="font-normal text-gray-600">(0 to 1, last run {formatDate(latest.ran_at)})</span>
          </h3>
          <StatCards
            stats={[
              { label: "Faithfulness", score: latest.avg_faithfulness },
              { label: "Answer relevancy", score: latest.avg_answer_relevancy },
              { label: "Context precision", score: latest.avg_context_precision },
              { label: "Context recall", score: latest.avg_context_recall },
            ].map(({ label, score }) => ({ label, value: formatScore(score), isWarning: isLow(score) }))}
          />

          {result.history.length > 1 && (
            <div className="mt-4 overflow-x-auto rounded-lg border border-gray-200 bg-white shadow-sm">
              <table className="w-full whitespace-nowrap text-left text-xs text-gray-700">
                <thead className="border-b border-gray-200 text-gray-600">
                  <tr>
                    {["Run", "Questions", "Faithfulness", "Answer relevancy", "Context precision", "Context recall"].map((name) => (
                      <th key={name} scope="col" className="px-4 py-2 font-medium">
                        {name}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-gray-100">
                  {[...result.history].reverse().map((run) => (
                    <tr key={run.run_id}>
                      <td className="px-4 py-2">{formatDate(run.ran_at)}</td>
                      <td className="px-4 py-2">{run.question_count}</td>
                      {[run.avg_faithfulness, run.avg_answer_relevancy, run.avg_context_precision, run.avg_context_recall].map(
                        (score, index) => (
                          <td key={index} className={`px-4 py-2 ${isLow(score) ? "font-medium text-red-700" : ""}`}>
                            {formatScore(score)}
                          </td>
                        ),
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          <details className="mt-4">
            <summary className="cursor-pointer text-sm font-medium text-gray-700">
              Questions in the last run ({result.latest_rows.length})
            </summary>
            <ul className={`mt-2 ${LIST}`}>
              {result.latest_rows.map((row) => (
                <li key={row.question} className="px-4 py-3">
                  <p className="text-sm font-medium text-gray-900">{row.question}</p>
                  <div className="mt-1 text-sm text-gray-700">
                    <MarkdownContent content={row.answer} />
                  </div>
                  <p className="mt-1 text-xs text-gray-600">Expected: {row.reference}</p>
                  <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-gray-700">
                    {[
                      { label: "Faithfulness", score: row.faithfulness },
                      { label: "Answer relevancy", score: row.answer_relevancy },
                      { label: "Context precision", score: row.context_precision },
                      { label: "Context recall", score: row.context_recall },
                    ].map(({ label, score }) => (
                      <span key={label} className={isLow(score) ? "font-medium text-red-700" : ""}>
                        {label} {formatScore(score)}
                      </span>
                    ))}
                  </div>
                </li>
              ))}
            </ul>
          </details>
        </>
      )}
    </>
  );
}
