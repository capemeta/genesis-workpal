/**
 * Decoupled bridge connecting Genesis Library to ChatPanel / InputArea.
 * Uses a durable pending queue so files dispatched right before a navigation
 * switch (library -> chat or new session) are never dropped while InputArea mounts.
 */

import type { LocalFilePick } from '../../features/workspace/localFilePicker';

export interface LibraryChatPayload {
  mode: 'current' | 'new';
  picks: LocalFilePick[];
  initialPrompt?: string;
  requireNewDraft?: boolean;
}

type NavigationHandler = (payload: LibraryChatPayload) => void | boolean;
type ComposerPayload = { picks: LocalFilePick[]; textToInsert?: string; targetSessionId?: string };
type ComposerConsumer = (payload: ComposerPayload) => void;
type SessionJumpHandler = (sessionId: string) => void;

let navHandler: NavigationHandler | null = null;
let composerConsumer: ComposerConsumer | null = null;
let composerSessionId: string | null = null;
let sessionJumpHandler: SessionJumpHandler | null = null;
const pendingComposerPayloads: ComposerPayload[] = [];

export function registerLibraryNavigationHandler(handler: NavigationHandler): () => void {
  navHandler = handler;
  return () => {
    if (navHandler === handler) navHandler = null;
  };
}

export function registerLibrarySessionJumpHandler(handler: SessionJumpHandler): () => void {
  sessionJumpHandler = handler;
  return () => {
    if (sessionJumpHandler === handler) sessionJumpHandler = null;
  };
}

export function registerLibraryComposerConsumer(consumer: ComposerConsumer, sessionId: string | null = null): () => void {
  composerConsumer = consumer;
  composerSessionId = sessionId;
  if (pendingComposerPayloads.length > 0) {
    const queued = pendingComposerPayloads.splice(0, pendingComposerPayloads.length);
    for (const item of queued) {
      if (!item.targetSessionId || item.targetSessionId === sessionId) consumer(item);
      else pendingComposerPayloads.push(item);
    }
  }
  return () => {
    if (composerConsumer === consumer) {
      composerConsumer = null;
      composerSessionId = null;
    }
  };
}

export function enqueueComposerInjection(payload: ComposerPayload): void {
  if (!payload.picks.length && !payload.textToInsert) return;
  if (composerConsumer && (!payload.targetSessionId || payload.targetSessionId === composerSessionId)) {
    composerConsumer(payload);
    return;
  }
  pendingComposerPayloads.push(payload);
}

export function discardComposerInjections(targetSessionId: string): void {
  for (let index = pendingComposerPayloads.length - 1; index >= 0; index -= 1) {
    if (pendingComposerPayloads[index].targetSessionId === targetSessionId) pendingComposerPayloads.splice(index, 1);
  }
}

export function dispatchLibraryToChat(payload: LibraryChatPayload): boolean {
  if (navHandler) {
    return navHandler(payload) !== false;
  }
  if (payload.requireNewDraft) return false;
  enqueueComposerInjection({ picks: payload.picks, textToInsert: payload.initialPrompt });
  return true;
}

export function dispatchOpenSourceSession(sessionId: string): void {
  if (!sessionId) return;
  sessionJumpHandler?.(sessionId);
}

/* ---------- Digital Employee (JiuwenMate) Dispatch Bridge ---------- */

export interface ColleagueDispatchPayload {
  colleagueId: string;
  promptText?: string;
}

type ColleagueNavHandler = (payload: ColleagueDispatchPayload) => void;
type ColleagueDraftConsumer = (promptText: string) => void;

let colleagueNavHandler: ColleagueNavHandler | null = null;
let colleagueDraftConsumer: ColleagueDraftConsumer | null = null;
const pendingColleagueDrafts: string[] = [];

export function registerJiuwenMateDispatchHandler(handler: ColleagueNavHandler): () => void {
  colleagueNavHandler = handler;
  return () => {
    if (colleagueNavHandler === handler) colleagueNavHandler = null;
  };
}

export function registerJiuwenMateComposerConsumer(consumer: ColleagueDraftConsumer): () => void {
  colleagueDraftConsumer = consumer;
  if (pendingColleagueDrafts.length > 0) {
    const queued = pendingColleagueDrafts.splice(0, pendingColleagueDrafts.length);
    for (const text of queued) {
      consumer(text);
    }
  }
  return () => {
    if (colleagueDraftConsumer === consumer) colleagueDraftConsumer = null;
  };
}

export function enqueueJiuwenMateDraft(promptText: string): void {
  const cleaned = promptText.trim();
  if (!cleaned) return;
  if (colleagueDraftConsumer) {
    colleagueDraftConsumer(cleaned);
    return;
  }
  pendingColleagueDrafts.push(cleaned);
}

export function dispatchLibraryToColleague(payload: ColleagueDispatchPayload): void {
  if (payload.promptText) {
    enqueueJiuwenMateDraft(payload.promptText);
  }
  colleagueNavHandler?.(payload);
}
