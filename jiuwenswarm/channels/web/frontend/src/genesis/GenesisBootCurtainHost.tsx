import { useEffect } from 'react';
import { useSplashGateOpen } from '../features/webui/react/splashGateContext';
import {
  GENESIS_BOOT_CURTAIN_ID,
  dismissBootCurtain,
  markBootCurtainReactMounted,
  updateBootCurtainStatus,
} from './bootCurtain';

const SPLASH_PLAYING_SELECTOR = '[data-testid="webui-splash"][data-variant="playing"]';

/**
 * Coordinates dismissal of the first-paint Genesis boot curtain once the main
 * workspace is painted and the WebUI splash gate has opened (or yielded to a
 * third-party splash animation).
 */
export function GenesisBootCurtainHost() {
  const splashGateOpen = useSplashGateOpen();

  useEffect(() => {
    if (typeof document === 'undefined') return undefined;
    const curtain = document.getElementById(GENESIS_BOOT_CURTAIN_ID);
    if (!curtain || curtain.dataset.dismissed === '1') return undefined;

    markBootCurtainReactMounted();
    if (splashGateOpen) return undefined;

    updateBootCurtainStatus('正在准备智能工作区…');

    // Yield immediately if an extension splash begins playing so it is never obscured.
    if (document.querySelector(SPLASH_PLAYING_SELECTOR)) {
      dismissBootCurtain({ immediate: true });
      return undefined;
    }

    const observer = new MutationObserver(() => {
      if (document.querySelector(SPLASH_PLAYING_SELECTOR)) {
        dismissBootCurtain({ immediate: true });
        observer.disconnect();
      }
    });
    observer.observe(document.body, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ['data-variant'],
    });
    return () => observer.disconnect();
  }, [splashGateOpen]);

  useEffect(() => {
    if (!splashGateOpen) return undefined;
    if (typeof document === 'undefined' || !document.getElementById(GENESIS_BOOT_CURTAIN_ID)) {
      return undefined;
    }

    let cancelled = false;
    let raf2 = 0;
    // Wait two animation frames so the workspace DOM has committed its first paint.
    const raf1 = requestAnimationFrame(() => {
      raf2 = requestAnimationFrame(() => {
        if (!cancelled) {
          dismissBootCurtain();
        }
      });
    });

    return () => {
      cancelled = true;
      cancelAnimationFrame(raf1);
      if (raf2) cancelAnimationFrame(raf2);
    };
  }, [splashGateOpen]);

  return null;
}
