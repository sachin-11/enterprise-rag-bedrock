/** Placeholder with the shape of a conversation, shown while one loads. */
export function ChatSkeleton() {
  return (
    <div role="status" aria-label="Loading conversation" className="mx-auto flex w-full max-w-2xl flex-col gap-5 px-4 py-6">
      {[0, 1].map((turn) => (
        <div key={turn} className="flex flex-col gap-5">
          <div className="h-10 w-1/2 animate-pulse self-end rounded-2xl bg-blue-100" />
          <div className="w-3/4 space-y-2 rounded-2xl border border-gray-200 bg-white p-4 shadow-sm">
            <div className="h-2.5 w-full animate-pulse rounded bg-gray-200" />
            <div className="h-2.5 w-5/6 animate-pulse rounded bg-gray-200" />
            <div className="h-2.5 w-2/3 animate-pulse rounded bg-gray-200" />
          </div>
        </div>
      ))}
    </div>
  );
}
