import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from 'react';
import { createPortal } from 'react-dom';
import { HelpCircle } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { SettingHelpCardDefinition } from '../registry/types';
import './SettingHelpCard.css';

const VIEWPORT_MARGIN = 12;
const CARD_GAP = 10;
const SHOW_DELAY_MS = 90;
const HIDE_DELAY_MS = 140;

type Placement = 'right' | 'bottom' | 'top';

interface CardPosition {
  left: number;
  top: number;
  placement: Placement;
  arrowOffset: number;
  visible: boolean;
}

export function SettingHelpCard({
  helpCard,
  itemId,
}: {
  helpCard: SettingHelpCardDefinition;
  itemId: string;
}) {
  const { t } = useTranslation();
  const cardId = useId();
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const cardRef = useRef<HTMLDivElement | null>(null);
  const showTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const hideTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<CardPosition | null>(null);

  const clearTimers = useCallback(() => {
    if (showTimerRef.current !== null) {
      clearTimeout(showTimerRef.current);
      showTimerRef.current = null;
    }
    if (hideTimerRef.current !== null) {
      clearTimeout(hideTimerRef.current);
      hideTimerRef.current = null;
    }
  }, []);

  const hideNow = useCallback(() => {
    clearTimers();
    setOpen(false);
  }, [clearTimers]);

  const scheduleShow = useCallback(() => {
    clearTimers();
    showTimerRef.current = setTimeout(() => {
      showTimerRef.current = null;
      setOpen(true);
    }, SHOW_DELAY_MS);
  }, [clearTimers]);

  const scheduleHide = useCallback(() => {
    clearTimers();
    hideTimerRef.current = setTimeout(() => {
      hideTimerRef.current = null;
      setOpen(false);
    }, HIDE_DELAY_MS);
  }, [clearTimers]);

  useEffect(() => clearTimers, [clearTimers]);

  useEffect(() => {
    if (!open) return undefined;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        hideNow();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    window.addEventListener('resize', hideNow);
    window.addEventListener('scroll', hideNow, true);
    return () => {
      window.removeEventListener('keydown', handleKeyDown);
      window.removeEventListener('resize', hideNow);
      window.removeEventListener('scroll', hideNow, true);
    };
  }, [open, hideNow]);

  const title = t(helpCard.titleKey);
  const badge = helpCard.badgeKey ? t(helpCard.badgeKey) : '';
  const summary = t(helpCard.summaryKey);
  const exampleTitle = helpCard.exampleTitleKey ? t(helpCard.exampleTitleKey) : '';
  const example = helpCard.exampleKey ? t(helpCard.exampleKey) : '';
  const ariaLabel = helpCard.ariaLabelKey ? t(helpCard.ariaLabelKey) : title;

  useLayoutEffect(() => {
    if (!open) {
      setPos(null);
      return;
    }
    const trigger = triggerRef.current;
    const card = cardRef.current;
    if (!trigger || !card) return;

    const triggerRect = trigger.getBoundingClientRect();
    const cardWidth = card.offsetWidth;
    const cardHeight = card.offsetHeight;
    const triggerCenterX = triggerRect.left + triggerRect.width / 2;
    const triggerCenterY = triggerRect.top + triggerRect.height / 2;

    const fitsRight = triggerRect.right + CARD_GAP + cardWidth <= window.innerWidth - VIEWPORT_MARGIN;
    if (fitsRight) {
      const left = Math.round(triggerRect.right + CARD_GAP);
      const maxTop = Math.max(VIEWPORT_MARGIN, window.innerHeight - cardHeight - VIEWPORT_MARGIN);
      const preferredTop = triggerCenterY - Math.min(cardHeight / 2, 42);
      const top = Math.round(Math.max(VIEWPORT_MARGIN, Math.min(preferredTop, maxTop)));
      const rawArrowTop = Math.round(triggerCenterY - top);
      const arrowOffset = Math.max(16, Math.min(rawArrowTop, Math.max(16, cardHeight - 16)));
      setPos({ left, top, placement: 'right', arrowOffset, visible: true });
      return;
    }

    const maxLeft = Math.max(VIEWPORT_MARGIN, window.innerWidth - cardWidth - VIEWPORT_MARGIN);
    const left = Math.round(Math.max(VIEWPORT_MARGIN, Math.min(triggerCenterX - 36, maxLeft)));
    const preferredTop = triggerRect.bottom + CARD_GAP;
    const fitsBottom = preferredTop + cardHeight <= window.innerHeight - VIEWPORT_MARGIN;
    const maxTop = Math.max(VIEWPORT_MARGIN, window.innerHeight - cardHeight - VIEWPORT_MARGIN);
    const placement: Placement = fitsBottom ? 'bottom' : 'top';
    const top = Math.round(
      fitsBottom
        ? preferredTop
        : Math.max(VIEWPORT_MARGIN, Math.min(triggerRect.top - CARD_GAP - cardHeight, maxTop)),
    );
    const rawArrowLeft = Math.round(triggerCenterX - left);
    const arrowOffset = Math.max(16, Math.min(rawArrowLeft, Math.max(16, cardWidth - 16)));
    setPos({ left, top, placement, arrowOffset, visible: true });
  }, [open, title, badge, summary, exampleTitle, example]);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className="setting-help-trigger"
        aria-label={ariaLabel}
        aria-describedby={open ? cardId : undefined}
        data-testid="settings-help-trigger"
        data-variant={itemId}
        onMouseEnter={scheduleShow}
        onMouseLeave={scheduleHide}
        onFocus={() => {
          clearTimers();
          setOpen(true);
        }}
        onBlur={scheduleHide}
        onClick={() => {
          clearTimers();
          setOpen((current) => !current);
        }}
      >
        <HelpCircle size={14} strokeWidth={2} aria-hidden="true" />
      </button>
      {open && typeof document !== 'undefined'
        ? createPortal(
            <div
              ref={cardRef}
              id={cardId}
              role="tooltip"
              data-testid="settings-help-card"
              data-variant={itemId}
              data-placement={pos?.placement ?? 'right'}
              className={`setting-help-card${pos?.visible ? ' is-visible' : ''}`}
              style={{
                left: pos ? `${pos.left}px` : '-9999px',
                top: pos ? `${pos.top}px` : '-9999px',
              }}
              onMouseEnter={clearTimers}
              onMouseLeave={scheduleHide}
            >
              <span
                className="setting-help-card__arrow"
                style={
                  pos?.placement === 'bottom' || pos?.placement === 'top'
                    ? { left: `${pos.arrowOffset}px` }
                    : { top: pos ? `${pos.arrowOffset}px` : '24px' }
                }
                aria-hidden="true"
              />
              <div className="setting-help-card__body">
                <div className="setting-help-card__head">
                  <span className="setting-help-card__title">{title}</span>
                  {badge ? <span className="setting-help-card__tag">{badge}</span> : null}
                </div>
                <p className="setting-help-card__desc">{summary}</p>
                {example ? (
                  <div className="setting-help-card__example">
                    {exampleTitle ? (
                      <div className="setting-help-card__example-title">{exampleTitle}</div>
                    ) : null}
                    <div className="setting-help-card__example-body">{example}</div>
                  </div>
                ) : null}
              </div>
            </div>,
            document.body,
          )
        : null}
    </>
  );
}
