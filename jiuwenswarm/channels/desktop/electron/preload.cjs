// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
const { contextBridge, ipcRenderer, webUtils } = require('electron');

const invoke = (channel, ...args) => ipcRenderer.invoke(channel, ...args);

const frontendOnly = (() => {
  try {
    return ipcRenderer.sendSync('desktop:is-frontend-only');
  } catch {
    return false;
  }
})();

const launchId = (() => {
  try {
    return ipcRenderer.sendSync('desktop:launch-id');
  } catch {
    return '';
  }
})();

const desktopApi = Object.freeze({
  isElectron: true,
  presentation: Object.freeze({
    open: config => invoke('desktop:presentation:open', config),
    update: (key, payload) => invoke('desktop:presentation:update', key, payload),
    close: key => invoke('desktop:presentation:close', key),
    transitionWorkspace: (key, options) => invoke('desktop:presentation:transition-workspace', key, options),
    respond: (generation, result) => invoke('desktop:presentation:respond', generation, result),
    resize: (key, width, height) => invoke('desktop:presentation:resize', key, width, height),
    move: (key, deltaX, deltaY) => invoke('desktop:presentation:move', key, deltaX, deltaY),
    hitTest: (key, interactive) => invoke('desktop:presentation:hit-test', key, interactive),
    children: (key, generation, windows) => invoke('desktop:presentation:children', key, generation, windows),
    onRequest: callback => {
      const listener = (_event, payload) => callback(payload);
      ipcRenderer.on('desktop:presentation:request', listener);
      return () => ipcRenderer.removeListener('desktop:presentation:request', listener);
    },
    onClosed: callback => {
      const listener = (_event, payload) => callback(payload);
      ipcRenderer.on('desktop:presentation:closed', listener);
      return () => ipcRenderer.removeListener('desktop:presentation:closed', listener);
    },
  }),
  launchId,
  apiBase: frontendOnly ? 'http://127.0.0.1:19000' : '',
  wsBase: frontendOnly ? 'ws://127.0.0.1:19000' : '',
  minimizeWindow: () => invoke('desktop:minimize-window'),
  focusWindow: () => invoke('desktop:focus-window'),
  toggleFullscreenWindow: () => invoke('desktop:toggle-fullscreen-window'),
  closeWindow: () => invoke('desktop:close-window'),
  getCloseAction: () => invoke('desktop:get-close-action'),
  setCloseAction: action => invoke('desktop:set-close-action', action),
  getAutoLaunch: () => invoke('desktop:get-auto-launch'),
  setAutoLaunch: enabled => invoke('desktop:set-auto-launch', Boolean(enabled)),
  openExternalUrl: url => invoke('desktop:open-external-url', url),
  openAppLink: url => invoke('desktop:open-app-link', url),
  openMarketApp: (appId, url, title, embedded) => invoke('desktop:open-market-app', appId, url, title, embedded === true),
  closeMarketApp: appId => invoke('desktop:close-market-app', appId),
  setMarketAppViewport: (appId, bounds, focus) => invoke('desktop:set-market-app-viewport', appId, bounds, focus === true),
  reloadMarketApp: appId => invoke('desktop:reload-market-app', appId),
  getMarketAppResources: () => invoke('desktop:market-app-resources'),
  captureOAuthToken: options => invoke('desktop:capture-oauth-token', options),
  exportShareImage: (sessionId, locale) => invoke('desktop:export-share-image', sessionId, locale),
  onShareImageExportProgress: callback => {
    const listener = (_event, progress) => callback(progress);
    ipcRenderer.on('desktop:share-image-export-progress', listener);
    return () => ipcRenderer.removeListener('desktop:share-image-export-progress', listener);
  },
  downloadFile: (url, filename) => invoke('desktop:download-file', url, filename),
  workpalUpdates: Object.freeze({
    getState: () => invoke('desktop:workpal-updates:get-state'),
    check: () => invoke('desktop:workpal-updates:check'),
    openPortal: () => invoke('desktop:workpal-updates:open-portal'),
    openRecovery: () => invoke('desktop:workpal-updates:open-recovery'),
    defer: () => invoke('desktop:workpal-updates:defer'),
    skipVersion: buildNo => invoke('desktop:workpal-updates:skip-version', buildNo),
    snooze: durationMs => invoke('desktop:workpal-updates:snooze', durationMs),
    setPreferences: prefs => invoke('desktop:workpal-updates:set-preferences', prefs),
    markChangelogSeen: buildNo => invoke('desktop:workpal-updates:mark-changelog-seen', buildNo),
    download: () => invoke('desktop:workpal-updates:download'),
    install: attemptId => invoke('desktop:workpal-updates:install', attemptId),
    cancel: attemptId => invoke('desktop:workpal-updates:cancel', attemptId),
    setAccountContext: subject => invoke('desktop:workpal-updates:set-account', subject),
    onStateChanged: callback => {
      const listener = (_event, state) => callback(state);
      ipcRenderer.on('desktop:workpal-updates:state-changed', listener);
      return () => ipcRenderer.removeListener('desktop:workpal-updates:state-changed', listener);
    },
  }),
  saveDataUrl: (dataUrl, filename) => invoke('desktop:save-data-url', dataUrl, filename),
  beginBlobSave: (filename, mimeType, totalSize) => invoke('desktop:begin-blob-save', filename, mimeType, totalSize),
  appendBlobSave: (transferId, encodedChunk) => invoke('desktop:append-blob-save', transferId, encodedChunk),
  finishBlobSave: transferId => invoke('desktop:finish-blob-save', transferId),
  abortBlobSave: transferId => invoke('desktop:abort-blob-save', transferId),
  selectProjectDirectory: () => invoke('desktop:select-project-directory'),
  selectLocalFiles: (allowMultiple, initialDir) => invoke('desktop:select-local-files', allowMultiple, initialDir),
  selectLocalFilePath: (initialPath, title) => invoke('desktop:select-local-file-path', initialPath, title),
  describeLocalFiles: paths => invoke('desktop:describe-local-files', paths),
  detectLocalApp: appId => invoke('desktop:detect-local-app', appId),
  openLocalApp: appId => invoke('desktop:open-local-app', appId),
  openLocalFile: filePath => invoke('desktop:open-local-file', filePath),
  showItemInFolder: filePath => invoke('desktop:show-item-in-folder', filePath),
  describeDroppedFiles: files => {
    // File objects cannot cross IPC. Resolve their native paths in the preload.
    const paths = Array.from(files, file => (
      webUtils && typeof webUtils.getPathForFile === 'function'
        ? webUtils.getPathForFile(file)
        : (file?.path || '')
    ));
    if (!paths.length || paths.some(filePath => !filePath)) {
      return Promise.resolve([]);
    }
    return invoke('desktop:describe-local-files', [...new Set(paths)]);
  },
  getClipboardFiles: () => invoke('desktop:get-clipboard-files'),
  pasteClipboard: () => invoke('desktop:paste-clipboard'),
  writeClipboardText: text => invoke('desktop:write-clipboard-text', text),
  clearHuaweiSignIn: () => invoke('auth:clear-huawei-sign-in'),
  onLayoutInvalidated: callback => {
    const listener = () => callback();
    ipcRenderer.on('desktop:layout-invalidated', listener);
    return () => ipcRenderer.removeListener('desktop:layout-invalidated', listener);
  },
  browser: Object.freeze({
    // Operations target a panel ID; listing is scoped to the conversation ID.
    navigate: (url, sessionId) => invoke('browser:navigate', url, sessionId),
    goBack: sessionId => invoke('browser:go-back', sessionId),
    goForward: sessionId => invoke('browser:go-forward', sessionId),
    reload: sessionId => invoke('browser:reload', sessionId),
    stop: sessionId => invoke('browser:stop', sessionId),
    setBounds: (bounds, sessionId) => invoke('browser:set-bounds', bounds, sessionId),
    setVisible: (visible, sessionId, focus) => invoke('browser:set-visible', visible, sessionId, focus !== false),
    listDownloads: () => invoke('browser:list-downloads'),
    downloadAction: (downloadId, action) => invoke('browser:download-action', downloadId, action),
    openDownload: downloadId => invoke('browser:open-download', downloadId),
    showDownloadInFolder: downloadId => invoke('browser:show-download-in-folder', downloadId),
    removeDownload: downloadId => invoke('browser:remove-download', downloadId),
    openDownloadsFolder: () => invoke('browser:open-downloads-folder'),
    onDownloadsChanged: callback => {
      const listener = (_event, downloads) => callback(downloads);
      ipcRenderer.on('browser:downloads-changed', listener);
      return () => ipcRenderer.removeListener('browser:downloads-changed', listener);
    },
    // Chrome 式下载气泡：锚定在工具栏下载按钮下方，原生子视图悬浮于浏览器内容之上。
    showDownloadBubble: anchorRect => invoke('browser:show-download-bubble', anchorRect),
    hideDownloadBubble: () => invoke('browser:hide-download-bubble'),
    onDownloadBubbleChanged: callback => {
      const listener = (_event, visible) => callback(visible);
      ipcRenderer.on('browser:download-bubble-changed', listener);
      return () => ipcRenderer.removeListener('browser:download-bubble-changed', listener);
    },
    setHeadless: headless => invoke('browser:set-headless', headless),
    getState: sessionId => invoke('browser:get-state', sessionId),
    listPanels: sessionId => invoke('browser:list-panels', sessionId),
    onPanelsChanged: callback => {
      const listener = (_event, panels) => callback(panels);
      ipcRenderer.on('browser:panels-changed', listener);
      return () => ipcRenderer.removeListener('browser:panels-changed', listener);
    },
    onStateChanged: callback => {
      const listener = (_event, state) => callback(state);
      ipcRenderer.on('browser:state-changed', listener);
      return () => ipcRenderer.removeListener('browser:state-changed', listener);
    },
  }),
  workbench: Object.freeze({
    open: (tabId, url, title, options) => invoke('workbench:open', tabId, url, title, options),
    setViewport: (tabId, bounds, focus, options) => invoke('workbench:set-viewport', tabId, bounds, focus === true, options),
    hideAll: () => invoke('workbench:hide-all'),
    captureThumbnail: tabId => invoke('workbench:capture-thumbnail', tabId),
    navigate: (tabId, url) => invoke('workbench:navigate', tabId, url),
    goBack: tabId => invoke('workbench:go-back', tabId),
    goForward: tabId => invoke('workbench:go-forward', tabId),
    reload: tabId => invoke('workbench:reload', tabId),
    popout: tabId => invoke('workbench:popout', tabId),
    dock: tabId => invoke('workbench:dock', tabId),
    setAlwaysOnTop: (tabId, pinned) => invoke('workbench:set-always-on-top', tabId, Boolean(pinned)),
    openExternal: url => invoke('workbench:open-external', url),
    close: tabId => invoke('workbench:close', tabId),
    clearSessionData: () => invoke('workbench:clear-session-data'),
    listTabs: () => invoke('workbench:list-tabs'),
    registerCatalogApps: apps => invoke('workbench:register-catalog-apps', apps),
    getCdpTarget: tabId => invoke('workbench:get-cdp-target', tabId),
    inspectPage: (tabId, options) => invoke('workbench:inspect-page', tabId, options),
    applyFillPlan: (tabId, items, policy, guardId) => invoke('workbench:apply-fill-plan', tabId, items, policy, guardId),
    executeAction: (tabId, action, policy) => invoke('workbench:execute-action', tabId, action, policy),
    setAiActive: (tabId, active) => invoke('workbench:set-ai-active', tabId, Boolean(active)),
    listApis: (tabId, keyword) => invoke('workbench:list-apis', tabId, keyword),
    getApiData: (tabId, reqId) => invoke('workbench:get-api-data', tabId, reqId),
    fetchPaginatedApi: (tabId, options) => invoke('workbench:fetch-paginated-api', tabId, options),
    acquireLease: (tabId, options) => invoke('workbench:acquire-lease', tabId, options),
    releaseLease: (tabId, leaseId) => invoke('workbench:release-lease', tabId, leaseId),
    acquireMultiLease: (requests, options) => invoke('workbench:acquire-multi-lease', requests, options),
    undoLastFill: tabId => invoke('workbench:undo-last-fill', tabId),
    clearHighlights: tabId => invoke('workbench:clear-highlights', tabId),
    startRecording: tabId => invoke('workbench:start-recording', tabId),
    pauseRecording: (tabId, id, paused) => invoke('workbench:pause-recording', tabId, id, paused),
    stopRecording: (tabId, id) => invoke('workbench:stop-recording', tabId, id),
    getRecordingStatus: tabId => invoke('workbench:get-recording-status', tabId),
    pickTargetElement: (tabId, options) => invoke('workbench:pick-target', tabId, options),
    cancelPickTarget: tabId => invoke('workbench:cancel-pick-target', tabId),
    onTabStateChanged: callback => {
      const listener = (_event, state) => callback(state);
      ipcRenderer.on('workbench:tab-state', listener);
      return () => ipcRenderer.removeListener('workbench:tab-state', listener);
    },
    onDownloadCompleted: callback => {
      const listener = (_event, payload) => callback(payload);
      ipcRenderer.on('workbench:download-completed', listener);
      return () => ipcRenderer.removeListener('workbench:download-completed', listener);
    },
    onSelectionAction: callback => {
      const listener = (_event, payload) => callback(payload);
      ipcRenderer.on('workbench:selection-action', listener);
      return () => ipcRenderer.removeListener('workbench:selection-action', listener);
    },
    onQuickLauncherToggle: callback => {
      const listener = () => callback();
      ipcRenderer.on('workbench:quick-launcher-toggle', listener);
      return () => ipcRenderer.removeListener('workbench:quick-launcher-toggle', listener);
    },
    onAutomationInterrupt: callback => {
      const listener = (_event, payload) => callback(payload);
      ipcRenderer.on('workbench:automation-interrupt', listener);
      return () => ipcRenderer.removeListener('workbench:automation-interrupt', listener);
    },
    onViewFocused: callback => {
      const listener = (_event, payload) => callback(payload);
      ipcRenderer.on('workbench:view-focused', listener);
      return () => ipcRenderer.removeListener('workbench:view-focused', listener);
    },
    onToggleDrawerShortcut: callback => {
      const listener = (_event, payload) => callback(payload);
      ipcRenderer.on('workbench:toggle-drawer-shortcut', listener);
      return () => ipcRenderer.removeListener('workbench:toggle-drawer-shortcut', listener);
    },
  }),
});

contextBridge.exposeInMainWorld('jiuwenDesktop', desktopApi);

// Keep the existing frontend desktop calls working while pywebview and Electron
// coexist. New desktop-only functionality should use window.jiuwenDesktop.
contextBridge.exposeInMainWorld('pywebview', {
  api: {
    minimize_window: desktopApi.minimizeWindow,
    toggle_fullscreen_window: desktopApi.toggleFullscreenWindow,
    close_window: desktopApi.closeWindow,
    get_close_action: desktopApi.getCloseAction,
    set_close_action: desktopApi.setCloseAction,
    open_external_url: desktopApi.openExternalUrl,
    open_app_link: desktopApi.openAppLink,
    capture_oauth_token: desktopApi.captureOAuthToken,
    download_file: desktopApi.downloadFile,
    save_data_url: desktopApi.saveDataUrl,
    begin_blob_save: desktopApi.beginBlobSave,
    append_blob_save: desktopApi.appendBlobSave,
    finish_blob_save: desktopApi.finishBlobSave,
    abort_blob_save: desktopApi.abortBlobSave,
    select_project_directory: desktopApi.selectProjectDirectory,
    select_local_files: desktopApi.selectLocalFiles,
    select_local_file_path: desktopApi.selectLocalFilePath,
    describe_local_files: desktopApi.describeLocalFiles,
    open_local_file: desktopApi.openLocalFile,
    show_item_in_folder: desktopApi.showItemInFolder,
    get_clipboard_files: desktopApi.getClipboardFiles,
    paste_clipboard: desktopApi.pasteClipboard,
    write_clipboard_text: desktopApi.writeClipboardText,
  },
});
