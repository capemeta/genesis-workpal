'use strict';

const GET_STATE_CHANNEL = 'desktop:workpal-updates:get-state';
const CHECK_CHANNEL = 'desktop:workpal-updates:check';
const OPEN_PORTAL_CHANNEL = 'desktop:workpal-updates:open-portal';
const OPEN_RECOVERY_CHANNEL = 'desktop:workpal-updates:open-recovery';
const DEFER_CHANNEL = 'desktop:workpal-updates:defer';
const SKIP_VERSION_CHANNEL = 'desktop:workpal-updates:skip-version';
const SNOOZE_CHANNEL = 'desktop:workpal-updates:snooze';
const SET_PREFERENCES_CHANNEL = 'desktop:workpal-updates:set-preferences';
const MARK_CHANGELOG_SEEN_CHANNEL = 'desktop:workpal-updates:mark-changelog-seen';
const DOWNLOAD_CHANNEL = 'desktop:workpal-updates:download';
const INSTALL_CHANNEL = 'desktop:workpal-updates:install';
const CANCEL_CHANNEL = 'desktop:workpal-updates:cancel';
const SET_ACCOUNT_CHANNEL = 'desktop:workpal-updates:set-account';
const STATE_CHANGED_CHANNEL = 'desktop:workpal-updates:state-changed';

function assertTrustedSender(event, getMainWindow) {
  const win = typeof getMainWindow === 'function' ? getMainWindow() : null;
  if (!win || (typeof win.isDestroyed === 'function' && win.isDestroyed()) || !win.webContents) {
    throw new Error('Untrusted IPC sender');
  }
  if (event.sender !== win.webContents) {
    throw new Error('Untrusted IPC sender');
  }
  if (event.senderFrame && win.webContents.mainFrame && event.senderFrame !== win.webContents.mainFrame) {
    throw new Error('Untrusted IPC frame');
  }
}

function registerWorkpalUpdatesIpc({ ipcMain, updates, getMainWindow }) {
  ipcMain.handle(GET_STATE_CHANNEL, async event => {
    assertTrustedSender(event, getMainWindow);
    return updates.getState();
  });
  ipcMain.handle(CHECK_CHANNEL, async event => {
    assertTrustedSender(event, getMainWindow);
    return updates.check();
  });
  ipcMain.handle(OPEN_PORTAL_CHANNEL, async event => {
    assertTrustedSender(event, getMainWindow);
    return updates.openPortal();
  });
  ipcMain.handle(OPEN_RECOVERY_CHANNEL, async event => {
    assertTrustedSender(event, getMainWindow);
    return updates.openRecovery();
  });
  ipcMain.handle(DEFER_CHANNEL, async event => {
    assertTrustedSender(event, getMainWindow);
    return updates.defer();
  });
  ipcMain.handle(SKIP_VERSION_CHANNEL, async (event, buildNo) => {
    assertTrustedSender(event, getMainWindow);
    if (!Number.isInteger(buildNo) || buildNo <= 0 || buildNo > 65535) {
      throw new Error('Invalid build number');
    }
    return updates.skipVersion(buildNo);
  });
  ipcMain.handle(SNOOZE_CHANNEL, async (event, durationMs) => {
    assertTrustedSender(event, getMainWindow);
    if (durationMs !== undefined && durationMs !== null && (!Number.isFinite(durationMs) || durationMs < 0)) {
      throw new Error('Invalid snooze duration');
    }
    return updates.snooze(durationMs);
  });
  ipcMain.handle(SET_PREFERENCES_CHANNEL, async (event, prefs) => {
    assertTrustedSender(event, getMainWindow);
    if (!prefs || typeof prefs !== 'object' || Array.isArray(prefs)) {
      throw new Error('Invalid update preferences');
    }
    return updates.setPreferences(prefs);
  });
  ipcMain.handle(MARK_CHANGELOG_SEEN_CHANNEL, async (event, buildNo) => {
    assertTrustedSender(event, getMainWindow);
    if (!Number.isInteger(buildNo) || buildNo <= 0 || buildNo > 65535) {
      throw new Error('Invalid build number');
    }
    return updates.markChangelogSeen(buildNo);
  });
  ipcMain.handle(DOWNLOAD_CHANNEL, async event => {
    assertTrustedSender(event, getMainWindow);
    return updates.download();
  });
  ipcMain.handle(INSTALL_CHANNEL, async (event, attemptId) => {
    assertTrustedSender(event, getMainWindow);
    if (typeof attemptId !== 'string' || !/^[A-Za-z0-9._-]{1,128}$/.test(attemptId)) {
      throw new Error('Invalid attempt id');
    }
    return updates.install(attemptId);
  });
  ipcMain.handle(CANCEL_CHANNEL, async (event, attemptId) => {
    assertTrustedSender(event, getMainWindow);
    if (typeof attemptId !== 'string' || !/^[A-Za-z0-9._-]{1,128}$/.test(attemptId)) {
      throw new Error('Invalid attempt id');
    }
    return updates.cancel(attemptId);
  });
  ipcMain.handle(SET_ACCOUNT_CHANNEL, async (event, subject) => {
    assertTrustedSender(event, getMainWindow);
    if (typeof subject !== 'string' || !subject.trim() || subject.length > 128) {
      throw new Error('Invalid account context');
    }
    return updates.setAccountContext(subject);
  });

  if (typeof updates.subscribe === 'function') {
    return updates.subscribe(snapshot => {
      const win = typeof getMainWindow === 'function' ? getMainWindow() : null;
      if (!win || (typeof win.isDestroyed === 'function' && win.isDestroyed()) || !win.webContents) {
        return;
      }
      try {
        win.webContents.send(STATE_CHANGED_CHANNEL, snapshot);
      } catch {
        // 忽略窗口关闭瞬间 IPC 广播异常
      }
    });
  }
  return () => {};
}

module.exports = {
  GET_STATE_CHANNEL,
  CHECK_CHANNEL,
  OPEN_PORTAL_CHANNEL,
  OPEN_RECOVERY_CHANNEL,
  DEFER_CHANNEL,
  SKIP_VERSION_CHANNEL,
  SNOOZE_CHANNEL,
  SET_PREFERENCES_CHANNEL,
  MARK_CHANGELOG_SEEN_CHANNEL,
  DOWNLOAD_CHANNEL,
  INSTALL_CHANNEL,
  CANCEL_CHANNEL,
  SET_ACCOUNT_CHANNEL,
  STATE_CHANGED_CHANNEL,
  registerWorkpalUpdatesIpc,
};
