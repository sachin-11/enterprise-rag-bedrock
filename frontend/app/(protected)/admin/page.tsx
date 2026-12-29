"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { useAuth } from "../../context/AuthProvider";
import { ErrorsTab } from "./ErrorsTab";
import { OverviewTab } from "./OverviewTab";
import { QualityTab } from "./QualityTab";
import { TeamTab } from "./TeamTab";
import { TicketsTab } from "./TicketsTab";

const TABS = [
  { id: "overview", label: "Overview", Content: OverviewTab },
  { id: "quality", label: "Quality", Content: QualityTab },
  { id: "errors", label: "Errors", Content: ErrorsTab },
  { id: "tickets", label: "Tickets", Content: TicketsTab },
  { id: "team", label: "Team", Content: TeamTab },
] as const;

export default function AdminPage() {
  return (
    <Suspense>
      <AdminTabs />
    </Suspense>
  );
}

function AdminTabs() {
  const { user } = useAuth();
  const router = useRouter();
  const requested = useSearchParams().get("tab");
  const current = TABS.find((tab) => tab.id === requested)?.id ?? "overview";
  // A tab loads when first opened, then stays mounted: going back to it is
  // instant and keeps what was typed there.
  const [opened, setOpened] = useState<string[]>([current]);
  if (!opened.includes(current)) setOpened([...opened, current]);

  useEffect(() => {
    if (user && !user.is_admin) router.replace("/chat");
  }, [user, router]);

  if (!user?.is_admin) return null;

  return (
    <main className="min-h-0 flex-1 overflow-y-auto px-4 py-8 sm:px-6">
      <div className="mx-auto w-full max-w-5xl">
        <h1 className="text-xl font-semibold text-gray-900">Admin</h1>
        <p className="mt-1 text-sm text-gray-600">Workspace: {user.tenant_id}</p>

        <nav aria-label="Admin sections" className="mb-6 mt-5 flex gap-1 overflow-x-auto border-b border-gray-200">
          {TABS.map((tab) => (
            <Link
              key={tab.id}
              href={tab.id === "overview" ? "/admin" : `/admin?tab=${tab.id}`}
              scroll={false}
              aria-current={current === tab.id ? "page" : undefined}
              className={`shrink-0 border-b-2 px-4 py-2.5 text-sm font-medium transition-colors focus-visible:-outline-offset-2 ${
                current === tab.id
                  ? "border-blue-600 text-blue-700"
                  : "border-transparent text-gray-600 hover:border-gray-300 hover:text-gray-900"
              }`}
            >
              {tab.label}
            </Link>
          ))}
        </nav>

        {TABS.filter((tab) => opened.includes(tab.id)).map(({ id, Content }) => (
          <div key={id} hidden={current !== id}>
            <Content />
          </div>
        ))}
      </div>
    </main>
  );
}
