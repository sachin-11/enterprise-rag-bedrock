"use client";

import { useChatShell } from "./ChatShell";
import { ChatView } from "./ChatView";

export default function NewChatPage() {
  const { newChatKey } = useChatShell();
  return <ChatView key={newChatKey} />;
}
