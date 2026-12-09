import { Check, ChevronDown, Plus } from 'lucide-react';
import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger,
} from '../../../components/ui/DropdownMenu/DropdownMenu';
import { ModelProviderIcon } from '../../../components/ModelProviderIcon';
import { GENESIS_PLATFORM_MODEL_SOURCE } from '../../../genesis/models/genesisModelsApi';
import { findModel, type JiuwenMateModelCatalog } from '../jiuwenmateApi';
import type { JiuwenMateModelOption } from '../types';
import '../../../components/ChatPanel/ChatPanel.css';

interface ColleagueModelPickerProps {
  catalog: JiuwenMateModelCatalog;
  modelId: string;
  pending?: boolean;
  saving?: boolean;
  onChange?: (modelId: string) => void;
  onAddModel?: () => void;
}

function toIconModel(option: JiuwenMateModelOption) {
  return {
    model_name: option.id.split('#')[0] || option.id,
    model_provider: option.provider,
    vendor_key: option.vendorKey,
    source: option.source,
    genesis_meta: option.genesisMeta,
  };
}

export function ColleagueModelPicker({
  catalog, modelId, pending = false, saving = false, onChange, onAddModel,
}: ColleagueModelPickerProps) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const disabled = !onChange || saving;
  const selected = findModel(catalog, modelId);
  const label = selected?.label || t(catalog.models.length ? 'jiuwenmate.chat.modelUnavailable' : 'settingsPanel.models.empty');
  const hasPendingModel = pending && selected !== null && modelId.trim().length > 0;

  const { orgModels, personalModels, customModels } = useMemo(() => {
    const org: JiuwenMateModelOption[] = [];
    const personal: JiuwenMateModelOption[] = [];
    const custom: JiuwenMateModelOption[] = [];
    for (const model of catalog.models) {
      if (model.source === GENESIS_PLATFORM_MODEL_SOURCE) {
        if (model.genesisMeta?.resource_scope === 'user') {
          personal.push(model);
        } else {
          org.push(model);
        }
      } else {
        custom.push(model);
      }
    }
    return { orgModels: org, personalModels: personal, customModels: custom };
  }, [catalog.models]);

  const hasGenesisGroups = orgModels.length > 0 || personalModels.length > 0;
  const orgGroupTitle = useMemo(() => {
    const tenantName = orgModels[0]?.genesisMeta?.tenant_name?.trim();
    return tenantName
      ? t('genesis.models.pickerGroupOrgWithName', { org: tenantName })
      : t('genesis.models.pickerGroupOrg');
  }, [orgModels, t]);

  const renderOption = (model: JiuwenMateModelOption) => {
    const active = model.id === modelId && !hasPendingModel;
    return (
      <DropdownMenuItem
        key={model.id}
        className={`chat-mode-select__option${active ? ' chat-mode-select__option--active' : ''}`}
        aria-current={active ? 'true' : undefined}
        onSelect={() => {
          if (model.id !== modelId || hasPendingModel) onChange?.(model.id);
        }}
        data-testid="jiuwenmate-composer-model-option"
        data-variant={model.id}
      >
        <span className="chat-mode-select__option-main">
          <span className="chat-mode-select__icon" aria-hidden="true">
            <ModelProviderIcon model={toIconModel(model)} />
          </span>
          <span className="chat-mode-select__label" title={model.provider || undefined}>{model.label}</span>
        </span>
        {active ? <Check className="chat-mode-select__check" aria-hidden /> : null}
      </DropdownMenuItem>
    );
  };

  return (
    <DropdownMenu open={open && !disabled} onOpenChange={setOpen}>
      <div className={`chat-mode-select${open && !disabled ? ' chat-mode-select--open' : ''}`}>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            className="chat-mode-select__trigger jiuwenmate-composer__model"
            aria-label={t('jiuwenmate.create.sections.model')}
            disabled={disabled}
            data-testid="jiuwenmate-composer-model"
          >
            <span className="chat-mode-select__value">
              {selected ? (
                <span className="chat-mode-select__icon" aria-hidden="true">
                  <ModelProviderIcon model={toIconModel(selected)} />
                </span>
              ) : null}
              <span className="chat-mode-select__label" data-testid="jiuwenmate-model-label">{label}</span>
              {hasPendingModel ? (
                <small data-testid="jiuwenmate-composer-model-pending">{t('jiuwenmate.chat.modelPending')}</small>
              ) : null}
            </span>
            {!disabled ? <ChevronDown className="chat-mode-select__chevron" aria-hidden /> : null}
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent
          side="top"
          align="end"
          className="chat-mode-select__menu model-select__menu jiuwenmate-composer__model-menu"
          data-testid="jiuwenmate-composer-model-menu"
        >
          {catalog.models.length === 0 ? (
            <div className="model-select__section-header" role="status" data-testid="jiuwenmate-composer-model-empty">
              {t('settingsPanel.models.empty')}
            </div>
          ) : null}
          {hasGenesisGroups ? (
            <>
              {orgModels.length > 0 ? (
                <>
                  <div className="model-select__section-header">{orgGroupTitle}</div>
                  {orgModels.map(renderOption)}
                </>
              ) : null}
              {personalModels.length > 0 ? (
                <>
                  <div className="model-select__section-header">{t('genesis.models.pickerGroupPersonal')}</div>
                  {personalModels.map(renderOption)}
                </>
              ) : null}
              {customModels.length > 0 ? (
                <>
                  <div className="model-select__section-header">{t('settingsPanel.models.customModels')}</div>
                  {customModels.map(renderOption)}
                </>
              ) : null}
            </>
          ) : (
            catalog.models.map(renderOption)
          )}
          {onAddModel ? (
            <DropdownMenuItem className="model-select__add-btn" onSelect={onAddModel} data-testid="jiuwenmate-composer-model-add">
              <Plus size={14} aria-hidden />
              {t('genesis.models.colleagueAddModel')}
            </DropdownMenuItem>
          ) : null}
        </DropdownMenuContent>
      </div>
    </DropdownMenu>
  );
}
