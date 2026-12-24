import type { EvalReportSummary } from "../lib/admin";
import MarkdownContent from "./MarkdownContent";

function formatCount(passed: number | null, total: number | null): string {
  if (passed === null || total === null) return "Not run";
  if (total === 0) return "—";
  return `${passed}/${total} (${Math.round((passed / total) * 100)}%)`;
}

export function EvalReports({ reports }: { reports: EvalReportSummary[] }) {
  return (
    <ul className="space-y-3">
      {reports.map((report) => {
        const passed = report.gate_failures.length === 0;
        return (
          <li key={report.run_id} className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
            <div className="flex flex-wrap items-center gap-2">
              <p className="text-sm font-semibold text-gray-900">{report.answer_model}</p>
              <span className="rounded bg-gray-100 px-1.5 py-0.5 text-[11px] text-gray-600">{report.dataset}</span>
              {report.is_live_model && (
                <span className="rounded bg-blue-50 px-1.5 py-0.5 text-[11px] text-blue-700">Model used in live chat</span>
              )}
              <span
                className={`ml-auto rounded px-2 py-0.5 text-xs font-medium ${
                  passed ? "bg-green-50 text-green-700" : "bg-red-50 text-red-700"
                }`}
              >
                Quality gate: {passed ? "PASS" : "FAIL"}
              </span>
            </div>

            <dl className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-4">
              {[
                { label: "Correct answers", value: formatCount(report.correct_count, report.answerable_count) },
                {
                  label: "Refused when no answer exists",
                  value: formatCount(report.refused_count, report.unanswerable_count),
                },
                { label: "Security tests", value: formatCount(report.security_passed, report.security_total) },
                {
                  label: "Median time",
                  value: report.latency_p50_seconds === null ? "—" : `${report.latency_p50_seconds.toFixed(1)}s`,
                },
              ].map((item) => (
                <div key={item.label}>
                  <dt className="text-xs text-gray-500">{item.label}</dt>
                  <dd className="mt-0.5 text-base font-semibold text-gray-900">{item.value}</dd>
                </div>
              ))}
            </dl>

            {!passed && <p className="mt-3 text-xs text-red-700">Gate failed: {report.gate_failures.join("; ")}</p>}
            {report.note && <p className="mt-2 text-xs text-gray-600">{report.note}</p>}
            <p className="mt-1 text-[11px] text-gray-400">
              {new Date(report.ran_at).toLocaleString()} · commit {report.git_commit} · graded by {report.judge_model}
            </p>

            {report.mistakes.length > 0 && (
              <details className="mt-3">
                <summary className="cursor-pointer text-xs font-medium text-gray-700">
                  Wrong answers ({report.mistakes.length})
                </summary>
                <ul className="mt-2 divide-y divide-gray-100 border-t border-gray-100">
                  {report.mistakes.map((mistake) => (
                    <li key={mistake.question} className="py-3">
                      <p className="text-sm font-medium text-gray-900">{mistake.question}</p>
                      <div className="mt-1 text-xs text-gray-600">
                        <MarkdownContent content={mistake.answer} />
                      </div>
                      <p className="mt-1 text-xs text-green-700">Expected: {mistake.reference}</p>
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </li>
        );
      })}
    </ul>
  );
}
