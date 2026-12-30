import {
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { createPortal } from 'react-dom';
import { Check, ChevronDown, ChevronRight, Plus } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { ModelProviderIcon } from '../../components/ModelProviderIcon';
import { useSessionStore } from '../../stores/sessionStore';
import type { ModelEntry } from '../../types';
import { useGenesisAuthStore } from '../auth/useGenesisAuthStore';
import {
  shouldHideLocalCustomModels,
  useGovernanceStatus,
} from '../governance/governanceStatus';
import {
  GENESIS_PLATFORM_MODEL_SOURCE,
  type GenesisEnterpriseModel,
  isGenesisPersonalModel,
} from './genesisModelsApi';
import { GenesisBillingPills } from './GenesisBillingPills';
import { useGenesisModelsStore } from './useGenesisModelsStore';
import './UnifiedModelSelect.css';

export type ModelCapabilityFilter =
  | 'chat'
  | 'vision'
  | 'audio'
  | 'video'
  | 'visual_gen'
  | 'video_gen'
  | 'topic';

export interface UnifiedModelExtraOption {
  /** Stable identifier passed to onChange (e.g. mm_<uuid> for dedicated multimodal models). */
  id: string;
  label: string;
  subtitle?: string;
  title?: string;
  badge?: string;
  /** True when the entry originates from multimodal catalogue rather than main model pool. */
  isDedicated?: boolean;
  /** Optional matched capabilities for filtering. */
  capabilities?: string[];
  /** Underlying ModelEntry if available for icon rendering. */
  model?: ModelEntry;
}

export interface UnifiedModelSelectProps {
  /** Selected stable model_id (empty string means follow global default or empty option when allowed). */
  value: string;
  onChange: (modelId: string, model: ModelEntry | null, extra?: UnifiedModelExtraOption | null) => void;
  models?: ModelEntry[];
  /** Extra options (e.g. dedicated multimodal models) merged into the picker. */
  extraOptions?: UnifiedModelExtraOption[];
  /** Filter & prioritize models by target capability. */
  capabilityFilter?: ModelCapabilityFilter;
  /** Include Genesis dedicated vision/image/video models from useGenesisModelsStore. */
  includeGenesisMediaModels?: boolean;
  allowFollowGlobalDefault?: boolean;
  /** Optional explicit empty/disabled option (e.g. "Do not use vision model"). */
  emptyOptionLabel?: string;
  /** Sticky bottom action for adding a custom manual model configuration. */
  onAddCustomModel?: () => void;
  addCustomModelLabel?: string;
  disabled?: boolean;
  placeholder?: string;
  size?: 'sm' | 'md';
  className?: string;
  testId?: string;
  ariaLabel?: string;
}

interface SelectableItem {
  id: string;
  label: string;
  subtitle: string;
  badges: Array<{ text: string; variant?: 'default' | 'recommended' | 'dedicated' }>;
  group: 'org' | 'personal' | 'custom' | 'other';
  model: ModelEntry | null;
  extra: UnifiedModelExtraOption | null;
  isUnverified?: boolean;
}

const LIGHTWEIGHT_TOPIC_PATTERN = /(flash|mini|lite|haiku|turbo|small|fast)/i;

function modelDisplayLabel(model: ModelEntry): string {
  return (model.alias || model.model_name || model.model_id || '').trim();
}

function isUsableModel(model: ModelEntry): boolean {
  return Boolean(model.model_id?.trim() && model.model_name?.trim());
}

function genesisCatalogToModelEntry(item: GenesisEnterpriseModel, tenantName: string): ModelEntry {
  return {
    model_id: `genesis_${item.id}`,
    alias: item.display_name,
    model_name: item.id,
    api_base: '',
    api_key: '',
    model_provider: 'OpenAI',
    source: GENESIS_PLATFORM_MODEL_SOURCE,
    read_only: true,
    is_default: false,
    genesis_meta: {
      gateway_model_id: item.id,
      provider_code: item.provider_code,
      provider_name: item.provider_name,
      resource_scope: isGenesisPersonalModel(item) ? 'user' : 'tenant',
      model_type: item.model_type ?? 'chat',
      is_org_default: item.is_default && !isGenesisPersonalModel(item),
      is_personal_default: item.is_default && isGenesisPersonalModel(item),
      supports_stream: item.supports_stream,
      supports_tools: item.supports_tools,
      capabilities: item.capabilities ?? [],
      supports_multimodal: item.supports_multimodal,
      supports_vision_input: item.supports_vision_input,
      supports_audio_input: item.supports_audio_input,
      supports_audio_output: item.supports_audio_output,
      supports_video_input: item.supports_video_input,
      supports_reference_image: item.supports_reference_image,
      context_window: item.context_window,
      max_input_tokens: item.max_input_tokens,
      max_output_tokens: item.max_output_tokens,
      supports_reasoning: item.supports_reasoning,
      reasoning_mode: item.reasoning_mode,
      tenant_name: tenantName,
      billing_badge: item.billing_badge ?? null,
    },
  };
}

function matchesCapability(model: ModelEntry, filter: ModelCapabilityFilter): 'matched' | 'other' | 'exclude' {
  const isGenesis = model.source === GENESIS_PLATFORM_MODEL_SOURCE;
  const meta = model.genesis_meta;
  const mtype = meta?.model_type ?? 'chat';
  const caps = new Set((meta?.capabilities ?? []).map((item) => item.toLowerCase()));

  if (filter === 'chat' || filter === 'topic') {
    if (isGenesis && mtype !== 'chat') return 'exclude';
    return 'matched';
  }
  if (filter === 'visual_gen') {
    if (isGenesis) {
      return mtype === 'image' || caps.has('image') ? 'matched' : 'exclude';
    }
    return 'other';
  }
  if (filter === 'video_gen') {
    if (isGenesis) {
      return mtype === 'video' || caps.has('video') ? 'matched' : 'exclude';
    }
    return 'other';
  }
  if (filter === 'vision') {
    if (isGenesis) {
      if (mtype === 'image' || mtype === 'video') return 'exclude';
      if (mtype === 'vision' || meta?.supports_vision_input === true || caps.has('vision')) {
        return 'matched';
      }
      return 'other';
    }
    return 'matched';
  }
  if (filter === 'audio') {
    if (isGenesis) {
      if (mtype === 'image' || mtype === 'video') return 'exclude';
      if (meta?.supports_audio_input === true || caps.has('audio') || caps.has('asr')) {
        return 'matched';
      }
      return 'other';
    }
    return 'matched';
  }
  if (filter === 'video') {
    if (isGenesis) {
      if (mtype === 'image' || mtype === 'video') return 'exclude';
      if (meta?.supports_video_input === true || caps.has('video')) {
        return 'matched';
      }
      return 'other';
    }
    return 'matched';
  }
  return 'matched';
}

export function UnifiedModelSelect({
  value,
  onChange,
  models: propModels,
  extraOptions = [],
  capabilityFilter,
  includeGenesisMediaModels = false,
  allowFollowGlobalDefault = false,
  emptyOptionLabel,
  onAddCustomModel,
  addCustomModelLabel,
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
  const genesisAuthenticated = useGenesisAuthStore((state) => state.authenticated);
  const governanceStatus = useGovernanceStatus();
  const hideLocalCustomModels = shouldHideLocalCustomModels(governanceStatus);
  const genesisInitialized = useGenesisModelsStore((state) => state.initialized);
  const genesisCatalogModels = useGenesisModelsStore((state) => state.models);
  const genesisTenantName = useGenesisModelsStore((state) => state.tenantName);
  const fetchGenesisCatalog = useGenesisModelsStore((state) => state.fetchCatalog);

  useEffect(() => {
    if (includeGenesisMediaModels && genesisAuthenticated && !genesisInitialized) {
      void fetchGenesisCatalog();
    }
  }, [fetchGenesisCatalog, genesisAuthenticated, genesisInitialized, includeGenesisMediaModels]);

  const [open, setOpen] = useState(false);
  const [showOtherModels, setShowOtherModels] = useState(false);
  const [focusedIndex, setFocusedIndex] = useState(-1);
  const [menuStyle, setMenuStyle] = useState<CSSProperties | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  const usableModels = useMemo(() => {
    const base = (propModels ?? storeModels).filter(isUsableModel);
    if (!includeGenesisMediaModels || genesisCatalogModels.length === 0) {
      return base;
    }
    const existingIds = new Set(base.map((item) => item.model_id));
    const merged = [...base];
    for (const gm of genesisCatalogModels) {
      const runtimeId = `genesis_${gm.id}`;
      if (!existingIds.has(runtimeId)) {
        merged.push(genesisCatalogToModelEntry(gm, genesisTenantName));
        existingIds.add(runtimeId);
      }
    }
    return merged;
  }, [genesisCatalogModels, genesisTenantName, includeGenesisMediaModels, propModels, storeModels]);

  const buildModelBadges = useCallback(
    (model: ModelEntry): SelectableItem['badges'] => {
      const badges: SelectableItem['badges'] = [];
      const meta = model.genesis_meta;
      const mtype = meta?.model_type ?? 'chat';
      if (capabilityFilter === 'topic') {
        const name = modelDisplayLabel(model);
        if (LIGHTWEIGHT_TOPIC_PATTERN.test(name)) {
          badges.push({ text: t('genesis.models.recommendedBadge'), variant: 'recommended' });
        }
      } else if (model.source === GENESIS_PLATFORM_MODEL_SOURCE) {
        if (mtype === 'image') {
          badges.push({ text: t('genesis.models.capImageGen') });
        } else if (mtype === 'video') {
          badges.push({ text: t('genesis.models.capVideoGen') });
        } else {
          if (meta?.supports_vision_input || mtype === 'vision') {
            badges.push({ text: t('genesis.models.capVision') });
          }
          if (meta?.supports_audio_input) {
            badges.push({ text: t('genesis.models.capAudio') });
          }
          if (meta?.supports_video_input) {
            badges.push({ text: t('genesis.models.capVideo') });
          }
        }
      }
      return badges;
    },
    [capabilityFilter, t],
  );

  const { orgItems, personalItems, customItems, otherItems, allItems } = useMemo(() => {
    const org: SelectableItem[] = [];
    const personal: SelectableItem[] = [];
    const custom: SelectableItem[] = [];
    const other: SelectableItem[] = [];

    for (const extra of extraOptions) {
      custom.push({
        id: extra.id,
        label: extra.label,
        subtitle: extra.subtitle || '',
        badges: extra.badge ? [{ text: extra.badge, variant: extra.isDedicated ? 'dedicated' : 'default' }] : [],
        group: 'custom',
        model: extra.model ?? null,
        extra,
      });
    }

    for (const model of usableModels) {
      const id = model.model_id ?? model.model_name;
      const label = modelDisplayLabel(model);
      const isGenesis = model.source === GENESIS_PLATFORM_MODEL_SOURCE;
      if (hideLocalCustomModels && !isGenesis && id !== value) {
        continue;
      }
      const subtitle = isGenesis
        ? model.genesis_meta?.provider_name || t('genesis.models.pickerBadge')
        : model.model_provider || '';
      const verdict = capabilityFilter ? matchesCapability(model, capabilityFilter) : 'matched';
      if (verdict === 'exclude') continue;
      if (verdict === 'other') {
        other.push({
          id,
          label,
          subtitle,
          badges: buildModelBadges(model),
          group: 'other',
          model,
          extra: null,
          isUnverified: true,
        });
        continue;
      }
      const item: SelectableItem = {
        id,
        label,
        subtitle,
        badges: buildModelBadges(model),
        group: isGenesis ? (model.genesis_meta?.resource_scope === 'user' ? 'personal' : 'org') : 'custom',
        model,
        extra: null,
      };
      if (item.group === 'org') org.push(item);
      else if (item.group === 'personal') personal.push(item);
      else custom.push(item);
    }

    return {
      orgItems: org,
      personalItems: personal,
      customItems: custom,
      otherItems: other,
      allItems: [...org, ...personal, ...custom, ...other],
    };
  }, [buildModelBadges, capabilityFilter, extraOptions, hideLocalCustomModels, t, usableModels, value]);

  const visibleSelectableItems = useMemo(
    () => [...orgItems, ...personalItems, ...customItems, ...(showOtherModels ? otherItems : [])],
    [customItems, orgItems, otherItems, personalItems, showOtherModels],
  );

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

  const selectedItem = useMemo(() => {
    if (!value) return null;
    return (
      allItems.find((item) => item.id === value || item.model?.model_name === value) ?? null
    );
  }, [allItems, value]);

  const updateMenuPosition = useCallback(() => {
    const trigger = triggerRef.current;
    if (!trigger) return;
    const rect = trigger.getBoundingClientRect();
    const viewportHeight = window.innerHeight;
    const viewportWidth = window.innerWidth;
    const gap = 4;
    const preferredMaxHeight = 340;
    const spaceBelow = viewportHeight - rect.bottom - gap - 12;
    const spaceAbove = rect.top - gap - 12;
    const openUpward = spaceBelow < 180 && spaceAbove > spaceBelow;
    const maxHeight = Math.max(140, Math.min(preferredMaxHeight, openUpward ? spaceAbove : spaceBelow));
    const width = Math.max(rect.width, 260);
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
      setFocusedIndex(-1);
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
      if (event.key === 'Escape') {
        event.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener('mousedown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [open]);

  const triggerLabel = useMemo(() => {
    if (selectedItem) return selectedItem.label;
    if (!value && emptyOptionLabel) return emptyOptionLabel;
    if (!value && allowFollowGlobalDefault) {
      return globalDefaultLabel
        ? t('genesis.models.followGlobalDefaultWithName', { name: globalDefaultLabel })
        : t('genesis.models.followGlobalDefault');
    }
    if (value) return value;
    return placeholder || t('genesis.models.selectExistingModelPlaceholder');
  }, [allowFollowGlobalDefault, emptyOptionLabel, globalDefaultLabel, placeholder, selectedItem, t, value]);

  const orgGroupTitle = useMemo(() => {
    const tenantName = orgItems[0]?.model?.genesis_meta?.tenant_name?.trim() || genesisTenantName.trim();
    return tenantName
      ? t('genesis.models.pickerGroupOrgWithName', { org: tenantName })
      : t('genesis.models.pickerGroupOrg');
  }, [genesisTenantName, orgItems, t]);

  const handleSelect = (item: SelectableItem | null) => {
    setOpen(false);
    if (!item) {
      onChange('', null, null);
      return;
    }
    onChange(item.id, item.model, item.extra);
  };

  const handleTriggerKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>) => {
    if (disabled) return;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      if (!open) {
        setOpen(true);
        setFocusedIndex(0);
      } else if (visibleSelectableItems.length > 0) {
        setFocusedIndex((prev) => (prev + 1) % visibleSelectableItems.length);
      }
    } else if (event.key === 'ArrowUp' && open && visibleSelectableItems.length > 0) {
      event.preventDefault();
      setFocusedIndex((prev) => (prev <= 0 ? visibleSelectableItems.length - 1 : prev - 1));
    } else if (event.key === 'Enter' && open && focusedIndex >= 0 && visibleSelectableItems[focusedIndex]) {
      event.preventDefault();
      handleSelect(visibleSelectableItems[focusedIndex]);
    }
  };

  const renderGroup = (title: string, items: SelectableItem[]) => {
    if (items.length === 0) return null;
    return (
      <div className="unified-model-select__group" role="group" aria-label={title}>
        <div className="unified-model-select__group-title">{title}</div>
        {items.map((item) => {
          const active = Boolean(selectedItem && selectedItem.id === item.id);
          const flatIndex = visibleSelectableItems.indexOf(item);
          const focused = flatIndex >= 0 && flatIndex === focusedIndex;
          return (
            <button
              key={item.id}
              type="button"
              role="option"
              aria-selected={active}
              title={item.extra?.title || item.label}
              className={`unified-model-select__option${active ? ' unified-model-select__option--active' : ''}${
                focused ? ' unified-model-select__option--focused' : ''
              }${item.isUnverified ? ' unified-model-select__option--muted' : ''}`}
              onMouseDown={(event) => event.stopPropagation()}
              onClick={(event) => {
                event.stopPropagation();
                handleSelect(item);
              }}
              data-testid={`${testId}-option`}
              data-variant={item.id}
            >
              {item.model ? (
                <span className="unified-model-select__option-icon" aria-hidden="true">
                  <ModelProviderIcon model={item.model} />
                </span>
              ) : null}
              <span className="unified-model-select__option-copy">
                <span className="unified-model-select__option-head">
                  <span className="unified-model-select__option-name" title={item.label}>
                    {item.label}
                  </span>
                  {item.model?.genesis_meta?.billing_badge ? (
                    <GenesisBillingPills badge={item.model.genesis_meta.billing_badge} compact />
                  ) : null}
                  {item.badges.length > 0 ? (
                    <span className="unified-model-select__option-badges">
                      {item.badges.map((badge, idx) => (
                        <span
                          key={`${item.id}-b-${idx}`}
                          className={`unified-model-select__badge${
                            badge.variant === 'recommended'
                              ? ' unified-model-select__badge--recommended'
                              : badge.variant === 'dedicated'
                                ? ' unified-model-select__badge--dedicated'
                                : ''
                          }`}
                        >
                          {badge.text}
                        </span>
                      ))}
                    </span>
                  ) : null}
                </span>
                {item.subtitle ? <span className="unified-model-select__option-meta">{item.subtitle}</span> : null}
              </span>
              {active ? <Check size={14} className="unified-model-select__check" aria-hidden="true" /> : null}
            </button>
          );
        })}
      </div>
    );
  };

  const hasPrimaryOptions = orgItems.length > 0 || personalItems.length > 0 || customItems.length > 0;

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
        onKeyDown={handleTriggerKeyDown}
        onClick={(event) => {
          event.stopPropagation();
          setOpen((current) => !current);
        }}
        data-testid={`${testId}-trigger`}
      >
        {selectedItem?.model ? (
          <span className="unified-model-select__trigger-icon" aria-hidden="true">
            <ModelProviderIcon model={selectedItem.model} />
          </span>
        ) : null}
        <span className="unified-model-select__trigger-label" title={triggerLabel}>
          {triggerLabel}
        </span>
        {selectedItem?.model?.genesis_meta?.billing_badge ? (
          <GenesisBillingPills badge={selectedItem.model.genesis_meta.billing_badge} compact />
        ) : null}
        <ChevronDown
          size={14}
          className={`unified-model-select__chevron${open ? ' unified-model-select__chevron--open' : ''}`}
          aria-hidden="true"
        />
      </button>
      {selectedItem?.isUnverified ? (
        <p className="unified-model-select__unverified-hint" role="note">
          {t('genesis.models.unverifiedCapabilityHint')}
        </p>
      ) : null}
      {open && menuStyle
        ? createPortal(
            <div
              ref={menuRef}
              className="unified-model-select__menu"
              style={menuStyle}
              role="listbox"
              onMouseDown={(event) => event.stopPropagation()}
              data-testid={`${testId}-menu`}
            >
              {emptyOptionLabel ? (
                <button
                  type="button"
                  role="option"
                  aria-selected={!value}
                  className={`unified-model-select__option unified-model-select__option--default${
                    !value ? ' unified-model-select__option--active' : ''
                  }`}
                  onClick={(event) => {
                    event.stopPropagation();
                    handleSelect(null);
                  }}
                  data-testid={`${testId}-option-empty`}
                >
                  <span className="unified-model-select__option-copy">
                    <span className="unified-model-select__option-name">{emptyOptionLabel}</span>
                  </span>
                  {!value ? <Check size={14} className="unified-model-select__check" aria-hidden="true" /> : null}
                </button>
              ) : null}
              {allowFollowGlobalDefault ? (
                <button
                  type="button"
                  role="option"
                  aria-selected={!value}
                  className={`unified-model-select__option unified-model-select__option--default${
                    !value ? ' unified-model-select__option--active' : ''
                  }`}
                  onClick={(event) => {
                    event.stopPropagation();
                    handleSelect(null);
                  }}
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
              {renderGroup(orgGroupTitle, orgItems)}
              {renderGroup(t('genesis.models.pickerGroupPersonal'), personalItems)}
              {renderGroup(t('settingsPanel.models.customModels'), customItems)}
              {!hasPrimaryOptions && otherItems.length === 0 ? (
                <div className="unified-model-select__empty">{t('settingsPanel.models.empty')}</div>
              ) : null}
              {otherItems.length > 0 ? (
                <>
                  <button
                    type="button"
                    className="unified-model-select__more-toggle"
                    aria-expanded={showOtherModels}
                    onClick={(event) => {
                      event.stopPropagation();
                      setShowOtherModels((prev) => !prev);
                    }}
                    data-testid={`${testId}-show-other-toggle`}
                  >
                    <span>{t('genesis.models.showOtherModels', { count: otherItems.length })}</span>
                    {showOtherModels ? <ChevronDown size={13} aria-hidden="true" /> : <ChevronRight size={13} aria-hidden="true" />}
                  </button>
                  {showOtherModels ? renderGroup(t('genesis.models.otherModelsGroup'), otherItems) : null}
                </>
              ) : null}
              {onAddCustomModel && !hideLocalCustomModels ? (
                <div className="unified-model-select__footer-action">
                  <button
                    type="button"
                    className="unified-model-select__add-btn"
                    onClick={(event) => {
                      event.stopPropagation();
                      setOpen(false);
                      onAddCustomModel();
                    }}
                    data-testid={`${testId}-add-custom-btn`}
                  >
                    <Plus size={14} aria-hidden="true" />
                    <span>{addCustomModelLabel || t('genesis.models.addCustomModelAction')}</span>
                  </button>
                </div>
              ) : null}
            </div>,
            document.body,
          )
        : null}
    </div>
  );
}
