import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Bookmark, CheckCircle2, ChevronRight, Play, RefreshCw, Sparkles, Trash2, Zap } from 'lucide-react';
import { toast } from '../../components/ui/Toast/toastStore';
import { ConfirmDialog } from '../components';
import type { WorkbenchObservedRecipe, WorkbenchObservedRecipeCandidate } from './types';
import { deleteObservedRecipe, fetchObservedRecipes, saveObservedRecipe, toggleObservedRecipeCallable } from './workbenchApi';

const recipeUpdates = new EventTarget();

export function notifyObservedRecipesChanged(): void {
  recipeUpdates.dispatchEvent(new Event('changed'));
}

export function subscribeObservedRecipesChanged(handler: () => void): () => void {
  recipeUpdates.addEventListener('changed', handler);
  return () => recipeUpdates.removeEventListener('changed', handler);
}

const DELIVERABLE_KEYS: Record<string, string> = {
  chart: 'workbenchRecipe.deliverable.chart',
  docx: 'workbenchRecipe.deliverable.docx',
  xlsx: 'workbenchRecipe.deliverable.xlsx',
  pptx: 'workbenchRecipe.deliverable.pptx',
};

export function SaveObservedRecipeBar({
  candidate,
  disabled,
}: {
  candidate: WorkbenchObservedRecipeCandidate;
  disabled: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState(candidate.suggested_name || '');
  const [stage, setStage] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle');
  const [errorMessage, setErrorMessage] = useState('');
  const [savedName, setSavedName] = useState('');

  const isUpdate = Boolean(candidate.replace_recipe_id);
  const busy = disabled || stage === 'saving';

  if (stage === 'saved') {
    return (
      <div className="gwb-recipe-bar gwb-recipe-bar--saved" role="status" data-testid="workbench-recipe-saved">
        <CheckCircle2 size={13} aria-hidden="true" />
        <span>{t(isUpdate ? 'workbenchRecipe.updatedHint' : 'workbenchRecipe.savedHint', { name: savedName })}</span>
      </div>
    );
  }

  if (!open) {
    return (
      <div className="gwb-recipe-bar" data-testid="workbench-recipe-cta">
        <button
          type="button"
          className="gwb-recipe-trigger"
          data-testid="workbench-recipe-open"
          disabled={disabled}
          onClick={() => {
            setName(candidate.suggested_name || '');
            setErrorMessage('');
            setStage('idle');
            setOpen(true);
          }}
        >
          <span className="gwb-recipe-trigger__icon" aria-hidden="true">
            {isUpdate ? <RefreshCw size={13} /> : <Bookmark size={13} />}
          </span>
          <span className="gwb-recipe-trigger__label">{t(isUpdate ? 'workbenchRecipe.updateCta' : 'workbenchRecipe.saveCta')}</span>
          <span className="gwb-recipe-trigger__hint">{t('workbenchRecipe.fastHint')}</span>
          <ChevronRight size={13} className="gwb-recipe-trigger__arrow" aria-hidden="true" />
        </button>
      </div>
    );
  }

  const handleSave = async () => {
    const clean = name.trim();
    if (busy || !clean) return;
    setStage('saving');
    setErrorMessage('');
    try {
      const saved = await saveObservedRecipe(candidate, clean);
      setSavedName(saved.name);
      setStage('saved');
      notifyObservedRecipesChanged();
    } catch (err) {
      setErrorMessage(err instanceof Error && err.message ? err.message : '');
      setStage('error');
    }
  };

  return (
    <section className="gwb-recipe-form" data-testid="workbench-recipe-form">
      <div className="gwb-recipe-form__head">
        <strong className="gwb-recipe-form__title">
          <Zap size={13} aria-hidden="true" />
          {t(isUpdate ? 'workbenchRecipe.updateTitle' : 'workbenchRecipe.saveTitle')}
        </strong>
      </div>

      <label className="gwb-recipe-form__field">
        <span>{t('workbenchRecipe.nameLabel')}</span>
        <input
          type="text"
          maxLength={60}
          disabled={busy}
          data-testid="workbench-recipe-name-input"
          placeholder={t('workbenchRecipe.namePlaceholder')}
          value={name}
          onChange={(e) => {
            setName(e.target.value);
            if (stage === 'error') {
              setStage('idle');
              setErrorMessage('');
            }
          }}
        />
      </label>

      <div className="gwb-recipe-form__meta">
        {candidate.menu_path.length > 0 ? (
          <div className="gwb-recipe-form__row">
            <span className="gwb-recipe-form__label">{t('workbenchRecipe.pathLabel')}</span>
            <span className="gwb-recipe-form__val">{candidate.menu_path.join(' → ')}</span>
          </div>
        ) : null}
        <div className="gwb-recipe-form__row">
          <span className="gwb-recipe-form__label">{t('workbenchRecipe.metricsLabel')}</span>
          <span className="gwb-recipe-form__val">{candidate.metric_labels.join(' · ')}</span>
        </div>
        {candidate.deliverables.length > 0 ? (
          <div className="gwb-recipe-form__row">
            <span className="gwb-recipe-form__label">{t('workbenchRecipe.deliverablesLabel')}</span>
            <span className="gwb-recipe-form__val">
              {candidate.deliverables.map((d) => t(DELIVERABLE_KEYS[d] || d)).join(' · ')}
            </span>
          </div>
        ) : null}
      </div>

      <p className="gwb-recipe-form__note">{t('workbenchRecipe.honestNote')}</p>

      {stage === 'error' ? (
        <div className="gwb-recipe-form__error" role="alert">
          {errorMessage || t('workbenchRecipe.saveFailed')}
        </div>
      ) : null}

      <div className="gwb-recipe-form__actions">
        <button
          type="button"
          className="gwb-btn-primary gwb-btn-sm"
          data-testid="workbench-recipe-confirm-save"
          disabled={busy || !name.trim()}
          onClick={() => void handleSave()}
        >
          {t(stage === 'saving' ? 'workbenchRecipe.saving' : isUpdate ? 'workbenchRecipe.confirmUpdate' : 'workbenchRecipe.confirmSave')}
        </button>
        <button
          type="button"
          className="gwb-btn-secondary gwb-btn-sm"
          data-testid="workbench-recipe-cancel"
          disabled={busy}
          onClick={() => setOpen(false)}
        >
          {t('workbenchDraft.cancel')}
        </button>
      </div>
    </section>
  );
}

export function ObservedRecipeList({
  appId,
  disabled,
  unified = false,
  onRun,
  onCountChange,
  pushOverlay,
  popOverlay,
}: {
  appId: string;
  disabled: boolean;
  unified?: boolean;
  onRun: (recipe: WorkbenchObservedRecipe) => void;
  onCountChange?: (count: number) => void;
  pushOverlay?: () => Promise<void>;
  popOverlay?: () => void;
}) {
  const { t } = useTranslation();
  const [recipes, setRecipes] = useState<WorkbenchObservedRecipe[]>([]);
  const [loading, setLoading] = useState(true);
  const [deleteTarget, setDeleteTarget] = useState<WorkbenchObservedRecipe | null>(null);
  const [deleteOverlayReady, setDeleteOverlayReady] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [togglingId, setTogglingId] = useState<string | null>(null);

  useEffect(() => {
    if (!deleteTarget) {
      setDeleteOverlayReady(false);
      return;
    }
    if (!pushOverlay || !popOverlay) {
      setDeleteOverlayReady(true);
      return;
    }
    let cancelled = false;
    setDeleteOverlayReady(false);
    void pushOverlay().finally(() => {
      if (!cancelled) setDeleteOverlayReady(true);
    });
    return () => {
      cancelled = true;
      setDeleteOverlayReady(false);
      popOverlay();
    };
  }, [deleteTarget, pushOverlay, popOverlay]);

  useEffect(() => {
    let alive = true;
    const load = () => {
      if (!appId || appId === 'default') {
        if (alive) {
          setRecipes([]);
          setLoading(false);
        }
        return;
      }
      setLoading(true);
      fetchObservedRecipes(appId)
        .then((res) => {
          if (alive) {
            const list = Array.isArray(res.recipes) ? res.recipes : [];
            setRecipes(list);
            onCountChange?.(list.length);
            setLoading(false);
          }
        })
        .catch(() => {
          if (alive) {
            setRecipes([]);
            onCountChange?.(0);
            setLoading(false);
          }
        });
    };
    load();
    const unsub = subscribeObservedRecipesChanged(load);
    return () => {
      alive = false;
      unsub();
    };
  }, [appId]);

  if (loading || recipes.length === 0) return null;

  const handleToggleCallable = async (recipe: WorkbenchObservedRecipe) => {
    if (togglingId) return;
    const nextVal = recipe.ai_callable === false;
    setTogglingId(recipe.recipe_id);
    try {
      const updated = await toggleObservedRecipeCallable(recipe.recipe_id, appId, nextVal);
      setRecipes((prev) => prev.map((r) => (r.recipe_id === recipe.recipe_id ? updated : r)));
    } catch {
      toast.open({ content: t('workbenchSkills.toggleCallableFailed'), variant: 'error' });
    } finally {
      setTogglingId(null);
    }
  };

  const handleDelete = async (recipe: WorkbenchObservedRecipe) => {
    if (deletingId) return;
    setDeletingId(recipe.recipe_id);
    setDeleteError(null);
    try {
      await deleteObservedRecipe(recipe.recipe_id, appId);
      setDeleteTarget(null);
      setDeleteError(null);
      notifyObservedRecipesChanged();
      toast.open({
        content: t('workbenchRecipe.deletedToast', { name: recipe.name }),
        variant: 'success',
      });
    } catch (err) {
      setDeleteError(
        err instanceof Error && err.message ? err.message : t('workbenchRecipe.deleteFailed'),
      );
    } finally {
      setDeletingId(null);
    }
  };

  const deleteTargetMeta = deleteTarget
    ? [
        deleteTarget.menu_path.length > 0 ? deleteTarget.menu_path.join(' → ') : null,
        deleteTarget.run_count > 0
          ? t('workbenchRecipe.runCount', { count: deleteTarget.run_count })
          : null,
      ]
        .filter(Boolean)
        .join(' · ')
    : '';

  return (
    <section className={unified ? 'gwb-recipe-list gwb-recipe-list--unified' : 'gwb-recipe-list'} data-testid="workbench-observed-recipes">
      {!unified && (
        <div className="gwb-recipe-list__head">
          <span className="gwb-recipe-list__title">
            <Zap size={12} aria-hidden="true" />
            {t('workbenchRecipe.listTitle')}
          </span>
          <span className="gwb-recipe-list__count">{recipes.length}</span>
        </div>
      )}

      <div className="gwb-recipe-list__items">
        {recipes.map((recipe) => {
          const isDeleting = deletingId === recipe.recipe_id;
          const isCallable = recipe.ai_callable !== false;
          const isToggling = togglingId === recipe.recipe_id;
          return (
            <article key={recipe.recipe_id} className="gwb-recipe-card" data-testid={`workbench-recipe-item-${recipe.recipe_id}`}>
              <div className="gwb-recipe-card__head">
                <div className="gwb-recipe-card__title-wrap">
                  <strong className="gwb-recipe-card__name">{recipe.name}</strong>
                  <span className="gwb-flow-type-badge gwb-flow-type-badge--data">
                    {t('workbenchSkills.typeBadgeData')}
                  </span>
                </div>
                <button
                  type="button"
                  className={`gwb-ai-callable-pill${isCallable ? ' is-on' : ''}`}
                  disabled={disabled || isDeleting || isToggling}
                  aria-pressed={isCallable}
                  title={t('workbenchSkills.aiCallableTip')}
                  data-testid={`workbench-recipe-callable-${recipe.recipe_id}`}
                  onClick={() => void handleToggleCallable(recipe)}
                >
                  <Sparkles size={10.5} aria-hidden="true" />
                  <span>{t(isCallable ? 'workbenchSkills.aiCallableOn' : 'workbenchSkills.aiCallableOff')}</span>
                </button>
              </div>

              <div className="gwb-recipe-card__meta">
                {recipe.menu_path.length > 0 ? (
                  <span>{recipe.menu_path.join(' → ')}</span>
                ) : null}
                <span>{recipe.metric_labels.join(' · ')}</span>
                {recipe.deliverables.length > 0 ? (
                  <span>{recipe.deliverables.map((d) => t(DELIVERABLE_KEYS[d] || d)).join(' · ')}</span>
                ) : null}
              </div>

              <div className="gwb-recipe-card__actions">
                <button
                  type="button"
                  className="gwb-btn-primary gwb-btn-sm"
                  data-testid={`workbench-recipe-run-${recipe.recipe_id}`}
                  disabled={disabled || isDeleting}
                  onClick={() => onRun(recipe)}
                >
                  <Play size={11} aria-hidden="true" />
                  <span>{t('workbenchSkills.quickRun')}</span>
                </button>
                <div className="gwb-recipe-card__tail">
                  {recipe.run_count > 0 ? (
                    <span className="gwb-recipe-card__runs">
                      {t('workbenchRecipe.runCount', { count: recipe.run_count })}
                    </span>
                  ) : null}
                  <button
                    type="button"
                    className="gwb-recipe-card__delete-btn"
                    data-testid={`workbench-recipe-delete-${recipe.recipe_id}`}
                    disabled={disabled || Boolean(deletingId)}
                    title={t('workbenchRecipe.delete')}
                    aria-label={t('workbenchRecipe.delete')}
                    onClick={() => {
                      setDeleteError(null);
                      setDeleteTarget(recipe);
                    }}
                  >
                    <Trash2 size={13} aria-hidden="true" />
                  </button>
                </div>
              </div>
            </article>
          );
        })}
      </div>

      <ConfirmDialog
        open={Boolean(deleteTarget) && deleteOverlayReady}
        onClose={() => {
          if (deletingId) return;
          setDeleteTarget(null);
          setDeleteError(null);
        }}
        onConfirm={() => (deleteTarget ? handleDelete(deleteTarget) : undefined)}
        title={t('workbenchRecipe.deleteTitle')}
        targetName={deleteTarget?.name}
        targetBadge={t('workbenchRecipe.liveBadge')}
        targetMeta={deleteTargetMeta || undefined}
        description={t('workbenchRecipe.deleteDesc')}
        note={t('workbenchRecipe.deleteNote')}
        error={deleteError}
        confirmLabel={t('workbenchRecipe.confirmDelete')}
        confirmLoadingLabel={t('workbenchRecipe.deleting')}
        cancelLabel={t('workbenchDraft.cancel')}
        loading={Boolean(deletingId)}
        testId="workbench-recipe-delete-dialog"
      />
    </section>
  );
}
