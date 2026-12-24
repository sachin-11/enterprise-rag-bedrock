"use client";

import { useState } from "react";
import { getRecentErrors, getWatchdogStats, retryFailedRun, type ErrorRow, type RetryResult } from "../../lib/admin";
import { formatDate } from "../../lib/format";
import { TraceLink } from "./QualityTab";
import { Empty, formatPercent, LIST, Loaded, Section, SMALL_BUTTON, StatCards, useResource } from "./ui";

const RETRY_DAYS = 30;
const loadErrors = () => getRecentErrors(20);
const loadRetries = () => getWatchdogStats(RETRY_DAYS);

export function ErrorsTab() {
  const errors = useResource(loadErrors);
  const retries = useResource(loadRetries);

  return (
    <>
      <Section title="Recent errors" description="The newest questions that couldn't be answered because something failed.">
        <Loaded resource={errors}>
          {(rows) =>
            rows.length === 0 ? (
              <Empty>No recent errors.</Empty>
            ) : (
              <ul className={LIST}>
                {rows.map((row) => (
                  <ErrorItem key={row.run_id} row={row} />
                ))}
              </ul>
            )
          }
        </Loaded>
      </Section>

      <Section
        title="Automatic retries"
        description={`When a question fails, the app retries it up to 3 times and emails the admins if it still fails. The last ${RETRY_DAYS} days.`}
      >
        <Loaded resource={retries}>
          {(stats) =>
            stats.total_investigations === 0 && stats.skipped_count === 0 ? (
              <Empty>No automatic retries in the last {RETRY_DAYS} days.</Empty>
            ) : (
              <StatCards
                stats={[
                  { label: "Questions retried", value: stats.total_investigations.toLocaleString() },
                  {
                    label: "Worked on retry",
                    value:
                      stats.total_investigations === 0
                        ? "—"
                        : `${stats.succeeded_count.toLocaleString()} (${formatPercent(stats.success_rate)})`,
                  },
                  { label: "Still failing", value: stats.exhausted_count.toLocaleString() },
                  { label: "Emails sent", value: stats.emails_sent_count.toLocaleString() },
                  { label: "Skipped, one ran recently", value: stats.skipped_count.toLocaleString() },
                ]}
              />
            )
          }
        </Loaded>
      </Section>
    </>
  );
}

function ErrorItem({ row }: { row: ErrorRow }) {
  const [isRetrying, setIsRetrying] = useState(false);
  const [result, setResult] = useState<RetryResult | null>(null);

  const retry = async () => {
    setIsRetrying(true);
    setResult(null);
    try {
      setResult(await retryFailedRun(row.run_id));
    } catch (error) {
      setResult({ succeeded: false, error: (error as Error).message, answer_preview: null });
    } finally {
      setIsRetrying(false);
    }
  };

  return (
    <li className="px-4 py-3">
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <p className="line-clamp-3 text-sm font-medium text-gray-900 [overflow-wrap:anywhere]">{row.error}</p>
          <p className="mt-0.5 text-xs text-gray-600">
            {formatDate(row.start_time)} · <TraceLink href={row.langsmith_url} />
          </p>
        </div>
        {!result?.succeeded && (
          <button type="button" onClick={() => void retry()} disabled={isRetrying} className={`shrink-0 ${SMALL_BUTTON}`}>
            {isRetrying ? "Retrying…" : result ? "Retry again" : "Retry"}
          </button>
        )}
      </div>
      {result && (
        <p role="status" className="mt-2 text-xs text-gray-700 [overflow-wrap:anywhere]">
          <span className={`font-medium ${result.succeeded ? "text-green-800" : "text-red-700"}`}>
            {result.succeeded ? "Works now." : "Still failing."}
          </span>{" "}
          {result.succeeded ? result.answer_preview : result.error}
        </p>
      )}
    </li>
  );
}
