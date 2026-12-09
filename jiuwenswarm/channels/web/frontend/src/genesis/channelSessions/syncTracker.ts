export interface ChannelSessionSyncSnapshot {
  message_count?: number;
  last_message_at?: string | number | null;
  last_user_message_at?: string | number | null;
  is_processing?: boolean;
  history_size?: number | null;
}

export function buildChannelSessionSyncSignature(snapshot: ChannelSessionSyncSnapshot): string {
  const historySize =
    typeof snapshot.history_size === 'number' && Number.isFinite(snapshot.history_size)
      ? String(snapshot.history_size)
      : '';
  const messageCount =
    typeof snapshot.message_count === 'number' && Number.isFinite(snapshot.message_count)
      ? String(snapshot.message_count)
      : '';
  const lastMessageAt =
    snapshot.last_message_at !== null && snapshot.last_message_at !== undefined
      ? String(snapshot.last_message_at)
      : '';
  const lastUserMessageAt =
    snapshot.last_user_message_at !== null && snapshot.last_user_message_at !== undefined
      ? String(snapshot.last_user_message_at)
      : '';
  const processing = snapshot.is_processing ? '1' : '0';
  return `${historySize}|${messageCount}|${lastMessageAt}|${lastUserMessageAt}|${processing}`;
}

export function shouldTriggerChannelHistorySync(
  previousSignature: string | null,
  nextSignature: string,
  options?: { forceSync?: boolean },
): boolean {
  if (options?.forceSync) {
    return true;
  }
  if (!previousSignature) {
    return false;
  }
  return previousSignature !== nextSignature;
}
