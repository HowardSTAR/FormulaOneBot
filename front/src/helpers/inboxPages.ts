type Page<T> = { items: T[]; next_before: number | null };

// Newest page wins, including changed read states and rescheduled reminders.
export function mergeInbox<T extends { id: number }>(head: Page<T>, tail: Page<T>) {
  const merged = new Map<number, T>();
  for (const item of [...head.items, ...tail.items]) {
    if (!merged.has(item.id)) merged.set(item.id, item);
  }
  return { items: [...merged.values()], next_before: tail.next_before };
}
