import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, Folder, Inbox } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { ProjectInfo } from '../../types';

export interface ChannelProjectPickerPopoverProps {
  anchorEl: HTMLElement | null;
  open: boolean;
  projects: ProjectInfo[];
  currentProjectId?: string;
  busy?: boolean;
  onSelect: (projectId: string | null) => void;
  onClose: () => void;
}

function isDefaultProject(project: ProjectInfo): boolean {
  return project.is_default || project.project_id === 'default' || project.project_id === 'default_code';
}

export function ChannelProjectPickerPopover({
  anchorEl,
  open,
  projects,
  currentProjectId,
  busy = false,
  onSelect,
  onClose,
}: ChannelProjectPickerPopoverProps) {
  const { t } = useTranslation();
  const popoverRef = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState<{ top: number; left: number } | null>(null);

  const realProjects = useMemo(
    () => projects.filter((project) => !isDefaultProject(project)),
    [projects],
  );

  const normalizedCurrent = !currentProjectId || currentProjectId === 'default' || currentProjectId === 'default_code'
    ? 'default'
    : currentProjectId;

  useLayoutEffect(() => {
    if (!open || !anchorEl) {
      setPosition(null);
      return;
    }
    const updatePosition = () => {
      const rect = anchorEl.getBoundingClientRect();
      const menuWidth = 248;
      const estimatedHeight = Math.min(320, 76 + realProjects.length * 42);
      const viewportW = window.innerWidth;
      const viewportH = window.innerHeight;
      let left = rect.left;
      if (left + menuWidth > viewportW - 12) {
        left = Math.max(12, rect.right - menuWidth);
      }
      let top = rect.bottom + 6;
      if (top + estimatedHeight > viewportH - 12 && rect.top - estimatedHeight - 6 > 12) {
        top = rect.top - estimatedHeight - 6;
      }
      setPosition({ top, left });
    };
    updatePosition();
    window.addEventListener('resize', updatePosition);
    window.addEventListener('scroll', updatePosition, true);
    return () => {
      window.removeEventListener('resize', updatePosition);
      window.removeEventListener('scroll', updatePosition, true);
    };
  }, [open, anchorEl, realProjects.length]);

  useEffect(() => {
    if (!open) return;
    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (popoverRef.current?.contains(target)) return;
      if (anchorEl?.contains(target)) return;
      onClose();
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        onClose();
      }
    };
    document.addEventListener('mousedown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [open, anchorEl, onClose]);

  if (!open || !position) return null;

  return createPortal(
    <div
      ref={popoverRef}
      className="genesis-channel-project-popover"
      style={{ top: position.top, left: position.left }}
      role="menu"
      aria-label={t('genesis.channels.bindProjectTitle', { defaultValue: '关联项目工作区' })}
      data-testid="genesis-channel-project-popover"
    >
      <div className="genesis-channel-project-popover__header">
        {t('genesis.channels.bindProjectTitle', { defaultValue: '关联项目工作区' })}
      </div>
      <div className="genesis-channel-project-popover__list">
        <button
          type="button"
          role="menuitemradio"
          aria-checked={normalizedCurrent === 'default'}
          disabled={busy}
          className={`genesis-channel-project-popover__item${normalizedCurrent === 'default' ? ' is-selected' : ''}`}
          onClick={() => {
            onSelect(null);
            onClose();
          }}
          data-testid="genesis-channel-project-option-default"
        >
          <span className="genesis-channel-project-popover__icon">
            <Inbox size={14} strokeWidth={1.9} />
          </span>
          <span className="genesis-channel-project-popover__text">
            <span className="genesis-channel-project-popover__name">
              {t('genesis.channels.defaultWorkspace', { defaultValue: '默认工作区' })}
            </span>
            <span className="genesis-channel-project-popover__hint">
              {t('genesis.channels.defaultWorkspaceHint', { defaultValue: '不绑定特定项目目录' })}
            </span>
          </span>
          {normalizedCurrent === 'default' ? (
            <Check size={14} className="genesis-channel-project-popover__check" />
          ) : null}
        </button>

        {realProjects.length > 0 ? (
          <div className="genesis-channel-project-popover__divider" role="separator" />
        ) : null}

        {realProjects.map((project) => {
          const selected = normalizedCurrent === project.project_id;
          return (
            <button
              key={project.project_id}
              type="button"
              role="menuitemradio"
              aria-checked={selected}
              disabled={busy}
              className={`genesis-channel-project-popover__item${selected ? ' is-selected' : ''}`}
              onClick={() => {
                onSelect(project.project_id);
                onClose();
              }}
              data-testid={`genesis-channel-project-option-${project.project_id}`}
            >
              <span className="genesis-channel-project-popover__icon">
                <Folder size={14} strokeWidth={1.9} />
              </span>
              <span className="genesis-channel-project-popover__text">
                <span className="genesis-channel-project-popover__name">{project.name}</span>
                {project.project_dir ? (
                  <span className="genesis-channel-project-popover__hint" title={project.project_dir}>
                    {project.project_dir}
                  </span>
                ) : null}
              </span>
              {selected ? (
                <Check size={14} className="genesis-channel-project-popover__check" />
              ) : null}
            </button>
          );
        })}

        {realProjects.length === 0 ? (
          <div className="genesis-channel-project-popover__empty">
            {t('genesis.channels.noProjectsAvailable', { defaultValue: '暂无可关联的项目，可先在左侧新建项目' })}
          </div>
        ) : null}
      </div>
    </div>,
    document.body,
  );
}
