import { useEffect, useRef, useState } from 'react';
import { ArrowDown, ArrowUp, Plus, Save, Sparkles, Trash2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { TargetLocatorStrategy } from '../../types/electron';
import type { AutomationTargetSpec } from './workbenchApi';
import { dispatchOpenWorkbenchApp } from './workbenchBridgeEvents';

type StrategyKind = TargetLocatorStrategy['by'];

interface Props {
  targetId: string;
  spec: AutomationTargetSpec;
  allTargetIds: string[];
  tabId?: string;
  appId?: string;
  liveEmbedded?: boolean;
  busy?: boolean;
  onSave: (patch: {
    target_id: string;
    label: string;
    cardinality: 'one' | 'many';
    within_ref: string | null;
    strategies: TargetLocatorStrategy[];
    similar_evidence?: Record<string, unknown>;
  }) => Promise<void>;
}

function defaultStrategy(by: StrategyKind): TargetLocatorStrategy {
  switch (by) {
    case 'role':
      return { by: 'role', role: 'button', name: '', exact: true };
    case 'text':
      return { by: 'text', tag: 'button', value: '', match: 'exact' };
    case 'class_tokens':
      return { by: 'class_tokens', tag: 'button', tokens: [] };
    case 'attr':
      return { by: 'attr', name: 'name', value: '' };
    case 'css_safe':
      return { by: 'css_safe', selector: '' };
    default:
      return { by, value: '' };
  }
}

export function AutomationLocatorEditor({
  targetId,
  spec,
  allTargetIds,
  tabId,
  appId,
  liveEmbedded = false,
  busy = false,
  onSave,
}: Props) {
  const { t } = useTranslation();
  const [label, setLabel] = useState(spec.label);
  const [cardinality, setCardinality] = useState<'one' | 'many'>(spec.cardinality || 'one');
  const [withinRef, setWithinRef] = useState<string>(spec.within_ref || '');
  const [strategies, setStrategies] = useState<TargetLocatorStrategy[]>(spec.strategies || []);
  const [newKind, setNewKind] = useState<StrategyKind>('text');
  const [inducing, setInducing] = useState(false);
  const [similarMsg, setSimilarMsg] = useState<string | null>(null);
  const [similarEvidence, setSimilarEvidence] = useState<Record<string, unknown> | undefined>(undefined);
  const [saving, setSaving] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    setLabel(spec.label);
    setCardinality(spec.cardinality || 'one');
    setWithinRef(spec.within_ref || '');
    setStrategies(spec.strategies || []);
    setSimilarMsg(null);
    setSimilarEvidence(undefined);
    setErrorMsg(null);
  }, [targetId, spec]);

  const move = (idx: number, delta: -1 | 1) => {
    const nextIdx = idx + delta;
    if (nextIdx < 0 || nextIdx >= strategies.length) return;
    const copy = strategies.slice();
    const [item] = copy.splice(idx, 1);
    copy.splice(nextIdx, 0, item);
    setStrategies(copy);
  };

  const updateAt = (idx: number, next: TargetLocatorStrategy) => {
    setStrategies((prev) => prev.map((item, i) => (i === idx ? next : item)));
  };

  const removeAt = (idx: number) => {
    setStrategies((prev) => prev.filter((_, i) => i !== idx));
  };

  const addStrategy = () => {
    if (strategies.length >= 5) return;
    setStrategies((prev) => [...prev, defaultStrategy(newKind)]);
  };

  const handleSimilarPick = async () => {
    const wb = window.jiuwenDesktop?.workbench;
    if (!tabId || !wb?.pickTargetElement || inducing) return;
    setInducing(true);
    setSimilarMsg(null);
    setErrorMsg(null);
    try {
      if (appId && !liveEmbedded) {
        dispatchOpenWorkbenchApp({ appId });
        await new Promise((r) => setTimeout(r, 260));
      }
      const res = await wb.pickTargetElement(tabId, {
        kind: 'similar_pair',
        mode: cardinality === 'many' ? 'rows' : 'controls',
      });
      if (!mountedRef.current) return;
      if (res.cancelled) return;
      if (!res.ok || !res.inducedStrategies?.length) {
        setErrorMsg(t('workbenchFlow.studio.similarPickFailed'));
        return;
      }
      const nextStrats =
        withinRef === '$current_row' && res.rowRelativeStrategies?.length
          ? res.rowRelativeStrategies
          : res.inducedStrategies;
      setStrategies(nextStrats.slice(0, 5));
      setSimilarEvidence({
        induced_from_samples: 2,
        last_match_count: res.matchCount ?? 0,
      });
      setSimilarMsg(
        t('workbenchFlow.studio.similarPickSuccess', { count: res.matchCount ?? 0 }),
      );
    } catch {
      if (mountedRef.current) setErrorMsg(t('workbenchFlow.studio.similarPickFailed'));
    } finally {
      if (mountedRef.current) setInducing(false);
    }
  };

  const handleSubmit = async () => {
    if (saving || busy) return;
    setSaving(true);
    setErrorMsg(null);
    try {
      const cleaned = strategies.filter((s) => {
        if (s.by === 'role') return Boolean(s.role.trim() && s.name.trim());
        if (s.by === 'class_tokens') return s.tokens.length > 0;
        if (s.by === 'css_safe') return Boolean(s.selector.trim());
        if (s.by === 'attr') return Boolean(s.name.trim() && s.value.trim());
        return Boolean(s.value.trim());
      });
      await onSave({
        target_id: targetId,
        label: label.trim() || spec.label,
        cardinality,
        within_ref: withinRef || null,
        strategies: cleaned,
        ...(similarEvidence ? { similar_evidence: similarEvidence } : {}),
      });
    } catch (err) {
      if (mountedRef.current) {
        setErrorMsg(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
      }
    } finally {
      if (mountedRef.current) setSaving(false);
    }
  };

  const otherTargets = allTargetIds.filter((id) => id !== targetId);

  return (
    <details className="wfs-locator-editor">
      <summary className="wfs-locator-editor__summary">
        {t('workbenchFlow.studio.advancedLocatorEditorTitle', { count: strategies.length })}
      </summary>
      <div className="wfs-locator-editor__body">
        <div className="wfs-field">
          <label>{t('workbenchFlow.studio.targetNameInput')}</label>
          <input
            type="text"
            maxLength={80}
            value={label}
            onChange={(e) => setLabel(e.target.value)}
          />
        </div>

        <div className="wfs-field-row">
          <div className="wfs-field">
            <label>{t('workbenchFlow.studio.cardinalityLabel')}</label>
            <select
              value={cardinality}
              onChange={(e) => setCardinality(e.target.value as 'one' | 'many')}
            >
              <option value="one">{t('workbenchFlow.studio.cardinalityOne')}</option>
              <option value="many">{t('workbenchFlow.studio.cardinalityMany')}</option>
            </select>
          </div>
          <div className="wfs-field">
            <label>{t('workbenchFlow.studio.withinScopeLabel')}</label>
            <select value={withinRef} onChange={(e) => setWithinRef(e.target.value)}>
              <option value="">{t('workbenchFlow.studio.scopeWholePage')}</option>
              <option value="$current_row">{t('workbenchFlow.studio.scopeCurrentRow')}</option>
              {otherTargets.map((id) => (
                <option key={id} value={id}>
                  {id}
                </option>
              ))}
            </select>
          </div>
        </div>

        <button
          type="button"
          className="aw-btn aw-btn--secondary aw-btn--sm"
          disabled={inducing || busy || !tabId}
          data-testid="workbench-similar-pick-btn"
          onClick={() => void handleSimilarPick()}
        >
          <Sparkles size={13} aria-hidden />
          {inducing
            ? t('workbenchFlow.studio.similarPickingBtn')
            : t('workbenchFlow.studio.similarPickBtn')}
        </button>

        {similarMsg && (
          <div className="aw-banner aw-banner--info" role="status">
            <span>{similarMsg}</span>
          </div>
        )}
        {errorMsg && (
          <div className="aw-banner aw-banner--danger" role="alert">
            <span>{errorMsg}</span>
          </div>
        )}

        <div className="wfs-strategy-list">
          {strategies.map((strat, idx) => (
            <div key={idx} className="wfs-strategy-row">
              <div className="wfs-strategy-row__head">
                <span className="aw-pill aw-pill--neutral aw-mono">
                  #{idx + 1} · {strat.by}
                </span>
                <div className="wfs-strategy-row__ops">
                  <button
                    type="button"
                    className="aw-icon-btn"
                    disabled={idx === 0}
                    aria-label={t('workbenchFlow.studio.moveUp')}
                    onClick={() => move(idx, -1)}
                  >
                    <ArrowUp size={12} aria-hidden />
                  </button>
                  <button
                    type="button"
                    className="aw-icon-btn"
                    disabled={idx === strategies.length - 1}
                    aria-label={t('workbenchFlow.studio.moveDown')}
                    onClick={() => move(idx, 1)}
                  >
                    <ArrowDown size={12} aria-hidden />
                  </button>
                  <button
                    type="button"
                    className="aw-icon-btn"
                    aria-label={t('workbenchTeaching.delete')}
                    onClick={() => removeAt(idx)}
                  >
                    <Trash2 size={12} aria-hidden />
                  </button>
                </div>
              </div>

              {strat.by === 'role' ? (
                <div className="wfs-field-row">
                  <input
                    type="text"
                    placeholder="button / link"
                    value={strat.role}
                    onChange={(e) => updateAt(idx, { ...strat, role: e.target.value })}
                  />
                  <input
                    type="text"
                    placeholder={t('workbenchFlow.studio.roleNamePlaceholder')}
                    value={strat.name}
                    onChange={(e) => updateAt(idx, { ...strat, name: e.target.value })}
                  />
                </div>
              ) : strat.by === 'text' ? (
                <div className="wfs-field-row">
                  <input
                    type="text"
                    placeholder="button"
                    value={strat.tag || ''}
                    onChange={(e) =>
                      updateAt(idx, { ...strat, tag: e.target.value || undefined })
                    }
                  />
                  <input
                    type="text"
                    placeholder={t('workbenchFlow.studio.textValuePlaceholder')}
                    value={strat.value}
                    onChange={(e) => updateAt(idx, { ...strat, value: e.target.value })}
                  />
                </div>
              ) : strat.by === 'class_tokens' ? (
                <div className="wfs-field-row">
                  <input
                    type="text"
                    placeholder="button / tr"
                    value={strat.tag || ''}
                    onChange={(e) =>
                      updateAt(idx, { ...strat, tag: e.target.value || undefined })
                    }
                  />
                  <input
                    type="text"
                    placeholder="el-button el-button--primary"
                    value={strat.tokens.join(' ')}
                    onChange={(e) =>
                      updateAt(idx, {
                        ...strat,
                        tokens: e.target.value
                          .split(/[\s,]+/)
                          .map((s) => s.trim())
                          .filter(Boolean)
                          .slice(0, 4),
                      })
                    }
                  />
                </div>
              ) : strat.by === 'attr' ? (
                <div className="wfs-field-row">
                  <input
                    type="text"
                    placeholder="data-action / name"
                    value={strat.name}
                    onChange={(e) => updateAt(idx, { ...strat, name: e.target.value })}
                  />
                  <input
                    type="text"
                    placeholder="submit"
                    value={strat.value}
                    onChange={(e) => updateAt(idx, { ...strat, value: e.target.value })}
                  />
                </div>
              ) : strat.by === 'css_safe' ? (
                <input
                  type="text"
                  className="aw-mono"
                  placeholder="tbody > tr.el-table__row"
                  value={strat.selector}
                  onChange={(e) => updateAt(idx, { ...strat, selector: e.target.value })}
                />
              ) : (
                <input
                  type="text"
                  placeholder={strat.by}
                  value={strat.value}
                  onChange={(e) => updateAt(idx, { ...strat, value: e.target.value })}
                />
              )}
            </div>
          ))}
        </div>

        {strategies.length < 5 && (
          <div className="wfs-field-row">
            <select
              value={newKind}
              onChange={(e) => setNewKind(e.target.value as StrategyKind)}
            >
              <option value="test_id">data-testid</option>
              <option value="id">id</option>
              <option value="role">role + 名称</option>
              <option value="label">表单标签</option>
              <option value="text">文本内容</option>
              <option value="class_tokens">CSS 类名</option>
              <option value="attr">HTML 属性</option>
              <option value="css_safe">受控 CSS</option>
            </select>
            <button
              type="button"
              className="aw-btn aw-btn--secondary aw-btn--sm"
              data-testid="workbench-add-strategy-btn"
              onClick={addStrategy}
            >
              <Plus size={12} aria-hidden />
              {t('workbenchFlow.studio.addStrategyBtn')}
            </button>
          </div>
        )}

        <button
          type="button"
          className="aw-btn aw-btn--primary aw-btn--sm"
          disabled={saving || busy}
          data-testid="workbench-save-locator-btn"
          onClick={() => void handleSubmit()}
        >
          <Save size={13} aria-hidden />
          {saving
            ? t('common.saving')
            : t('workbenchFlow.studio.saveLocatorBtn')}
        </button>
      </div>
    </details>
  );
}
