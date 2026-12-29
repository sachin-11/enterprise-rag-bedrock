"use client";

import { getBudget, getOrgStats, type Budget, type OrgStats } from "../../lib/admin";
import { Copilot } from "./Copilot";
import { Empty, formatCost, formatPercent, formatSeconds, Loaded, Section, StatCards, useResource } from "./ui";

const DAYS = 7;
const loadStats = () => getOrgStats(DAYS);

export function OverviewTab() {
  const stats = useResource(loadStats);
  const budget = useResource(getBudget);

  return (
    <>
      <Section title="Usage" description={`The last ${DAYS} days.`}>
        <Loaded resource={stats}>{(data) => <Usage stats={data} />}</Loaded>
      </Section>
      {/* Most organizations have no budget, so nothing is shown until one is known. */}
      {budget.data && budget.data.limit > 0 && <BudgetSection budget={budget.data} />}
      <Copilot />
    </>
  );
}

function BudgetSection({ budget: { limit, used, resets_on } }: { budget: Budget }) {
  // Noon avoids showing the previous day in time zones behind UTC.
  const resetDate = new Date(`${resets_on}T12:00:00`).toLocaleDateString(undefined, { day: "numeric", month: "long" });
  const share = used === null ? 0 : Math.min(used / limit, 1);
  return (
    <Section
      title="AI budget this month"
      description={`Questions stop when it is used up. It resets on ${resetDate}.`}
    >
      {used === null ? (
        <Empty>Usage can&apos;t be read right now. Questions still work.</Empty>
      ) : (
        <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
          <p className={`text-sm font-medium ${share >= 0.8 ? "text-red-700" : "text-gray-900"}`}>
            {used.toLocaleString()} of {limit.toLocaleString()} tokens used ({formatPercent(used / limit)})
          </p>
          <div aria-hidden="true" className="mt-2 h-2 overflow-hidden rounded-full bg-gray-100">
            <div
              className={`h-full rounded-full ${share >= 0.8 ? "bg-red-600" : "bg-blue-500"}`}
              style={{ width: `${share * 100}%` }}
            />
          </div>
        </div>
      )}
    </Section>
  );
}

function Usage({ stats }: { stats: OrgStats }) {
  if (stats.query_count === 0) return <Empty>No questions were asked in the last {DAYS} days.</Empty>;

  return (
    <>
      <StatCards
        stats={[
          { label: "Questions", value: stats.query_count.toLocaleString() },
          { label: "Failed", value: `${stats.error_count.toLocaleString()} (${formatPercent(stats.error_rate)})` },
          { label: "Total cost", value: formatCost(stats.total_cost) },
          {
            label: "Rated helpful",
            value:
              stats.feedback_count === 0
                ? "No ratings"
                : `${formatPercent(stats.feedback_positive_rate)} of ${stats.feedback_count}`,
          },
          { label: "Typical answer time", value: formatSeconds(stats.p50_latency_s) },
          { label: "Slowest 5% take over", value: formatSeconds(stats.p95_latency_s) },
          {
            label: "Answered from cache",
            value: `${stats.cache_hit_count.toLocaleString()} (${formatPercent(stats.cache_hit_rate)})`,
          },
          { label: "Saved by cache", value: formatCost(stats.estimated_cost_saved) },
        ]}
      />

      {stats.latency_histogram?.length > 0 && (
        <div className="mt-4 rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
          <h3 className="mb-3 text-sm font-medium text-gray-900">How long answers took</h3>
          <ul className="space-y-2">
            {stats.latency_histogram.map((bucket) => (
              <li key={bucket.label} className="flex items-center gap-3 text-xs text-gray-700">
                <span className="w-24 shrink-0">{bucket.label}</span>
                <div aria-hidden="true" className="h-4 flex-1 overflow-hidden rounded bg-gray-100">
                  <div
                    className="h-full rounded bg-blue-500"
                    style={{ width: `${Math.max(bucket.percentage * 100, bucket.count > 0 ? 2 : 0)}%` }}
                  />
                </div>
                <span className="w-20 shrink-0 text-right">
                  {bucket.count.toLocaleString()} ({formatPercent(bucket.percentage)})
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </>
  );
}
