"use client";

import { getOrgStats, type OrgStats } from "../../lib/admin";
import { Copilot } from "./Copilot";
import { Empty, formatCost, formatPercent, formatSeconds, Loaded, Section, StatCards, useResource } from "./ui";

const DAYS = 7;
const loadStats = () => getOrgStats(DAYS);

export function OverviewTab() {
  const stats = useResource(loadStats);

  return (
    <>
      <Section title="Usage" description={`The last ${DAYS} days.`}>
        <Loaded resource={stats}>{(data) => <Usage stats={data} />}</Loaded>
      </Section>
      <Copilot />
    </>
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
