import {
  fetchColleagueArtifacts,
  fetchLibraryList,
  fetchLibraryTree,
  fetchTaskArtifacts,
  type ArtifactsResponse,
  type CategoryCounts,
  type ColleagueArtifactsResponse,
  type LibraryCategory,
  type LibraryItem,
  type LibraryOrigin,
  type LibraryTreeResponse,
  type TrashItem,
} from './libraryApi';

export interface LibraryListResponse {
  view: string;
  path: string;
  items: LibraryItem[] | TrashItem[];
  category_counts?: CategoryCounts;
}

interface CacheEntry<T> {
  data: T;
  fetchedAt: number;
}

export const LIBRARY_FRESH_TTL_MS = 20_000;

let treeCache: CacheEntry<LibraryTreeResponse> | null = null;
const taskArtifactsCache = new Map<string, CacheEntry<ArtifactsResponse>>();
const colleagueArtifactsCache = new Map<string, CacheEntry<ColleagueArtifactsResponse>>();
const libraryListCache = new Map<string, CacheEntry<LibraryListResponse>>();

let inFlightTree: Promise<LibraryTreeResponse> | null = null;
const inFlightTaskArtifacts = new Map<string, Promise<ArtifactsResponse>>();
const inFlightColleagueArtifacts = new Map<string, Promise<ColleagueArtifactsResponse>>();
const inFlightLibraryLists = new Map<string, Promise<LibraryListResponse>>();

export function makeTaskArtifactsKey(params: {
  q?: string;
  category?: LibraryCategory;
  favoritesOnly?: boolean;
  includeIntermediate?: boolean;
}): string {
  return JSON.stringify([
    (params.q || '').trim(),
    params.category || 'all',
    Boolean(params.favoritesOnly),
    Boolean(params.includeIntermediate),
  ]);
}

export function makeColleagueArtifactsKey(params: {
  colleagueId?: string;
  channel?: string;
  flow?: 'output' | 'imports' | 'all';
  category?: LibraryCategory;
  q?: string;
  favoritesOnly?: boolean;
}): string {
  return JSON.stringify([
    params.colleagueId || '',
    params.channel || 'all',
    params.flow || 'output',
    params.category || 'all',
    (params.q || '').trim(),
    Boolean(params.favoritesOnly),
  ]);
}

export function makeLibraryListKey(params: {
  path?: string;
  view?: 'folder' | 'recent' | 'favorites' | 'trash';
  q?: string;
  category?: LibraryCategory;
  origin?: LibraryOrigin;
}): string {
  return JSON.stringify([
    params.view || 'folder',
    params.path || '',
    (params.q || '').trim(),
    params.category || 'all',
    params.origin || 'all',
  ]);
}

export function isCacheFresh(entry: CacheEntry<unknown> | null | undefined, ttlMs = LIBRARY_FRESH_TTL_MS): boolean {
  if (!entry) return false;
  return Date.now() - entry.fetchedAt < ttlMs;
}

export function peekTreeCache(): CacheEntry<LibraryTreeResponse> | null {
  return treeCache;
}

export function peekTaskArtifactsCache(key: string): CacheEntry<ArtifactsResponse> | null {
  return taskArtifactsCache.get(key) ?? null;
}

export function peekColleagueArtifactsCache(key: string): CacheEntry<ColleagueArtifactsResponse> | null {
  return colleagueArtifactsCache.get(key) ?? null;
}

export function peekLibraryListCache(key: string): CacheEntry<LibraryListResponse> | null {
  return libraryListCache.get(key) ?? null;
}

export function loadTreeCached(options: { force?: boolean } = {}): Promise<LibraryTreeResponse> {
  if (!options.force && isCacheFresh(treeCache)) {
    return Promise.resolve(treeCache!.data);
  }
  if (!options.force && inFlightTree) {
    return inFlightTree;
  }
  const req = fetchLibraryTree()
    .then((data) => {
      treeCache = { data, fetchedAt: Date.now() };
      return data;
    })
    .finally(() => {
      if (inFlightTree === req) inFlightTree = null;
    });
  inFlightTree = req;
  return req;
}

export function loadTaskArtifactsCached(
  params: {
    q?: string;
    category?: LibraryCategory;
    favoritesOnly?: boolean;
    includeIntermediate?: boolean;
  },
  options: { force?: boolean } = {},
): Promise<ArtifactsResponse> {
  const key = makeTaskArtifactsKey(params);
  const existing = taskArtifactsCache.get(key);
  if (!options.force && isCacheFresh(existing)) {
    return Promise.resolve(existing!.data);
  }
  if (!options.force && inFlightTaskArtifacts.has(key)) {
    return inFlightTaskArtifacts.get(key)!;
  }
  const req = fetchTaskArtifacts(params)
    .then((data) => {
      taskArtifactsCache.set(key, { data, fetchedAt: Date.now() });
      return data;
    })
    .finally(() => {
      if (inFlightTaskArtifacts.get(key) === req) {
        inFlightTaskArtifacts.delete(key);
      }
    });
  inFlightTaskArtifacts.set(key, req);
  return req;
}

export function loadColleagueArtifactsCached(
  params: {
    colleagueId?: string;
    channel?: string;
    flow?: 'output' | 'imports' | 'all';
    category?: LibraryCategory;
    q?: string;
    favoritesOnly?: boolean;
  },
  options: { force?: boolean } = {},
): Promise<ColleagueArtifactsResponse> {
  const key = makeColleagueArtifactsKey(params);
  const existing = colleagueArtifactsCache.get(key);
  if (!options.force && isCacheFresh(existing)) {
    return Promise.resolve(existing!.data);
  }
  if (!options.force && inFlightColleagueArtifacts.has(key)) {
    return inFlightColleagueArtifacts.get(key)!;
  }
  const req = fetchColleagueArtifacts(params)
    .then((data) => {
      colleagueArtifactsCache.set(key, { data, fetchedAt: Date.now() });
      return data;
    })
    .finally(() => {
      if (inFlightColleagueArtifacts.get(key) === req) {
        inFlightColleagueArtifacts.delete(key);
      }
    });
  inFlightColleagueArtifacts.set(key, req);
  return req;
}

export function loadLibraryListCached(
  params: {
    path?: string;
    view?: 'folder' | 'recent' | 'favorites' | 'trash';
    q?: string;
    category?: LibraryCategory;
    origin?: LibraryOrigin;
  },
  options: { force?: boolean } = {},
): Promise<LibraryListResponse> {
  const key = makeLibraryListKey(params);
  const existing = libraryListCache.get(key);
  if (!options.force && isCacheFresh(existing)) {
    return Promise.resolve(existing!.data);
  }
  if (!options.force && inFlightLibraryLists.has(key)) {
    return inFlightLibraryLists.get(key)!;
  }
  const req = fetchLibraryList(params)
    .then((data) => {
      libraryListCache.set(key, { data, fetchedAt: Date.now() });
      return data;
    })
    .finally(() => {
      if (inFlightLibraryLists.get(key) === req) {
        inFlightLibraryLists.delete(key);
      }
    });
  inFlightLibraryLists.set(key, req);
  return req;
}

export function invalidateLibraryCaches(
  scope: 'all' | 'tree' | 'list' | 'taskArtifacts' | 'colleagueArtifacts' = 'all',
): void {
  if (scope === 'all' || scope === 'tree') {
    treeCache = null;
  }
  if (scope === 'all' || scope === 'list') {
    libraryListCache.clear();
  }
  if (scope === 'all' || scope === 'taskArtifacts') {
    taskArtifactsCache.clear();
  }
  if (scope === 'all' || scope === 'colleagueArtifacts') {
    colleagueArtifactsCache.clear();
  }
}
