import { useMemo, useState } from 'react';
import { InteractionCard } from '../interaction';
import type { TFunction } from 'i18next';
import type {
  WorkbenchNavChoice,
  WorkbenchNavMenuOption,
  WorkbenchTabChoice,
  WorkbenchTurnRecovery,
} from './types';

interface WorkbenchNavChoiceCardProps {
  recovery: WorkbenchTurnRecovery;
  targetAppLabel?: string;
  disabled?: boolean;
  t: TFunction;
  onSelect: (choice: WorkbenchNavChoice) => void;
  onContinueManual: () => void;
}

export function getNavOptionParents(option: WorkbenchNavMenuOption): string[] {
  const parents = (option.path || []).filter((seg) => Boolean(seg && seg.trim()));
  if (parents.length === 0) return [];
  const last = parents[parents.length - 1];
  if (last.trim().toLowerCase() === option.label.trim().toLowerCase()) {
    return parents.slice(0, -1);
  }
  return parents;
}

export function formatNavOptionPath(option: WorkbenchNavMenuOption): string {
  const parents = getNavOptionParents(option);
  return parents.length === 0 ? option.label : [...parents, option.label].join(' › ');
}

export function filterNavOptions(options: WorkbenchNavMenuOption[], query: string): WorkbenchNavMenuOption[] {
  const clean = query.trim().toLowerCase();
  if (!clean) return options;
  return options.filter((opt) => {
    const labelHit = opt.label.toLowerCase().includes(clean);
    const pathHit = (opt.path || []).some((seg) => seg.toLowerCase().includes(clean));
    return labelHit || pathHit;
  });
}

export function WorkbenchNavChoiceCard({
  recovery,
  targetAppLabel,
  disabled,
  t,
  onSelect,
  onContinueManual,
}: WorkbenchNavChoiceCardProps) {
  const [showAlternatives, setShowAlternatives] = useState(false);
  const [filterText, setFilterText] = useState('');

  const token = recovery.nav_token || '';
  const options = recovery.options || [];
  const alternatives = recovery.alternatives || [];
  const isConfirm = recovery.action === 'confirm_menu';
  const listSource = isConfirm ? alternatives : options;

  const filteredList = useMemo(
    () => filterNavOptions(listSource, filterText),
    [listSource, filterText],
  );

  if (!token || options.length === 0) return null;

  const opened = options[0];

  return (
    <div className="gwb-nav-choice" data-testid={`workbench-nav-${recovery.action}`}>
      <InteractionCard title={t(isConfirm ? 'workbenchPlan.confirmMenu' : 'workbenchPlan.chooseMenu')}>
        {targetAppLabel ? (
          <div className="gwb-nav-choice__target-badge" data-testid="workbench-nav-target-badge">
            {t('workbenchPlan.navOnTargetApp', { app: targetAppLabel })}
          </div>
        ) : null}
        {isConfirm ? (
          <div className="gwb-nav-choice__confirm-row">
            <button
              type="button"
              className="gwb-btn-primary gwb-btn-sm"
              data-testid="workbench-nav-confirm-yes"
              disabled={disabled}
              title={formatNavOptionPath(opened)}
              onClick={() => onSelect({ token, option_id: opened.id })}
            >
              {t('workbenchPlan.confirmOpenedMenu')} · {formatNavOptionPath(opened)}
            </button>
            {alternatives.length > 0 ? (
              <button
                type="button"
                className="gwb-btn-secondary gwb-btn-sm"
                data-testid="workbench-nav-confirm-switch"
                aria-expanded={showAlternatives}
                disabled={disabled}
                onClick={() => setShowAlternatives((prev) => !prev)}
              >
                {t('workbenchPlan.chooseAnotherMenu')}
              </button>
            ) : (
              <button
                type="button"
                className="gwb-btn-secondary gwb-btn-sm"
                disabled={disabled}
                onClick={onContinueManual}
              >
                {t('workbenchPlan.continueOnCurrentPage')}
              </button>
            )}
          </div>
        ) : null}

        {!isConfirm || showAlternatives ? (
          <div className="gwb-nav-choice__picker" data-testid="workbench-nav-option-list">
            {listSource.length > 6 ? (
              <input
                type="text"
                className="gwb-nav-choice__filter"
                value={filterText}
                onChange={(e) => setFilterText(e.target.value)}
                placeholder={t('workbenchPlan.filterMenuPlaceholder')}
                aria-label={t('workbenchPlan.filterMenuPlaceholder')}
                disabled={disabled}
              />
            ) : null}
            {filteredList.length > 0 ? (
              <div className="gwb-nav-choice__chips" role="group" aria-live="polite">
                {filteredList.map((opt) => {
                  const parents = getNavOptionParents(opt);
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      className="gwb-nav-choice__chip"
                      data-testid={`workbench-nav-option-${opt.id}`}
                      disabled={disabled}
                      title={formatNavOptionPath(opt)}
                      onClick={() => onSelect({ token, option_id: opt.id })}
                    >
                      {parents.length > 0 ? (
                        <span className="gwb-nav-choice__chip-path">{parents.join(' › ')} › </span>
                      ) : null}
                      <span className="gwb-nav-choice__chip-label">{opt.label}</span>
                    </button>
                  );
                })}
              </div>
            ) : (
              <div className="gwb-nav-choice__empty">{t('workbenchPlan.noMatchingMenuOption')}</div>
            )}
            <div className="gwb-nav-choice__fallback">
              <button
                type="button"
                className="gwb-btn-secondary gwb-btn-sm"
                disabled={disabled}
                onClick={onContinueManual}
              >
                {t('workbenchPlan.continueOnCurrentPage')}
              </button>
            </div>
          </div>
        ) : null}
      </InteractionCard>
    </div>
  );
}

interface WorkbenchTabChoiceCardProps {
  recovery: WorkbenchTurnRecovery;
  disabled?: boolean;
  t: TFunction;
  onSelect: (choice: WorkbenchTabChoice) => void;
}

export function WorkbenchTabChoiceCard({
  recovery,
  disabled,
  t,
  onSelect,
}: WorkbenchTabChoiceCardProps) {
  const token = recovery.tab_token || '';
  const tabOptions = recovery.tab_options || [];
  if (!token || tabOptions.length === 0) return null;

  const targetName = recovery.target_app_name || tabOptions[0]?.app_name || '';

  return (
    <div className="gwb-nav-choice" data-testid="workbench-tab-choose">
      <InteractionCard title={t('workbenchPlan.ambiguousTab')}>
        {targetName ? (
          <div className="gwb-nav-choice__target-badge">
            {t('workbenchPlan.chooseTabHint', { app: targetName })}
          </div>
        ) : null}
        <div
          className="gwb-nav-choice__chips"
          role="group"
          aria-label={t('workbenchPlan.ambiguousTab')}
          aria-live="polite"
        >
          {tabOptions.map((opt) => (
            <button
              key={opt.id}
              type="button"
              className="gwb-nav-choice__chip"
              data-testid={`workbench-tab-option-${opt.id}`}
              disabled={disabled}
              title={`${opt.title} (${opt.url_path})`}
              onClick={() => onSelect({ token, option_id: opt.id })}
            >
              <span className="gwb-nav-choice__chip-label">{opt.title}</span>
              {opt.url_path ? <span className="gwb-nav-choice__chip-sub">{opt.url_path}</span> : null}
            </button>
          ))}
        </div>
      </InteractionCard>
    </div>
  );
}
