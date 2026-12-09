'use strict';

/**
 * Isolated preload for non-sandbox Genesis WorkPal workbench tabs.
 *
 * Exposes ZERO APIs to page scripts (no contextBridge). Its sole purpose is to
 * hydrate and synchronize origin-scoped window.sessionStorage across tab close,
 * LRU hibernation, and desktop restarts so enterprise/government SPAs that store
 * auth tokens in sessionStorage keep users signed in seamlessly.
 */

const { ipcRenderer } = require('electron');

(() => {
  try {
    if (typeof window === 'undefined' || window.top !== window) return;
    const protocol = window.location && window.location.protocol;
    if (protocol !== 'http:' && protocol !== 'https:') return;
    const origin = window.location.origin;
    if (!origin || origin === 'null') return;

    const snapshotCurrent = () => {
      const entries = {};
      const len = window.sessionStorage.length;
      for (let i = 0; i < len; i += 1) {
        const key = window.sessionStorage.key(i);
        if (typeof key === 'string') {
          const val = window.sessionStorage.getItem(key);
          if (typeof val === 'string') {
            entries[key] = val;
          }
        }
      }
      return entries;
    };

    // Hydrate synchronously before page scripts run when starting with empty sessionStorage.
    try {
      if (window.sessionStorage.length === 0) {
        const saved = ipcRenderer.sendSync('workbench:session-storage-load', origin);
        if (saved && typeof saved === 'object' && !Array.isArray(saved)) {
          for (const [key, value] of Object.entries(saved)) {
            if (typeof key === 'string' && typeof value === 'string') {
              if (window.sessionStorage.getItem(key) === null) {
                window.sessionStorage.setItem(key, value);
              }
            }
          }
        }
      }
    } catch {
      // Ignore storage quota or security restrictions on the page origin.
    }

    let lastSerialized = '';
    try {
      lastSerialized = JSON.stringify(snapshotCurrent());
    } catch {
      lastSerialized = '';
    }

    const syncToHost = (syncMode = false) => {
      try {
        const entries = snapshotCurrent();
        const serialized = JSON.stringify(entries);
        if (serialized === lastSerialized) return;
        lastSerialized = serialized;
        if (syncMode) {
          ipcRenderer.sendSync('workbench:session-storage-save', { origin, entries });
        } else {
          ipcRenderer.send('workbench:session-storage-save-async', { origin, entries });
        }
      } catch {
        // Ignore teardown or quota errors.
      }
    };

    const pollTimer = setInterval(() => syncToHost(false), 1500);
    if (typeof pollTimer.unref === 'function') {
      pollTimer.unref();
    }
    window.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'hidden') {
        syncToHost(false);
      }
    });
    window.addEventListener('pagehide', () => {
      clearInterval(pollTimer);
      syncToHost(true);
    });
    window.addEventListener('beforeunload', () => {
      clearInterval(pollTimer);
      syncToHost(true);
    });
  } catch {
    // Never disrupt third-party web page execution.
  }
})();
