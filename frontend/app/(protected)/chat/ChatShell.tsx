"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  createContext,
  Suspense,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent,
  type ReactNode,
} from "react";
import { ChatView } from "./ChatView";
import { ConversationSidebar } from "./ConversationSidebar";
import { SavedChat } from "./SavedChat";

interface ChatShellValue {
  /** Goes up when a chat was saved, so the sidebar reloads its list. */
  savedCount: number;
  /** Shows a chat at once; null is a new, empty one. */
  openChat: (conversationId: string | null) => void;
  /** The new chat on screen was saved as this conversation. Changes the address, not the view. */
  nameOpenChat: (conversationId: string, search: string) => void;
  notifySaved: () => void;
}

interface OpenChat {
  /** A new key gives the chat a new view, without anything from the one before. */
  key: number;
  /** The saved chat to load; null when it started as a new chat. */
  loadId: string | null;
  /** Differs from loadId once a new chat has been saved. */
  conversationId: string | null;
}

const ChatShellContext = createContext<ChatShellValue | null>(null);

export function useChatShell(): ChatShellValue {
  const value = useContext(ChatShellContext);
  if (!value) throw new Error("useChatShell must be used inside ChatShell");
  return value;
}

const chatPath = (conversationId: string | null) => (conversationId ? `/chat/${conversationId}` : "/chat");

/** For links to a chat: opens it here, unless the click asks for a new tab or window. */
export function onChatLinkClick(event: MouseEvent, open: () => void) {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  open();
}

/**
 * The sidebar next to the open chat. On small screens the sidebar is a drawer.
 *
 * The open chat is state here instead of in the pages under /chat. A page is
 * replaced only when its route has loaded, so until then a question went to the
 * chat the user had just left. It is also replaced whenever the route changes,
 * so a new chat reloaded as soon as it was saved and got its own address.
 */
export function ChatShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const urlId = pathname.match(/^\/chat\/([^/]+)/)?.[1] ?? null;
  const [seenUrlId, setSeenUrlId] = useState(urlId);
  const [chat, setChat] = useState<OpenChat>({ key: 0, loadId: urlId, conversationId: urlId });
  const [savedCount, setSavedCount] = useState(0);
  const [isDrawerOpen, setIsDrawerOpen] = useState(false);
  const openButtonRef = useRef<HTMLButtonElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);

  const closeDrawer = useCallback(() => setIsDrawerOpen(false), []);
  const notifySaved = useCallback(() => setSavedCount((n) => n + 1), []);
  const show = useCallback(
    (id: string | null) => setChat((prev) => ({ key: prev.key + 1, loadId: id, conversationId: id })),
    [],
  );

  // Back, forward and links elsewhere on the page change the address first. The
  // changes made below arrive here too, but by then that chat is already open.
  if (urlId !== seenUrlId) {
    setSeenUrlId(urlId);
    if (urlId !== chat.conversationId) show(urlId);
  }

  const openId = chat.conversationId;
  const openChat = useCallback(
    (id: string | null) => {
      setIsDrawerOpen(false);
      if (id !== null && id === openId) return;
      show(id);
      // Next.js follows the History API, so usePathname and Back keep working.
      const path = chatPath(id);
      if (window.location.pathname + window.location.search !== path) window.history.pushState(null, "", path);
    },
    [openId, show],
  );
  const nameOpenChat = useCallback((id: string, search: string) => {
    setChat((prev) => ({ ...prev, conversationId: id }));
    window.history.replaceState(null, "", chatPath(id) + search);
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
    () => ({ savedCount, openChat, nameOpenChat, notifySaved }),
    [savedCount, openChat, nameOpenChat, notifySaved],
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
              onClick={(event) => onChatLinkClick(event, () => openChat(null))}
              className="rounded-md px-2 py-2 text-sm font-medium text-blue-600 hover:bg-blue-50"
            >
              New chat
            </Link>
          </div>
          {/* The chat reads the page's query string, which isn't known at build time. */}
          <Suspense>
            {chat.loadId ? <SavedChat key={chat.key} conversationId={chat.loadId} /> : <ChatView key={chat.key} />}
          </Suspense>
          {children}
        </div>
      </div>
    </ChatShellContext.Provider>
  );
}
