/**
 * Open chat message attachments (MediaItem) in the right-side preview panel.
 *
 * Bridges user/assistant MediaItem cards into the same ArtifactExpandedPanel
 * preview pipeline (and Electron desktop browser for HTML/MD) used by
 * assistant deliverables and session assets.
 */

import { isEnterprise } from '../../edition';
import type { ArtifactItem } from '../../components/ArtifactsPanel/artifactCollection';
import { registerPreviewableArtifact } from '../../components/ArtifactsPanel/artifactPreviewRegistry';
import { openFileInDesktopBrowser } from '../../features/desktopBrowserFile';
import { displayFileName, type SessionAsset } from '../../features/sessionAssets/sessionAssets';
import { openSingleAgentPanel } from '../../features/singleAgentPanelState';
import { openArtifactPanel } from '../../features/teamPanelState';
import { appendRuntimeScopeQuery } from '../../services/runtimeScope';
import { uploadFileUrl } from '../../services/uploadFileUrl';
import { useChatStore } from '../../stores/chatStore';
import { useSessionStore } from '../../stores/sessionStore';
import type { MediaItem } from '../../types/message';
import { getFileIdentityKey } from '../../utils/fileDownloadDedup';

export interface MediaPreviewContext {
  sessionId?: string | null;
  sessionAssets?: readonly SessionAsset[];
}

function buildInlineDataUrl(item: MediaItem, mimeType?: string): string | undefined {
  const raw = (item.base64Data || item.base64_data || '').trim();
  if (!raw) return undefined;
  if (raw.startsWith('data:')) return raw;
  return `data:${mimeType || 'application/octet-stream'};base64,${raw}`;
}

/**
 * Build a preview/download URL for a session attachment or asset path.
 *
 * Includes `session_id` so the local web server can verify explicitly attached
 * desktop files (which may live outside workspace_root) against the session's
 * registered assets/history, and appends enterprise runtime scope when needed.
 */
export function buildSessionPreviewRawUrl(path: string, sessionId?: string | null): string | undefined {
  const trimmedPath = path.trim();
  if (!trimmedPath) return undefined;
  const trimmedSessionId = sessionId?.trim() || '';

  if (isEnterprise()) {
    const direct = uploadFileUrl(trimmedPath);
    if (direct) return direct;
    if (!trimmedSessionId) return undefined;
    const query = new URLSearchParams({ path: trimmedPath, session_id: trimmedSessionId });
    appendRuntimeScopeQuery(query);
    return `/file-api/raw-file?${query.toString()}`;
  }

  const query = new URLSearchParams({ path: trimmedPath });
  if (trimmedSessionId) {
    query.set('session_id', trimmedSessionId);
  }
  return `/file-api/raw-file?${query.toString()}`;
}

function resolveAttachmentPath(item: MediaItem, sessionAssets?: readonly SessionAsset[]): string {
  const direct = item.path?.trim();
  if (direct) return direct;
  const clientId = item.clientId?.trim();
  if (clientId && sessionAssets?.length) {
    const matched = sessionAssets.find(asset => asset.client_id === clientId && asset.path?.trim());
    if (matched?.path?.trim()) return matched.path.trim();
  }
  return '';
}

export function canPreviewMediaItem(item: MediaItem, sessionAssets?: readonly SessionAsset[]): boolean {
  if (resolveAttachmentPath(item, sessionAssets)) return true;
  if (item.url?.trim()) return true;
  if (item.base64Data?.trim() || item.base64_data?.trim()) return true;
  return false;
}

export function resolveMediaItemArtifact(
  item: MediaItem,
  context?: MediaPreviewContext,
): ArtifactItem | null {
  const path = resolveAttachmentPath(item, context?.sessionAssets);
  const pathLeaf = path ? path.split(/[\\/]/).pop() || '' : '';
  const filename = (item.filename || pathLeaf || 'file').trim() || 'file';
  const name = item.displayName
    ? displayFileName({ name: item.displayName, path: filename || path })
    : filename;
  const mimeType = (item.mimeType || item.mime_type || '').trim() || undefined;
  const size = item.sizeBytes ?? item.size_bytes;

  const downloadUrl = path
    ? buildSessionPreviewRawUrl(path, context?.sessionId)
    : item.url?.trim() || buildInlineDataUrl(item, mimeType);

  if (!path && !downloadUrl) return null;

  const id = `file:${getFileIdentityKey({
    name,
    path: path || undefined,
    download_url: downloadUrl,
  })}`;

  return {
    id,
    name,
    ...(size !== undefined ? { size } : {}),
    ...(mimeType ? { mimeType } : {}),
    ...(downloadUrl ? { downloadUrl } : {}),
    ...(path ? { path } : {}),
    source: 'message',
  };
}

export function openMediaItemInRightPanel(
  item: MediaItem,
  context?: MediaPreviewContext,
): boolean {
  const sessionId = context?.sessionId ?? useChatStore.getState().activeSessionId;
  const artifact = resolveMediaItemArtifact(item, {
    sessionId,
    sessionAssets: context?.sessionAssets,
  });
  if (!artifact) return false;

  if (openFileInDesktopBrowser({ name: artifact.name, download_url: artifact.downloadUrl })) {
    return true;
  }

  registerPreviewableArtifact(artifact);
  const mode = useSessionStore.getState().runtimes[sessionId ?? '']?.mode ?? 'agent';
  if (mode === 'team' || mode === 'auto_harness') {
    openArtifactPanel(artifact.id);
    return true;
  }
  openSingleAgentPanel('artifacts', artifact.id);
  return true;
}
