/**
 * Unified Workbench deliverable file card aligned with Genesis Library's TaskArtifactsView visual design.
 * Compact single-row layout with inline high-frequency actions (preview, download) on the right
 * and an overflow menu ("...") when more than 3 actions are available.
 */

import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import {
  CheckCircle2,
  Download,
  ExternalLink,
  Eye,
  FolderOpen,
  FolderPlus,
  Loader2,
  MessageSquarePlus,
  MoreHorizontal,
} from 'lucide-react';
import { FileIcon, resolveFileIconType } from '../../components/FileIcon';
import { toast } from '../../components/ui/Toast/toastStore';
import { isEnterprise } from '../../edition';
import {
  appendInlinePreviewParam,
  archiveAutomationArtifactToLibraryApi,
  buildAutomationArtifactDownloadUrl,
  openWorkbenchSessionLocalFileApi,
} from './workbenchApi';

export interface WorkbenchFilePreviewTarget {
  filename: string;
  filePath: string;
  downloadUrl: string;
  previewUrl: string;
  sizeBytes?: number;
  subtitle?: string;
  historyOnly: boolean;
  wbSessionId?: string;
}

export interface WorkbenchFileCardProps {
  filename: string;
  filePath: string;
  sizeBytes?: number;
  fileExists?: boolean;
  badgeText?: string;
  badgeVariant?: 'api' | 'ui' | 'default';
  subtitle?: string;
  appName?: string;
  canArchive?: boolean;
  onHandoffToTaskSpace?: () => void | Promise<void>;
  onPreview?: (target: WorkbenchFilePreviewTarget) => void;
  children?: ReactNode;
  historicalDownloadUrl?: string;
}

interface CardActionItem {
  id: string;
  label: string;
  title?: string;
  ariaLabel: string;
  group: 'primary' | 'workflow' | 'system';
  icon: ReactNode;
  active?: boolean;
  busy?: boolean;
  testId?: string;
  variant?: string;
  onClick: () => void;
}

interface OverflowMenuPosition {
  right: number;
  top?: number;
  bottom?: number;
}

export interface OpenWorkbenchLocalFileOptions {
  wbSessionId?: string;
  onError?: (errorMessage?: string) => void;
}

type PywebviewOpenFileWindow = Window & {
  pywebview?: {
    api?: {
      open_local_file?: (
        filePath: string,
      ) => Promise<{ ok: boolean; error?: string }> | { ok: boolean; error?: string };
    };
  };
};

export async function openWorkbenchLocalFile(
  filePath: string,
  downloadUrl: string,
  options?: OpenWorkbenchLocalFileOptions,
): Promise<boolean> {
  const cleanPath = (filePath || '').trim();
  if (cleanPath && typeof window !== 'undefined') {
    if (window.jiuwenDesktop?.openLocalFile) {
      try {
        const res = await window.jiuwenDesktop.openLocalFile(cleanPath);
        if (res?.ok) return true;
        options?.onError?.(res?.error);
        return false;
      } catch (err) {
        options?.onError?.(err instanceof Error ? err.message : undefined);
        return false;
      }
    }
    const pyOpen = (window as PywebviewOpenFileWindow).pywebview?.api?.open_local_file;
    if (pyOpen) {
      try {
        const res = await pyOpen(cleanPath);
        if (res?.ok) return true;
        options?.onError?.(res?.error);
        return false;
      } catch (err) {
        options?.onError?.(err instanceof Error ? err.message : undefined);
        return false;
      }
    }
    if (!isEnterprise() && options?.wbSessionId) {
      try {
        const res = await openWorkbenchSessionLocalFileApi(options.wbSessionId, cleanPath);
        if (res?.ok) return true;
        options?.onError?.();
        return false;
      } catch (err) {
        options?.onError?.(err instanceof Error ? err.message : undefined);
        return false;
      }
    }
  }
  if (downloadUrl) {
    window.open(downloadUrl, '_blank', 'noopener,noreferrer');
    return true;
  }
  options?.onError?.();
  return false;
}

export function triggerWorkbenchFileDownload(downloadUrl: string, filename: string): void {
  if (!downloadUrl) return;
  if (window.jiuwenDesktop?.downloadFile) {
    void window.jiuwenDesktop.downloadFile(downloadUrl, filename).catch(() => {
      const anchor = document.createElement('a');
      anchor.href = downloadUrl;
      anchor.download = filename;
      anchor.click();
    });
    return;
  }
  const anchor = document.createElement('a');
  anchor.href = downloadUrl;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
}

function formatFileSizeCompact(bytes?: number): string {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes <= 0) return '';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes >= 100 * 1024 ? 0 : 1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function extractExtensionLabel(filename: string): string {
  const clean = (filename || '').trim();
  const dot = clean.lastIndexOf('.');
  if (dot <= 0 || dot >= clean.length - 1) return 'FILE';
  return clean.slice(dot + 1, dot + 7).toUpperCase();
}

export function WorkbenchFileCard({
  filename,
  filePath,
  sizeBytes,
  fileExists,
  badgeText,
  badgeVariant = 'default',
  subtitle,
  appName = '',
  canArchive = true,
  onHandoffToTaskSpace,
  onPreview,
  children,
  historicalDownloadUrl,
}: WorkbenchFileCardProps) {
  const { t } = useTranslation();
  const [archiving, setArchiving] = useState(false);
  const [archivedPath, setArchivedPath] = useState<string | null>(null);
  const [handingOff, setHandingOff] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [menuPos, setMenuPos] = useState<OverflowMenuPosition | null>(null);
  const moreBtnRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);

  const missing = fileExists === false;
  const iconType = resolveFileIconType(filename || filePath);
  const extLabel = extractExtensionLabel(filename);
  const sizeLabel = formatFileSizeCompact(sizeBytes);
  const historyOnly = historicalDownloadUrl !== undefined;
  const downloadUrl = historicalDownloadUrl ?? (filePath ? buildAutomationArtifactDownloadUrl(filePath) : '');
  const previewUrl = downloadUrl ? appendInlinePreviewParam(downloadUrl) : '';
  const canPreview = !missing && Boolean(onPreview && previewUrl);
  const canDownload = !missing && Boolean(downloadUrl);
  const canOpenExternal = !missing && Boolean(filePath) && !historyOnly;
  const canReveal = !missing && Boolean(filePath) && !historyOnly;
  const canArchiveNow = !missing && canArchive && Boolean(filePath);
  const canHandoffNow = !missing && Boolean(onHandoffToTaskSpace);

  const handleOpen = () => {
    if (!canOpenExternal) return;
    openWorkbenchLocalFile(filePath, downloadUrl);
  };

  const handlePreview = () => {
    if (!canPreview || !onPreview) return;
    onPreview({
      filename,
      filePath,
      downloadUrl,
      previewUrl,
      sizeBytes,
      subtitle: [sizeLabel, subtitle].filter(Boolean).join(' · ') || appName || undefined,
      historyOnly,
    });
  };

  const handleDownload = () => {
    if (!canDownload) return;
    triggerWorkbenchFileDownload(downloadUrl, filename);
  };

  const handleRevealInFolder = () => {
    if (!canReveal) return;
    if (window.jiuwenDesktop?.showItemInFolder) {
      void window.jiuwenDesktop.showItemInFolder(filePath);
    } else {
      toast.open({ content: t('workbenchFileCard.pathToast', { path: filePath }), variant: 'info' });
    }
  };

  const handleArchive = async () => {
    if (!canArchiveNow || archiving) return;
    setArchiving(true);
    try {
      const res = await archiveAutomationArtifactToLibraryApi({
        file_path: filePath,
        app_name: appName,
      });
      setArchivedPath(res.item.path);
      toast.open({ content: t('workbenchFileCard.archivedToast', { path: res.item.path }), variant: 'success' });
    } catch (err) {
      toast.open({
        content: err instanceof Error ? err.message : t('workbenchFileCard.archiveFailed'),
        variant: 'error',
      });
    } finally {
      setArchiving(false);
    }
  };

  const handleHandoff = async () => {
    if (!canHandoffNow || !onHandoffToTaskSpace || handingOff) return;
    setHandingOff(true);
    try {
      await onHandoffToTaskSpace();
    } finally {
      setHandingOff(false);
    }
  };

  // Build only genuinely available actions — never render dead/disabled ghost buttons.
  const primaryActions: CardActionItem[] = [];
  if (canPreview) {
    primaryActions.push({
      id: 'preview',
      label: t('workbenchLightbox.previewFile'),
      ariaLabel: t('workbenchLightbox.previewFileAria', { filename }),
      group: 'primary',
      icon: <Eye size={15} />,
      testId: 'workbench-file-card-preview',
      onClick: handlePreview,
    });
  } else if (canOpenExternal) {
    primaryActions.push({
      id: 'open',
      label: t('workbenchFileCard.openLocally'),
      ariaLabel: t('workbenchFileCard.openLocallyAria', { filename }),
      group: 'primary',
      icon: <ExternalLink size={15} />,
      onClick: handleOpen,
    });
  }
  if (canDownload) {
    primaryActions.push({
      id: 'download',
      label: t('workbenchFileCard.download'),
      ariaLabel: t('workbenchFileCard.downloadAria', { filename }),
      group: 'primary',
      icon: <Download size={15} />,
      testId: 'workbench-file-card-download',
      onClick: handleDownload,
    });
  }

  const secondaryActions: CardActionItem[] = [];
  if (canHandoffNow) {
    secondaryActions.push({
      id: 'handoff',
      label: t('workbenchFileCard.handoff'),
      title: t('workbenchFileCard.handoffHint'),
      ariaLabel: t('workbenchFileCard.handoff'),
      group: 'workflow',
      icon: handingOff ? <Loader2 size={14} className="gwb-spin" /> : <MessageSquarePlus size={14} />,
      busy: handingOff,
      onClick: () => void handleHandoff(),
    });
  }
  if (canArchiveNow) {
    secondaryActions.push({
      id: 'archive',
      label: archivedPath ? t('workbenchFileCard.archived') : t('workbenchFileCard.archive'),
      title: archivedPath ? t('workbenchFileCard.archivedToast', { path: archivedPath }) : t('workbenchFileCard.archive'),
      ariaLabel: t('workbenchFileCard.archiveAria', { filename }),
      group: 'workflow',
      icon: archiving ? (
        <Loader2 size={14} className="gwb-spin" />
      ) : archivedPath ? (
        <CheckCircle2 size={14} />
      ) : (
        <FolderPlus size={14} />
      ),
      active: Boolean(archivedPath),
      busy: archiving,
      testId: 'workbench-artifact-archive',
      variant: filename,
      onClick: () => void handleArchive(),
    });
  }
  if (canOpenExternal && canPreview) {
    secondaryActions.push({
      id: 'open',
      label: t('workbenchFileCard.openLocally'),
      ariaLabel: t('workbenchFileCard.openLocallyAria', { filename }),
      group: 'system',
      icon: <ExternalLink size={14} />,
      onClick: handleOpen,
    });
  }
  if (canReveal) {
    secondaryActions.push({
      id: 'reveal',
      label: t('workbenchFileCard.revealInFolder'),
      ariaLabel: t('workbenchFileCard.revealInFolderAria', { filename }),
      group: 'system',
      icon: <FolderOpen size={14} />,
      onClick: handleRevealInFolder,
    });
  }

  const collapseOverflow = primaryActions.length + secondaryActions.length > 3;
  const inlineActions = collapseOverflow ? primaryActions : [...primaryActions, ...secondaryActions];
  const overflowActions = collapseOverflow ? secondaryActions : [];
  const overflowBusy = overflowActions.some((action) => action.busy);

  useLayoutEffect(() => {
    if (!menuOpen || !moreBtnRef.current) {
      setMenuPos(null);
      return;
    }
    const rect = moreBtnRef.current.getBoundingClientRect();
    const estimatedHeight = overflowActions.length * 34 + 22;
    const spaceBelow = window.innerHeight - rect.bottom;
    const flipUp = spaceBelow < estimatedHeight + 12 && rect.top > estimatedHeight + 12;
    const right = Math.max(8, window.innerWidth - rect.right);
    setMenuPos(
      flipUp
        ? { right, bottom: Math.max(8, window.innerHeight - rect.top + 6) }
        : { right, top: Math.max(8, rect.bottom + 6) },
    );
  }, [menuOpen, overflowActions.length]);

  useEffect(() => {
    if (!menuOpen) return;
    const closeMenu = () => setMenuOpen(false);
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (moreBtnRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setMenuOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        setMenuOpen(false);
      }
    };
    document.addEventListener('pointerdown', onPointerDown);
    window.addEventListener('keydown', onKeyDown, true);
    window.addEventListener('scroll', closeMenu, true);
    window.addEventListener('resize', closeMenu);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      window.removeEventListener('keydown', onKeyDown, true);
      window.removeEventListener('scroll', closeMenu, true);
      window.removeEventListener('resize', closeMenu);
    };
  }, [menuOpen]);

  const hasBothOverflowGroups =
    overflowActions.some((a) => a.group === 'workflow') &&
    overflowActions.some((a) => a.group === 'system');

  const overflowMenuNode =
    menuOpen && menuPos && overflowActions.length > 0 ? (
      <div
        ref={menuRef}
        className="gwb-file-card__menu"
        role="menu"
        aria-label={t('workbenchFileCard.moreActions')}
        data-testid="workbench-file-card-menu"
        style={{
          right: `${menuPos.right}px`,
          ...(menuPos.top !== undefined ? { top: `${menuPos.top}px` } : {}),
          ...(menuPos.bottom !== undefined ? { bottom: `${menuPos.bottom}px` } : {}),
        }}
      >
        {overflowActions.map((action, idx) => {
          const showDivider =
            hasBothOverflowGroups &&
            idx > 0 &&
            action.group === 'system' &&
            overflowActions[idx - 1].group !== 'system';
          return (
            <div key={action.id}>
              {showDivider ? <div className="gwb-file-card__menu-sep" role="separator" /> : null}
              <button
                type="button"
                role="menuitem"
                className={`gwb-file-card__menu-item${action.active ? ' is-done' : ''}`}
                disabled={action.busy}
                title={action.title || action.label}
                aria-label={action.ariaLabel}
                data-testid={action.testId}
                data-variant={action.variant}
                onClick={() => {
                  setMenuOpen(false);
                  action.onClick();
                }}
              >
                <span className="gwb-file-card__menu-icon" aria-hidden="true">
                  {action.icon}
                </span>
                <span className="gwb-file-card__menu-label">{action.label}</span>
              </button>
            </div>
          );
        })}
      </div>
    ) : null;

  return (
    <div
      className={`gwb-file-card${missing ? ' gwb-file-card--missing' : ''}${menuOpen ? ' is-menu-open' : ''}`}
      data-testid="workbench-file-card"
    >
      <div className="gwb-file-card__row">
        <button
          type="button"
          className="gwb-file-card__identity"
          disabled={missing || (!canPreview && !canOpenExternal)}
          title={
            missing
              ? t('workbenchLightbox.fileMissing')
              : canPreview
                ? t('workbenchLightbox.clickToPreview', { filename })
                : t('workbenchLightbox.clickToOpen', { filename })
          }
          onClick={canPreview ? handlePreview : handleOpen}
        >
          <span className="gwb-file-card__icon" aria-hidden="true">
            <FileIcon iconType={iconType} size={30} />
          </span>
          <span className="gwb-file-card__meta">
            <span className="gwb-file-card__name">{filename}</span>
            <span className="gwb-file-card__sub">
              <span className="gwb-file-card__ext">{extLabel}</span>
              {sizeLabel ? <span>{sizeLabel}</span> : null}
              {badgeText ? (
                <span className={`gwb-file-card__badge gwb-file-card__badge--${badgeVariant}`}>
                  {badgeText}
                </span>
              ) : null}
              {missing ? (
                <span className="gwb-file-card__missing-tag">{t('workbenchFileCard.missingTag')}</span>
              ) : null}
            </span>
            {subtitle ? (
              <span className="gwb-file-card__summary" title={subtitle}>
                {subtitle}
              </span>
            ) : null}
          </span>
        </button>

        {inlineActions.length > 0 || overflowActions.length > 0 ? (
          <div className="gwb-file-card__actions">
            {inlineActions.map((action) => (
              <button
                key={action.id}
                type="button"
                className={`gwb-file-card__icon-btn${action.id === 'preview' ? ' gwb-file-card__icon-btn--primary' : ''}${action.active ? ' is-done' : ''}`}
                disabled={action.busy}
                title={action.title || action.label}
                aria-label={action.ariaLabel}
                data-testid={action.testId}
                data-variant={action.variant}
                onClick={action.onClick}
              >
                {action.icon}
              </button>
            ))}

            {overflowActions.length > 0 ? (
              <button
                ref={moreBtnRef}
                type="button"
                className={`gwb-file-card__icon-btn${menuOpen ? ' is-open' : ''}`}
                title={t('workbenchFileCard.moreActions')}
                aria-label={t('workbenchFileCard.moreActions')}
                aria-haspopup="menu"
                aria-expanded={menuOpen}
                data-testid="workbench-file-card-more"
                onClick={() => setMenuOpen((prev) => !prev)}
              >
                {overflowBusy ? <Loader2 size={15} className="gwb-spin" /> : <MoreHorizontal size={15} />}
              </button>
            ) : null}
          </div>
        ) : null}
      </div>

      {children ? <div className="gwb-file-card__extra">{children}</div> : null}

      {overflowMenuNode && typeof document !== 'undefined'
        ? createPortal(overflowMenuNode, document.body)
        : overflowMenuNode}
    </div>
  );
}
