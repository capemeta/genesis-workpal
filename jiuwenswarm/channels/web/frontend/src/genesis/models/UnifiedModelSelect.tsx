import { type CSSProperties, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, ChevronDown } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { ModelProviderIcon } from '../../components/ModelProviderIcon';
import { useSessionStore } from '../../stores/sessionStore';
import type { ModelEntry } from '../../types';
import { GENESIS_PLATFORM_MODEL_SOURCE } from './genesisModelsApi';
import './UnifiedModelSelect.css';

export interface UnifiedModelSelectProps {
  /** Selected stable model_id (empty string means follow global default when allowed). */
  value: string;
  onChange: (modelId: string, model: ModelEntry | null) => void;
  models?: ModelEntry[];
  allowFollowGlobalDefault?: boolean;
  disabled?: boolean;
  placeholder?: string;
  size?: 'sm' | 'md';
  className?: string;
  testId?: string;
  ariaLabel?: string;
}

function modelDisplayLabel(model: ModelEntry): string {
  return (model.alias || model.model_name || model.model_id || '').trim();
}

function isUsableModel(model: ModelEntry): boolean {
  return Boolean(model.model_id?.trim() && model.model_name?.trim());
}

export function UnifiedModelSelect({
  value,
  onChange,
  models: propModels,
  allowFollowGlobalDefault = false,
  disabled = false,
  placeholder,
  size = 'md',
  className = '',
  testId = 'unified-model-select',
  ariaLabel,
}: UnifiedModelSelectProps) {
  const { t } = useTranslation();
  const storeModels = useSessionStore((state) => state.availableModels);
  const storeGroups = useSessionStore((state) => state.availableModelGroups);
  const [open, setOpen] = useState(false);
  const [menuStyle, setMenuStyle] = useState<CSSProperties | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  const usableModels = useMemo(
    () => (propModels ?? storeModels).filter(isUsableModel),
    [propModels, storeModels],
  );

  const { orgModels, personalModels, customModels } = useMemo(() => {
    const org: ModelEntry[] = [];
    const personal: ModelEntry[] = [];
    const custom: ModelEntry[] = [];
    for (const model of usableModels) {
      if (model.source === GENESIS_PLATFORM_MODEL_SOURCE) {
        if (model.genesis_meta?.resource_scope === 'user') {
          personal.push(model);
        } else {
          org.push(model);
        }
      } else {
        custom.push(model);
      }
    }
    return { orgModels: org, personalModels: personal, customModels: custom };
  }, [usableModels]);

  const globalDefaultLabel = useMemo(() => {
    const defaultGroup = storeGroups.find((group) => group.enabled !== false && group.is_default === true);
    if (defaultGroup?.routes?.length) {
      const firstRoute = defaultGroup.routes.find((route) => route.enabled !== false) ?? defaultGroup.routes[0];
      const matched = firstRoute ? usableModels.find((item) => item.model_id === firstRoute.model_id) : undefined;
      if (matched) return modelDisplayLabel(matched);
    }
    const explicit = usableModels.find((item) => item.is_default === true);
    if (explicit) return modelDisplayLabel(explicit);
    return usableModels[0] ? modelDisplayLabel(usableModels[0]) : '';
  }, [storeGroups, usableModels]);

  const selectedModel = useMemo(
    () => (value ? usableModels.find((item) => item.model_id === value || item.model_name === value) ?? null : null),
    [usableModels, value],
  );

  const updateMenuPosition = useCallback(() => {
    const trigger = triggerRef.current;
    if (!trigger) return;
    const rect = trigger.getBoundingClientRect();
    const viewportHeight = window.innerHeight;
    const viewportWidth = window.innerWidth;
    const gap = 4;
    const preferredMaxHeight = 300;
    const spaceBelow = viewportHeight - rect.bottom - gap - 12;
    const spaceAbove = rect.top - gap - 12;
    const openUpward = spaceBelow < 180 && spaceAbove > spaceBelow;
    const maxHeight = Math.max(120, Math.min(preferredMaxHeight, openUpward ? spaceAbove : spaceBelow));
    const width = Math.max(rect.width, 240);
    const left = Math.min(Math.max(8, rect.left), Math.max(8, viewportWidth - width - 8));

    if (openUpward) {
      setMenuStyle({
        position: 'fixed',
        left,
        bottom: viewportHeight - rect.top + gap,
        width,
        maxHeight,
      });
    } else {
      setMenuStyle({
        position: 'fixed',
        left,
        top: rect.bottom + gap,
        width,
        maxHeight,
      });
    }
  }, []);

  useLayoutEffect(() => {
    if (!open) {
      setMenuStyle(null);
      return;
    }
    updateMenuPosition();
    const handleReposition = () => updateMenuPosition();
    window.addEventListener('resize', handleReposition);
    window.addEventListener('scroll', handleReposition, true);
    return () => {
      window.removeEventListener('resize', handleReposition);
      window.removeEventListener('scroll', handleReposition, true);
    };
  }, [open, updateMenuPosition]);

  useEffect(() => {
    if (!open) return;
    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target as Node;
      if (rootRef.current?.contains(target) || menuRef.current?.contains(target)) {
        return;
      }
      setOpen(false);
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [open]);

  const triggerLabel = useMemo(() => {
    if (selectedModel) return modelDisplayLabel(selectedModel);
    if (!value && allowFollowGlobalDefault) {
      return globalDefaultLabel
        ? t('genesis.models.followGlobalDefaultWithName', { name: globalDefaultLabel })
        : t('genesis.models.followGlobalDefault');
    }
    if (value) return value;
    return placeholder || t('genesis.models.selectExistingModelPlaceholder');
  }, [allowFollowGlobalDefault, globalDefaultLabel, placeholder, selectedModel, t, value]);

  const orgGroupTitle = useMemo(() => {
    const tenantName = orgModels[0]?.genesis_meta?.tenant_name?.trim();
    return tenantName
      ? t('genesis.models.pickerGroupOrgWithName', { org: tenantName })
      : t('genesis.models.pickerGroupOrg');
  }, [orgModels, t]);

  const handleSelect = (modelId: string, model: ModelEntry | null) => {
    setOpen(false);
    onChange(modelId, model);
  };

  const renderGroup = (title: string, items: ModelEntry[]) => {
    if (items.length === 0) return null;
    return (
      <div className="unified-model-select__group" role="group" aria-label={title}>
        <div className="unified-model-select__group-title">{title}</div>
        {items.map((model) => {
          const id = model.model_id ?? model.model_name;
          const active = Boolean(selectedModel && selectedModel.model_id === model.model_id);
          const label = modelDisplayLabel(model);
          const subtitle =
            model.source === GENESIS_PLATFORM_MODEL_SOURCE
              ? model.genesis_meta?.provider_name || t('genesis.models.pickerBadge')
              : model.model_provider || '';
          return (
            <button
              key={id}
              type="button"
              role="option"
              aria-selected={active}
              className={`unified-model-select__option${active ? ' unified-model-select__option--active' : ''}`}
              onClick={() => handleSelect(id, model)}
              data-testid={`${testId}-option`}
              data-variant={id}
            >
              <span className="unified-model-select__option-icon" aria-hidden="true">
                <ModelProviderIcon model={model} />
              </span>
              <span className="unified-model-select__option-copy">
                <span className="unified-model-select__option-name" title={label}>
                  {label}
                </span>
                {subtitle ? <span className="unified-model-select__option-meta">{subtitle}</span> : null}
              </span>
              {active ? <Check size={14} className="unified-model-select__check" aria-hidden="true" /> : null}
            </button>
          );
        })}
      </div>
    );
  };

  return (
    <div
      ref={rootRef}
      className={`unified-model-select unified-model-select--${size}${className ? ` ${className}` : ''}`}
      data-testid={testId}
    >
      <button
        ref={triggerRef}
        type="button"
        className="unified-model-select__trigger"
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={ariaLabel}
        onClick={() => setOpen((current) => !current)}
        data-testid={`${testId}-trigger`}
      >
        {selectedModel ? (
          <span className="unified-model-select__trigger-icon" aria-hidden="true">
            <ModelProviderIcon model={selectedModel} />
          </span>
        ) : null}
        <span className="unified-model-select__trigger-label" title={triggerLabel}>
          {triggerLabel}
        </span>
        <ChevronDown
          size={14}
          className={`unified-model-select__chevron${open ? ' unified-model-select__chevron--open' : ''}`}
          aria-hidden="true"
        />
      </button>
      {open && menuStyle
        ? createPortal(
            <div
              ref={menuRef}
              className="unified-model-select__menu"
              style={menuStyle}
              role="listbox"
              data-testid={`${testId}-menu`}
            >
              {allowFollowGlobalDefault ? (
                <button
                  type="button"
                  role="option"
                  aria-selected={!value}
                  className={`unified-model-select__option unified-model-select__option--default${
                    !value ? ' unified-model-select__option--active' : ''
                  }`}
                  onClick={() => handleSelect('', null)}
                  data-testid={`${testId}-option-default`}
                >
                  <span className="unified-model-select__option-copy">
                    <span className="unified-model-select__option-name">
                      {globalDefaultLabel
                        ? t('genesis.models.followGlobalDefaultWithName', { name: globalDefaultLabel })
                        : t('genesis.models.followGlobalDefault')}
                    </span>
                  </span>
                  {!value ? <Check size={14} className="unified-model-select__check" aria-hidden="true" /> : null}
                </button>
              ) : null}
              {renderGroup(orgGroupTitle, orgModels)}
              {renderGroup(t('genesis.models.pickerGroupPersonal'), personalModels)}
              {renderGroup(t('settingsPanel.models.customModels'), customModels)}
              {usableModels.length === 0 ? (
                <div className="unified-model-select__empty">{t('settingsPanel.models.empty')}</div>
              ) : null}
            </div>,
            document.body,
          )
        : null}
    </div>
  );
}
