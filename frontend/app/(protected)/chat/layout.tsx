import type { Metadata } from "next";
import type { ReactNode } from "react";
import { ChatShell } from "./ChatShell";

export const metadata: Metadata = { title: "Chat" };

export default function ChatLayout({ children }: { children: ReactNode }) {
  return <ChatShell>{children}</ChatShell>;
}
