/**
 * Unified local file actions (open with OS default app, reveal in folder, download)
 * across Electron desktop shell, pywebview desktop shell, and local web server.
 */

import { isEnterprise } from '../../edition';
import { needsGatewayResource, downloadGatewayResource } from '../../features/webui/client/GatewayResources';
import { executeDesktopSave, saveBlobWithResult, type DesktopSaveApiResult } from '../../utils/desktopSave';
import { artifactDownloadUrl } from '../../components/ArtifactsPanel/filePreviewModel';
import { openLibraryEntry, revealLibraryEntry } from '../library/libraryApi';

export interface LocalActionArtifact {
  id: string;
  name: string;
  path?: string;
  downloadUrl?: string;
  mimeType?: string;
}

export interface LocalFileActionResult {
  ok: boolean;
  error?: string;
}

type DesktopSaveWindow = Window & {
  pywebview?: {
    api?: {
      download_file?: (url: string, filename: string) => DesktopSaveApiResult;
      open_local_file?: (
        filePath: string,
      ) => Promise<{ ok: boolean; path?: string; error?: string }> | { ok: boolean; path?: string; error?: string };
      show_item_in_folder?: (
        filePath: string,
      ) => Promise<{ ok: boolean; path?: string; error?: string }> | { ok: boolean; path?: string; error?: string };
    };
  };
};

/**
 * Whether local OS file actions ("Open locally" / "Show in folder") are meaningful
 * for this artifact in the current runtime. Enterprise multi-tenant web deployments
 * run on remote servers where server-side Explorer/Finder makes no sense unless inside
 * a desktop shell.
 */
export function canUseLocalFileActions(artifact: Pick<LocalActionArtifact, 'path'> | null | undefined): boolean {
  const filePath = artifact?.path?.trim();
  if (!filePath) return false;
  if (typeof window === 'undefined') return false;
  if (window.jiuwenDesktop?.openLocalFile || window.jiuwenDesktop?.showItemInFolder) return true;
  if (window.pywebview?.api?.open_local_file || window.pywebview?.api?.show_item_in_folder) return true;
  if (isEnterprise()) return false;
  return true;
}

export async function openArtifactLocally(artifact: Pick<LocalActionArtifact, 'path'>): Promise<LocalFileActionResult> {
  const filePath = artifact.path?.trim();
  if (!filePath) return { ok: false, error: 'missing_path' };

  try {
    if (typeof window !== 'undefined' && window.jiuwenDesktop?.openLocalFile) {
      const res = await window.jiuwenDesktop.openLocalFile(filePath);
      return { ok: Boolean(res?.ok), error: res?.error };
    }
    const pyApi = typeof window !== 'undefined' ? (window as DesktopSaveWindow).pywebview?.api : undefined;
    if (pyApi?.open_local_file) {
      const res = await pyApi.open_local_file(filePath);
      return { ok: Boolean(res?.ok), error: res?.error };
    }
    if (!isEnterprise()) {
      const res = await openLibraryEntry('artifact', filePath);
      return { ok: Boolean(res?.ok) };
    }
    return { ok: false, error: 'unsupported_environment' };
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : 'open_failed' };
  }
}

export async function revealArtifactInFolder(
  artifact: Pick<LocalActionArtifact, 'path'>,
): Promise<LocalFileActionResult> {
  const filePath = artifact.path?.trim();
  if (!filePath) return { ok: false, error: 'missing_path' };

  try {
    if (typeof window !== 'undefined' && window.jiuwenDesktop?.showItemInFolder) {
      const res = await window.jiuwenDesktop.showItemInFolder(filePath);
      return { ok: Boolean(res?.ok), error: res?.error };
    }
    const pyApi = typeof window !== 'undefined' ? (window as DesktopSaveWindow).pywebview?.api : undefined;
    if (pyApi?.show_item_in_folder) {
      const res = await pyApi.show_item_in_folder(filePath);
      return { ok: Boolean(res?.ok), error: res?.error };
    }
    if (!isEnterprise()) {
      const res = await revealLibraryEntry('artifact', filePath);
      return { ok: Boolean(res?.ok) };
    }
    return { ok: false, error: 'unsupported_environment' };
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : 'reveal_failed' };
  }
}

function blobToDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === 'string') resolve(reader.result);
      else reject(new Error('data_url_encode_failed'));
    };
    reader.onerror = () => reject(reader.error ?? new Error('data_url_encode_failed'));
    reader.readAsDataURL(blob);
  });
}

/**
 * Saves binary bytes via a native OS "Save As..." directory picker:
 * - Electron desktop: `dialog.showSaveDialog` via `pywebview.api.download_file(dataUrl, filename)` (atomic write + reveals in Explorer/Finder)
 * - Chromium browser: `window.showSaveFilePicker` (with fallback to standard download)
 */
export async function saveBinaryFileWithDialog(
  bytes: ArrayBuffer | Uint8Array,
  filename: string,
  mimeType = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
): Promise<'saved' | 'cancelled' | 'failed'> {
  const blobPart = bytes instanceof Uint8Array ? new Uint8Array(bytes) : bytes;
  const blob = new Blob([blobPart], { type: mimeType });
  const pywebviewApi = typeof window !== 'undefined' ? (window as DesktopSaveWindow).pywebview?.api : undefined;
  if (pywebviewApi?.download_file) {
    try {
      const dataUrl = await blobToDataUrl(blob);
      return await executeDesktopSave(() => pywebviewApi.download_file!(dataUrl, filename));
    } catch {
      return 'failed';
    }
  }
  const result = await saveBlobWithResult(blob, filename, { preferBrowserFilePicker: true });
  return result.outcome;
}

export async function downloadArtifactFile(
  artifact: Pick<LocalActionArtifact, 'name' | 'path' | 'downloadUrl'>,
): Promise<'saved' | 'cancelled' | 'failed'> {
  const downloadUrl = artifactDownloadUrl(artifact);
  if (!downloadUrl) return 'failed';

  if (needsGatewayResource(downloadUrl)) {
    try {
      await downloadGatewayResource(downloadUrl, artifact.name || 'download');
      return 'saved';
    } catch {
      return 'failed';
    }
  }

  const pywebviewApi = typeof window !== 'undefined' ? (window as DesktopSaveWindow).pywebview?.api : undefined;
  if (pywebviewApi?.download_file) {
    return executeDesktopSave(() => pywebviewApi.download_file!(downloadUrl, artifact.name || 'download'));
  }

  const hasBrowserPicker =
    typeof window !== 'undefined' &&
    typeof (window as Window & { showSaveFilePicker?: unknown }).showSaveFilePicker === 'function';
  if (hasBrowserPicker) {
    try {
      const resp = await fetch(downloadUrl, { credentials: 'same-origin', cache: 'no-store' });
      if (!resp.ok) return 'failed';
      const blob = await resp.blob();
      const result = await saveBlobWithResult(blob, artifact.name || 'download', { preferBrowserFilePicker: true });
      return result.outcome;
    } catch {
      // Fall back to direct browser download below.
    }
  }

  const link = document.createElement('a');
  link.href = downloadUrl;
  link.download = artifact.name || '';
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  return 'saved';
}
