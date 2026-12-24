/**
 * Visual Trust & Data-Egress Strip: renders the 3-step permission ceiling ladder
 * and the deterministic data flow path (Page -> Model Zone -> Output Boundary).
 */

import { ArrowRight, Globe, Laptop, Lock, ShieldAlert, ShieldCheck, Building2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { DerivedDeclaration } from './types';

interface TrustEgressStripProps {
  derived: DerivedDeclaration;
  compact?: boolean;
}

export function TrustEgressStrip({ derived, compact = false }: TrustEgressStripProps) {
  const { t } = useTranslation();
  const ceilingLevels: Array<{ level: 0 | 1 | 2; labelKey: string }> = [
    { level: 0, labelKey: 'workbenchAssistants.ceiling.readOnly' },
    { level: 1, labelKey: 'workbenchAssistants.ceiling.guided' },
    { level: 2, labelKey: 'workbenchAssistants.ceiling.write' },
  ];

  const zoneIcon =
    derived.model_zone === 'local' ? (
      <Laptop size={14} aria-hidden />
    ) : derived.model_zone === 'intranet' ? (
      <Building2 size={14} aria-hidden />
    ) : (
      <Globe size={14} aria-hidden />
    );

  const hasEgress = derived.egress.length > 0;
  const ceilingTone = derived.ceiling === 0 ? 'safe' : derived.ceiling === 1 ? 'warn' : 'danger';

  return (
    <section
      className={`aw-trust-strip${compact ? ' aw-trust-strip--compact' : ''}`}
      aria-label={t('workbenchAssistants.trust.ariaLabel')}
    >
      <div className="aw-trust-strip__header">
        <div className="aw-trust-strip__title">
          {derived.ceiling === 0 && !hasEgress ? (
            <ShieldCheck size={16} className="aw-tone-safe" aria-hidden />
          ) : (
            <ShieldAlert size={16} className={`aw-tone-${ceilingTone}`} aria-hidden />
          )}
          <span>{t('workbenchAssistants.trust.title')}</span>
        </div>
        <span className="aw-pill aw-pill--neutral">
          <Lock size={11} aria-hidden />
          {t('workbenchAssistants.trust.autoDerived')}
        </span>
      </div>

      <div className="aw-trust-strip__grid">
        {/* 3-step permission ceiling ladder */}
        <div className="aw-ceiling-ladder" role="group" aria-label={t('workbenchAssistants.trust.ceilingGroup')}>
          <span className="aw-meta-label">{t('workbenchAssistants.trust.ceilingLabel')}</span>
          <div className="aw-ceiling-ladder__steps">
            {ceilingLevels.map((step) => {
              const isActive = derived.ceiling === step.level;
              const isPassed = derived.ceiling > step.level;
              return (
                <div
                  key={step.level}
                  className={`aw-ceiling-step${isActive ? ` is-active aw-ceiling-step--${ceilingTone}` : ''}${isPassed ? ' is-passed' : ''}`}
                >
                  <span className="aw-ceiling-step__bar" aria-hidden />
                  <span className="aw-ceiling-step__label">{t(step.labelKey)}</span>
                </div>
              );
            })}
          </div>
        </div>

        {/* Visual data-flow path */}
        <div className="aw-dataflow" role="group" aria-label={t('workbenchAssistants.trust.dataflowGroup')}>
          <span className="aw-meta-label">{t('workbenchAssistants.trust.dataflowLabel')}</span>
          <div className="aw-dataflow__track">
            <span className="aw-dataflow__node">
              {t('workbenchAssistants.trust.nodeLocalPage')}
            </span>
            <ArrowRight size={13} className="aw-dataflow__arrow" aria-hidden />
            <span
              className={`aw-dataflow__node aw-dataflow__node--${
                derived.model_zone === 'local'
                  ? 'safe'
                  : derived.model_zone === 'intranet'
                    ? 'info'
                    : 'warn'
              }`}
            >
              {zoneIcon}
              {t(`workbenchAssistants.modelZone.${derived.model_zone}`)}
            </span>
            <ArrowRight size={13} className="aw-dataflow__arrow" aria-hidden />
            <span className={`aw-dataflow__node aw-dataflow__node--${hasEgress ? 'warn' : 'safe'}`}>
              {hasEgress
                ? t('workbenchAssistants.trust.egressExternalCount', { count: derived.egress.length })
                : t('workbenchAssistants.trust.noExternalEgress')}
            </span>
          </div>
        </div>
      </div>

      {!compact && (
        <div className="aw-trust-strip__footer">
          <span>
            {t('workbenchAssistants.trust.neverExported')}
          </span>
          {hasEgress && (
            <span className="aw-trust-strip__egress-tags">
              {derived.egress.join(', ')}
            </span>
          )}
        </div>
      )}
    </section>
  );
}
