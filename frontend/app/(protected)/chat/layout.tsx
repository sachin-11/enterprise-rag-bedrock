import { Suspense, type ReactNode } from "react";
import { ChatShell } from "./ChatShell";

export default function ChatLayout({ children }: { children: ReactNode }) {
  return (
    <ChatShell>
      {/* The chat reads the page's query string, which isn't known at build time. */}
      <Suspense>{children}</Suspense>
    </ChatShell>
  );
}
