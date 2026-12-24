"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ConversationSidebar } from "./ConversationSidebar";

interface ChatShellValue {
  /** Changes when the user asks for a new chat; used as the key of the /chat view. */
  newChatKey: number;
  /** Goes up when a chat was saved, so the sidebar reloads its list. */
  savedCount: number;
  startNewChat: () => void;
  notifySaved: () => void;
}

const ChatShellContext = createContext<ChatShellValue | null>(null);

export function useChatShell(): ChatShellValue {
  const value = useContext(ChatShellContext);
  if (!value) throw new Error("useChatShell must be used inside ChatShell");
  return value;
}

/** The sidebar next to the open chat. On small screens the sidebar is a drawer. */
export function ChatShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [newChatKey, setNewChatKey] = useState(0);
  const [savedCount, setSavedCount] = useState(0);
  const [isDrawerOpen, setIsDrawerOpen] = useState(false);
  const openButtonRef = useRef<HTMLButtonElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);

  const closeDrawer = useCallback(() => setIsDrawerOpen(false), []);
  const notifySaved = useCallback(() => setSavedCount((n) => n + 1), []);
  // The link alone does nothing when the page is already /chat, for example
  // while a first answer is streaming. The new key replaces that view.
  const startNewChat = useCallback(() => {
    setNewChatKey((n) => n + 1);
    setIsDrawerOpen(false);
  }, []);

  useEffect(() => setIsDrawerOpen(false), [pathname]);

  useEffect(() => {
    // The drawer covers the chat, so the chat must not take focus meanwhile.
    if (!isDrawerOpen) return;
    const content = contentRef.current;
    content?.setAttribute("inert", "");
    const openButton = openButtonRef.current;
    const wide = window.matchMedia("(min-width: 768px)");
    wide.addEventListener("change", closeDrawer);
    return () => {
      wide.removeEventListener("change", closeDrawer);
      content?.removeAttribute("inert");
      openButton?.focus();
    };
  }, [isDrawerOpen, closeDrawer]);

  const value = useMemo(
    () => ({ newChatKey, savedCount, startNewChat, notifySaved }),
    [newChatKey, savedCount, startNewChat, notifySaved],
  );

  return (
    <ChatShellContext.Provider value={value}>
      <div className="relative flex min-h-0 flex-1 overflow-hidden">
        <ConversationSidebar isOpen={isDrawerOpen} onClose={closeDrawer} />
        {isDrawerOpen && (
          <div aria-hidden="true" onClick={closeDrawer} className="absolute inset-0 z-20 bg-slate-900/50 md:hidden" />
        )}
        <div ref={contentRef} className="flex min-w-0 flex-1 flex-col">
          <div className="flex items-center justify-between border-b border-gray-200 bg-white px-3 py-1.5 md:hidden">
            <button
              ref={openButtonRef}
              type="button"
              onClick={() => setIsDrawerOpen(true)}
              aria-expanded={isDrawerOpen}
              aria-controls="chat-list"
              className="flex items-center gap-2 rounded-md px-2 py-2 text-sm font-medium text-gray-700 hover:bg-gray-100"
            >
              <svg aria-hidden="true" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" strokeWidth={2} stroke="currentColor" className="h-5 w-5">
                <path strokeLinecap="round" d="M4 6h16M4 12h16M4 18h16" />
              </svg>
              Chats
            </button>
            <Link
              href="/chat"
              onClick={startNewChat}
              className="rounded-md px-2 py-2 text-sm font-medium text-blue-600 hover:bg-blue-50"
            >
              New chat
            </Link>
          </div>
          {children}
        </div>
      </div>
    </ChatShellContext.Provider>
  );
}
