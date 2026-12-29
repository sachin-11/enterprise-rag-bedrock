"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { useToast } from "../../components/Toasts";
import {
  deleteConversation,
  listConversations,
  renameConversation,
  TITLE_MAX_LENGTH,
  type ConversationSummary,
} from "../../lib/conversations";
import { onChatLinkClick, useChatShell } from "./ChatShell";
import { groupByDate } from "./groupByDate";

interface ConversationSidebarProps {
  /** Only matters on small screens, where the sidebar is a drawer. */
  isOpen: boolean;
  onClose: () => void;
}

export function ConversationSidebar({ isOpen, onClose }: ConversationSidebarProps) {
  const pathname = usePathname();
  const showToast = useToast();
  const { savedCount, openChat } = useChatShell();
  const [conversations, setConversations] = useState<ConversationSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<ConversationSummary | null>(null);
  const newChatRef = useRef<HTMLAnchorElement>(null);

  // pathname changes fire load() often (every navigation between chats), so
  // overlapping requests can resolve out of order — e.g. a slow fetch from
  // the previous page landing after a newer one, clobbering fresh data with
  // stale data (this is exactly what caused a just-deleted conversation to
  // reappear). Only the response from the most recently *fired* request is
  // ever applied.
  const latestRequestId = useRef(0);

  const load = useCallback(() => {
    const requestId = ++latestRequestId.current;
    return listConversations()
      .then((data) => {
        if (latestRequestId.current !== requestId) return;
        setConversations(data);
        setError(null);
      })
      .catch((err: Error) => {
        if (latestRequestId.current === requestId) setError(err.message);
      });
  }, []);

  // Re-fetch when the route changes and when an answer was saved, which can
  // add a chat or move one to the top.
  useEffect(() => {
    void load();
  }, [pathname, savedCount, load]);

  useEffect(() => {
    if (isOpen) newChatRef.current?.focus();
  }, [isOpen]);

  const handleRename = useCallback(
    async (conversation: ConversationSummary, title: string) => {
      setRenamingId(null);
      if (!title || title === conversation.title) return;
      const id = conversation.conversation_id;
      const show = (value: string) =>
        setConversations((prev) => prev && prev.map((c) => (c.conversation_id === id ? { ...c, title: value } : c)));

      show(title);
      try {
        await renameConversation(id, title);
        await load();
      } catch (err) {
        show(conversation.title);
        setError(err instanceof Error ? err.message : "Couldn't rename this chat.");
      }
    },
    [load],
  );

  const handleDelete = useCallback(
    async (conversationId: string) => {
      await deleteConversation(conversationId);
      showToast("Chat deleted.");
      setConversations((prev) => prev && prev.filter((c) => c.conversation_id !== conversationId));
      void load();
      if (pathname === `/chat/${conversationId}`) openChat(null);
    },
    [pathname, openChat, load, showToast],
  );

  return (
    <aside
      id="chat-list"
      aria-label="Chats"
      onKeyDown={(event) => {
        if (event.key === "Escape") onClose();
      }}
      className={`absolute inset-y-0 left-0 z-30 flex w-72 max-w-[85%] shrink-0 flex-col border-r border-slate-800 bg-slate-900 transition-transform md:visible md:static md:w-64 md:translate-x-0 md:transition-none ${
        isOpen ? "translate-x-0" : "invisible -translate-x-full"
      }`}
    >
      <div className="flex items-center gap-2 p-3">
        <Link
          ref={newChatRef}
          href="/chat"
          onClick={(event) => onChatLinkClick(event, () => openChat(null))}
          className="flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-white px-3 py-2 text-sm font-medium text-slate-900 shadow-sm transition-colors hover:bg-slate-100"
        >
          <Icon path="M12 4.5v15m7.5-7.5h-15" className="h-4 w-4" />
          New chat
        </Link>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close chat list"
          className="rounded-md p-2 text-slate-300 hover:bg-slate-800 hover:text-white md:hidden"
        >
          <Icon path="M6 18 18 6M6 6l12 12" className="h-5 w-5" />
        </button>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-3">
        {error && (
          <div role="alert" className="mb-2 px-2.5 text-xs text-red-300">
            <p>{error}</p>
            <button
              type="button"
              onClick={() => {
                setError(null);
                void load();
              }}
              className="mt-1 font-medium text-slate-200 underline hover:text-white"
            >
              {conversations === null ? "Try again" : "Reload chats"}
            </button>
          </div>
        )}

        {conversations === null && !error && (
          <div role="status" aria-label="Loading chats" className="space-y-1.5 px-1 pt-2">
            {[0, 1, 2].map((i) => (
              <div key={i} className="h-9 animate-pulse rounded-md bg-slate-800" />
            ))}
          </div>
        )}

        {conversations !== null && conversations.length === 0 && (
          <p className="px-2.5 py-1 text-xs text-slate-400">No chats yet.</p>
        )}

        {conversations &&
          groupByDate(conversations).map((group) => (
            <section key={group.label} aria-label={group.label}>
              <h2 className="px-2.5 pb-1.5 pt-3 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                {group.label}
              </h2>
              <ul>
                {group.items.map((conversation) => (
                  <ChatRow
                    key={conversation.conversation_id}
                    conversation={conversation}
                    isActive={pathname === `/chat/${conversation.conversation_id}`}
                    isRenaming={renamingId === conversation.conversation_id}
                    onOpen={() => openChat(conversation.conversation_id)}
                    onStartRename={() => setRenamingId(conversation.conversation_id)}
                    onRename={(title) => void handleRename(conversation, title)}
                    onDelete={() => setDeleting(conversation)}
                  />
                ))}
              </ul>
            </section>
          ))}
      </div>

      {deleting && (
        <ConfirmDialog
          title="Delete this chat?"
          confirmLabel="Delete"
          busyLabel="Deleting…"
          onConfirm={() => handleDelete(deleting.conversation_id)}
          onClose={() => setDeleting(null)}
        >
          “{deleting.title}” and all its messages will be deleted. This can&apos;t be undone.
        </ConfirmDialog>
      )}
    </aside>
  );
}

interface ChatRowProps {
  conversation: ConversationSummary;
  isActive: boolean;
  isRenaming: boolean;
  onOpen: () => void;
  onStartRename: () => void;
  onRename: (title: string) => void;
  onDelete: () => void;
}

const ROW_BUTTON = "rounded p-1.5 text-slate-400 hover:bg-slate-700 hover:text-slate-100";

function ChatRow({ conversation, isActive, isRenaming, onOpen, onStartRename, onRename, onDelete }: ChatRowProps) {
  if (isRenaming) {
    return (
      <li className="py-0.5">
        <RenameInput title={conversation.title} onDone={onRename} />
      </li>
    );
  }

  return (
    <li
      className={`group relative flex items-center rounded-md pr-1 text-sm transition-colors ${
        isActive ? "bg-slate-800 text-white" : "text-slate-300 hover:bg-slate-800/60 hover:text-slate-100"
      }`}
    >
      {isActive && <span className="absolute -left-2 top-1/2 h-4 w-0.5 -translate-y-1/2 rounded-full bg-blue-500" />}
      <Link
        href={`/chat/${conversation.conversation_id}`}
        title={conversation.title}
        aria-current={isActive ? "page" : undefined}
        onClick={(event) => onChatLinkClick(event, onOpen)}
        className="min-w-0 flex-1 truncate rounded-md py-2 pl-2.5 pr-1"
      >
        {conversation.title}
      </Link>
      {/* Shown on hover and keyboard focus, and always where there is no hover. */}
      <span className="flex shrink-0 opacity-0 transition-opacity group-focus-within:opacity-100 group-hover:opacity-100 [@media(hover:none)]:opacity-100">
        <button type="button" onClick={onStartRename} aria-label={`Rename chat “${conversation.title}”`} title="Rename" className={ROW_BUTTON}>
          <Icon
            path="m16.862 4.487 1.687-1.688a1.875 1.875 0 1 1 2.652 2.652L6.832 19.82a4.5 4.5 0 0 1-1.897 1.13l-2.685.8.8-2.685a4.5 4.5 0 0 1 1.13-1.897L16.863 4.487Z"
            className="h-3.5 w-3.5"
          />
        </button>
        <button type="button" onClick={onDelete} aria-label={`Delete chat “${conversation.title}”`} title="Delete" className={ROW_BUTTON}>
          <Icon
            path="M14.74 9l-.346 9m-4.788 0L9.26 9m9.968-3.21c.342.052.682.107 1.022.166m-1.022-.165L18.16 19.673a2.25 2.25 0 0 1-2.244 2.077H8.084a2.25 2.25 0 0 1-2.244-2.077L4.772 5.79m14.456 0a48.108 48.108 0 0 0-3.478-.397m-12 .562c.34-.059.68-.114 1.022-.165m0 0a48.11 48.11 0 0 1 3.478-.397m7.5 0v-.916c0-1.18-.91-2.164-2.09-2.201a51.964 51.964 0 0 0-3.32 0c-1.18.037-2.09 1.022-2.09 2.201v.916m7.5 0a48.667 48.667 0 0 0-7.5 0"
            className="h-3.5 w-3.5"
          />
        </button>
      </span>
    </li>
  );
}

/** Enter or leaving the field saves; Escape keeps the old title. */
function RenameInput({ title, onDone }: { title: string; onDone: (title: string) => void }) {
  const [value, setValue] = useState(title);
  const inputRef = useRef<HTMLInputElement>(null);
  // Closing the field also blurs it, which must not save a second time.
  const isDone = useRef(false);

  useEffect(() => {
    inputRef.current?.focus();
    inputRef.current?.select();
  }, []);

  const finish = (result: string) => {
    if (isDone.current) return;
    isDone.current = true;
    onDone(result);
  };

  return (
    <input
      ref={inputRef}
      value={value}
      maxLength={TITLE_MAX_LENGTH}
      aria-label="Chat title"
      onChange={(event) => setValue(event.target.value)}
      onBlur={() => finish(value.trim())}
      onKeyDown={(event) => {
        event.stopPropagation();
        // Enter also confirms a word in some keyboards (Hindi, Chinese, Japanese).
        if (event.key === "Enter" && !event.nativeEvent.isComposing) finish(value.trim());
        if (event.key === "Escape") finish(title);
      }}
      className="w-full rounded-md border border-blue-500 bg-slate-800 px-2 py-1.5 text-sm text-white focus:outline-none focus:ring-1 focus:ring-blue-500"
    />
  );
}

function Icon({ path, className }: { path: string; className: string }) {
  return (
    <svg aria-hidden="true" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" strokeWidth={2} stroke="currentColor" className={className}>
      <path strokeLinecap="round" strokeLinejoin="round" d={path} />
    </svg>
  );
}
