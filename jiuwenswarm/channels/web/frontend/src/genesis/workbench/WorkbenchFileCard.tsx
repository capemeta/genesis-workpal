/**
 * Unified Workbench deliverable file card aligned with Genesis Library's TaskArtifactsView visual design.
 * Features colorful FileIcon badges, real file size metadata, and full action set:
 * open, handoff to task space, download, archive to library, and reveal in folder.
 */

import { useState, type ReactNode } from 'react';
import {
  CheckCircle2,
  Download,
  ExternalLink,
  FolderOpen,
  FolderPlus,
  Loader2,
  MessageSquarePlus,
} from 'lucide-react';
import { FileIcon, resolveFileIconType } from '../../components/FileIcon';
import { toast } from '../../components/ui/Toast/toastStore';
import {
  archiveAutomationArtifactToLibraryApi,
  buildAutomationArtifactDownloadUrl,
} from './workbenchApi';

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
  children?: ReactNode;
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
  children,
}: WorkbenchFileCardProps) {
  const [archiving, setArchiving] = useState(false);
  const [archivedPath, setArchivedPath] = useState<string | null>(null);
  const [handingOff, setHandingOff] = useState(false);

  const missing = fileExists === false;
  const iconType = resolveFileIconType(filename || filePath);
  const extLabel = extractExtensionLabel(filename);
  const sizeLabel = formatFileSizeCompact(sizeBytes);
  const downloadUrl = filePath ? buildAutomationArtifactDownloadUrl(filePath) : '';

  const handleOpen = () => {
    if (missing || !filePath) return;
    if (window.jiuwenDesktop?.openLocalFile) {
      void window.jiuwenDesktop.openLocalFile(filePath);
    } else if (downloadUrl) {
      window.open(downloadUrl, '_blank', 'noopener,noreferrer');
    }
  };

  const handleDownload = () => {
    if (missing || !downloadUrl) return;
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
  };

  const handleRevealInFolder = () => {
    if (missing || !filePath) return;
    if (window.jiuwenDesktop?.showItemInFolder) {
      void window.jiuwenDesktop.showItemInFolder(filePath);
    } else {
      toast.open({ content: `文件路径：${filePath}`, variant: 'info' });
    }
  };

  const handleArchive = async () => {
    if (missing || !filePath || archiving) return;
    setArchiving(true);
    try {
      const res = await archiveAutomationArtifactToLibraryApi({
        file_path: filePath,
        app_name: appName,
      });
      setArchivedPath(res.item.path);
      toast.open({ content: `已归档至资料库：${res.item.path}`, variant: 'success' });
    } catch (err) {
      toast.open({
        content: err instanceof Error ? err.message : '存入资料库失败',
        variant: 'error',
      });
    } finally {
      setArchiving(false);
    }
  };

  const handleHandoff = async () => {
    if (missing || !onHandoffToTaskSpace || handingOff) return;
    setHandingOff(true);
    try {
      await onHandoffToTaskSpace();
    } finally {
      setHandingOff(false);
    }
  };

  return (
    <div
      className={`gwb-file-card${missing ? ' gwb-file-card--missing' : ''}`}
      data-testid="workbench-file-card"
    >
      <div className="gwb-file-card__top">
        <button
          type="button"
          className="gwb-file-card__identity"
          disabled={missing}
          title={missing ? '原文件已移动或删除' : `点击打开「${filename}」`}
          onClick={handleOpen}
        >
          <span className="gwb-file-card__icon" aria-hidden="true">
            <FileIcon iconType={iconType} size={32} />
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
              {missing ? <span className="gwb-file-card__missing-tag">原文件已移动</span> : null}
            </span>
            {subtitle ? <span className="gwb-file-card__summary">{subtitle}</span> : null}
          </span>
        </button>
      </div>

      {children ? <div className="gwb-file-card__extra">{children}</div> : null}

      <div className="gwb-file-card__toolbar">
        {onHandoffToTaskSpace ? (
          <button
            type="button"
            className="gwb-file-card__handoff-btn"
            disabled={missing || handingOff}
            title="携带该文件进入主任务空间，继续生成 PPT、报告或深度分析"
            onClick={() => void handleHandoff()}
          >
            {handingOff ? <Loader2 size={12} className="gwb-spin" /> : <MessageSquarePlus size={12} />}
            <span>引入对话</span>
          </button>
        ) : (
          <span />
        )}

        <div className="gwb-file-card__icon-actions">
          <button
            type="button"
            className="gwb-file-card__icon-btn"
            disabled={missing}
            title="打开文件"
            aria-label={`打开「${filename}」`}
            onClick={handleOpen}
          >
            <ExternalLink size={14} />
          </button>
          <button
            type="button"
            className="gwb-file-card__icon-btn"
            disabled={missing || !downloadUrl}
            title="下载文件"
            aria-label={`下载「${filename}」`}
            onClick={handleDownload}
          >
            <Download size={14} />
          </button>
          {canArchive ? (
            <button
              type="button"
              className={`gwb-file-card__icon-btn${archivedPath ? ' is-done' : ''}`}
              disabled={missing || archiving}
              title={archivedPath ? `已存入资料库：${archivedPath}` : '存入资料库'}
              aria-label={`将「${filename}」存入资料库`}
              data-testid="workbench-artifact-archive"
              data-variant={filename}
              onClick={() => void handleArchive()}
            >
              {archiving ? (
                <Loader2 size={14} className="gwb-spin" />
              ) : archivedPath ? (
                <CheckCircle2 size={14} />
              ) : (
                <FolderPlus size={14} />
              )}
            </button>
          ) : null}
          <button
            type="button"
            className="gwb-file-card__icon-btn"
            disabled={missing}
            title="打开所在文件夹"
            aria-label={`打开「${filename}」所在文件夹`}
            onClick={handleRevealInFolder}
          >
            <FolderOpen size={14} />
          </button>
        </div>
      </div>
    </div>
  );
}
