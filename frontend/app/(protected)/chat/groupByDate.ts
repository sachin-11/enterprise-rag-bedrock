import type { ConversationSummary } from "../../lib/conversations";

const DAY_LIMITS: [label: string, maxDaysAgo: number][] = [
  ["Today", 0],
  ["Yesterday", 1],
  ["Previous 7 days", 7],
  ["Previous 30 days", 30],
  ["Older", Infinity],
];

/** Groups chats by the day they were last used, in the reader's time zone, newest first. */
export function groupByDate(conversations: ConversationSummary[], now = new Date()) {
  const startOfDay = (date: Date) => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const today = startOfDay(now);
  const groups = DAY_LIMITS.map(([label]) => ({ label, items: [] as ConversationSummary[] }));

  const newestFirst = [...conversations].sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at));
  for (const conversation of newestFirst) {
    // Rounded because a day with a clock change isn't exactly 24 hours long.
    const daysAgo = Math.round((today - startOfDay(new Date(conversation.updated_at))) / 86_400_000);
    const index = DAY_LIMITS.findIndex(([, max]) => daysAgo <= max);
    groups[index === -1 ? groups.length - 1 : index].items.push(conversation);
  }
  return groups.filter((group) => group.items.length > 0);
}
