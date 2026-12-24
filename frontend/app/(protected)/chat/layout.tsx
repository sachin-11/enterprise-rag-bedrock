import type { Metadata } from "next";
import { Suspense, type ReactNode } from "react";
import { ChatShell } from "./ChatShell";

export const metadata: Metadata = { title: "Chat" };

export default function ChatLayout({ children }: { children: ReactNode }) {
  return (
    <ChatShell>
      {/* The chat reads the page's query string, which isn't known at build time. */}
      <Suspense>{children}</Suspense>
    </ChatShell>
  );
}
