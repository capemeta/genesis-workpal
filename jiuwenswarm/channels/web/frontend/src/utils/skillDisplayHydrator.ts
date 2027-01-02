import { webRequest } from '../services/webClient';
import { useSessionStore } from '../stores/sessionStore';

let inflightHydration: Promise<void> | null = null;

/**
 * Lazily hydrate the canonical-name -> display_name skill map once when a
 * composer chip or user message bubble needs localized skill titles before
 * the user opens the skill picker.
 */
export function ensureSkillDisplayNamesHydrated(): void {
  const store = useSessionStore.getState();
  if (store.skillDisplayNamesHydrated || inflightHydration) return;
  inflightHydration = webRequest<{ skills?: Array<{ name?: unknown; display_name?: unknown }> }>(
    'skills.list',
    { with_installed: true },
    { timeoutMs: 15_000 },
  )
    .then((data) => {
      useSessionStore.getState().registerSkillDisplayNames(data?.skills ?? []);
    })
    .catch(() => {
      // Best-effort display enrichment; keep canonical skill slug fallback on failure.
    })
    .finally(() => {
      inflightHydration = null;
    });
}
