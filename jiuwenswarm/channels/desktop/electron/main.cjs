const { app, BaseWindow, BrowserWindow, clipboard, desktopCapturer, dialog, globalShortcut, ipcMain, Menu, net, safeStorage, screen, session, shell, Tray, View, WebContentsView } = require('electron');
const { spawn, execFile } = require('node:child_process');
const { randomBytes, randomUUID } = require('node:crypto');
const { inspect } = require('node:util');
const fs = require('node:fs/promises');
const fsSync = require('node:fs');
const nodeHttp = require('node:http');
const nodeNet = require('node:net');
const os = require('node:os');
const path = require('node:path');
const { Readable } = require('node:stream');
const { pipeline } = require('node:stream/promises');
const { reserveLoopbackPortSync, waitForOwnedCdpTarget } = require('./cdp_port.cjs');
const { createShareImageExporter } = require('./share_image_export.cjs');
const { registerDisplayMediaHandler } = require('./display_media_picker.cjs');
const { registerMediaDevicePermissions } = require('./media_device_permissions.cjs');
const { createApplicationPresentation } = require('./application_presentation.cjs');
const { detectLocalApp, openLocalApp } = require('./local_apps.cjs');
const {
  SHARED_BROWSER_PARTITION,
  panelIdentity,
  hasLiveLease,
  evictionCandidates,
  createTargetHandler,
  webContentsCanGoBack,
  webContentsCanGoForward,
  webContentsGoBack,
  webContentsGoForward,
  resolveDevToolsTargetId,
} = require('./browser_panels.cjs');
const { createBrowserDownloadService } = require('./browser_downloads.cjs');
const { createDownloadBubbleController } = require('./browser_download_bubble.cjs');
const { recordShutdownOutcome } = require('./update_shutdown.cjs');
const { createAutoLaunchManager, readJsonPreferences, updateJsonPreferences } = require('./auto_launch.cjs');
const {
  deriveCompatEnv: deriveGenesisCompatEnv,
  loadCaCertificatesForNode,
  resolveGenesisEnvironment,
  requireValidEnvironment,
  resolveUpdateEndpoints,
} = require('./genesis_env.cjs');
const { createWorkpalUpdates, loadInstallIdentity, registerWorkpalUpdatesIpc } = require('./workpal_updates');
const { createAppMarketWindows } = require('./app_market_windows.cjs');
const appMarketWindows = createAppMarketWindows(BaseWindow, WebContentsView, () => mainWindow, resolveIconPath, () => app.getAppMetrics(), () => app.getLocale());
const { WORKBENCH_PARTITION, createWorkbenchViews } = require('./workbench_views.cjs');
const workbenchViews = createWorkbenchViews({
  BaseWindow,
  View,
  WebContentsView,
  session,
  shell,
  screen,
  Menu,
  safeStorage,
  getUserDataDir: () => app.getPath('userData'),
  sessionPreloadPath: path.join(__dirname, 'workbench_session_preload.cjs'),
  getOwner: () => mainWindow,
  getIcon: resolveIconPath,
  onStateChanged: tabState => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('workbench:tab-state', tabState);
    }
  },
  onSelectionAction: payload => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('workbench:selection-action', payload);
    }
  },
  onAutomationInterrupt: payload => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('workbench:automation-interrupt', payload);
    }
  },
  onViewFocused: payload => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('workbench:view-focused', payload);
    }
  },
  onToggleDrawerShortcut: payload => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('workbench:toggle-drawer-shortcut', payload);
    }
  },
});
let updateShutdownReceipt = null;

const BACKEND_HOST = '127.0.0.1';
const FRONTEND_HOST = '127.0.0.1';
// Port-group layout mirrors jiuwenswarm.instance_manager.config.BASE_PORTS:
// one instance index occupies all five ports (+ index * 1000).
const BASE_PORTS = { agentServer: 18092, gatewayApi: 19000, gatewayInternal: 19001, frontend: 5173, officeTls: 5443 };
// Aligned with desktop_app.STARTUP_TIMEOUT_SECONDS: gateway binds the API port only
// after its ~60s agent-connect budget, so this must stay above that.
const STARTUP_TIMEOUT_MS = 120_000;
const isFrontendOnly = process.env.JIUWENSWARM_ELECTRON_FRONTEND_ONLY === '1' || (() => {
  try { return fsSync.existsSync(path.join(__dirname, '.frontend-only')); } catch { return false; }
})();
// 打包正式版不开放受信渲染器的 DevTools（会削弱 target 隔离的信任边界）；
// 测试构建（构建脚本写入 .test marker）与开发模式保留。
const isTestBuild = (() => {
  try { return fsSync.existsSync(path.join(__dirname, '.test')); } catch { return false; }
})();
const FRONTEND_ONLY_BACKEND_HOST = '127.0.0.1';
const FRONTEND_ONLY_BACKEND_PORT = 19000;
const CDP_TARGET_TIMEOUT_MS = 10_000;
const BROWSER_VIEW_MAX_CRASHES = 5;
const SERVICE_SHUTDOWN_TIMEOUT_MS = 5_000;
const RUNTIME_SHUTDOWN_TIMEOUT_MS = 30_000;
const SERVICE_KILL_TIMEOUT_MS = 1_500;
function getResolvedGenesisEnv() {
  return requireValidEnvironment(resolveGenesisEnvironment({
    envMap: process.env,
    isPackaged: Boolean(app && app.isPackaged),
    resourcesPath: process.resourcesPath || '',
    electronDir: __dirname,
    fsSync,
  }));
}

function getDefaultBrowserHomeUrl() {
  try {
    const resolved = getResolvedGenesisEnv();
    return resolved?.endpoints?.browser_home_url || 'about:blank';
  } catch {
    return 'about:blank';
  }
}

function getGenesisChildEnv(baseEnv = process.env) {
  const resolved = getResolvedGenesisEnv();
  return {
    ...baseEnv,
    ...deriveGenesisCompatEnv(resolved, { existingEnv: baseEnv }),
  };
}

function createCaAwareFetch(caCertificates) {
  if (!Array.isArray(caCertificates) || caCertificates.length === 0) return null;
  const httpMod = require('node:http');
  const httpsMod = require('node:https');
  return (url, options = {}) => new Promise((resolve, reject) => {
    let parsed;
    try {
      parsed = new URL(String(url));
    } catch (err) {
      reject(err);
      return;
    }
    const isHttps = parsed.protocol === 'https:';
    const transport = isHttps ? httpsMod : httpMod;
    const req = transport.request(
      parsed,
      {
        method: options.method || 'GET',
        headers: options.headers || {},
        ...(isHttps ? { ca: caCertificates } : {}),
      },
      res => {
        const chunks = [];
        res.on('data', chunk => chunks.push(chunk));
        res.on('end', () => {
          const text = Buffer.concat(chunks).toString('utf8');
          const status = res.statusCode || 0;
          resolve({
            ok: status >= 200 && status < 300,
            status,
            headers: {
              get: key => {
                const raw = res.headers[String(key || '').toLowerCase()];
                return Array.isArray(raw) ? raw.join(', ') : (raw || null);
              },
            },
            text: async () => text,
            json: async () => JSON.parse(text),
          });
        });
      },
    );
    const onAbort = () => {
      req.destroy(new Error('Aborted'));
    };
    if (options.signal) {
      if (options.signal.aborted) {
        onAbort();
        return;
      }
      options.signal.addEventListener('abort', onAbort, { once: true });
    }
    req.on('error', reject);
    if (options.body) req.write(options.body);
    req.end();
  });
}
const PLAYWRIGHT_MCP_PACKAGE = '@playwright/mcp@0.0.78';
const TARGET_MCP_WRAPPER_PATH = path.join(__dirname, 'target_mcp_wrapper.cjs');
const PNG_DATA_URL_PREFIX = 'data:image/png;base64,';
const PNG_SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
const DESKTOP_BLOB_CHUNK_SIZE = 1024 * 1024;
const MAX_JAVASCRIPT_SAFE_INTEGER = 9_007_199_254_740_991;
const DESKTOP_WINDOW_PREFERENCES_FILENAME = 'desktop-window.json';
const CLOSE_ACTION_ASK = 'ask';
const CLOSE_ACTION_HIDE = 'hide';
const CLOSE_ACTION_QUIT = 'quit';
// 桌面锁定: 每次启动生成一次性 token(对齐 desktop_app 的 token_urlsafe(32)),
// 仅注入 web 静态服务子进程; 首导航 URL 携带 ?dt=<token> 换取 HttpOnly Cookie,
// 本机浏览器直开对话页时返回 403。
const desktopLockToken = randomBytes(32).toString('base64url');
const browserResolverToken = randomBytes(32).toString('base64url');
const recoverySessionId = randomUUID();
const forceManagedBrowser = /^(1|true|yes|on)$/i.test(process.env.JIUWENSWARM_BROWSER_FORCE_MANAGED || '');
const VITE_DEV_MODE = process.argv.includes('--vite-dev');
const ELECTRON_CDP_PORT = Number.parseInt(process.env.JIUWENSWARM_ELECTRON_CDP_PORT || '', 10);
let cdpPort = Number.isInteger(ELECTRON_CDP_PORT) && ELECTRON_CDP_PORT >= 1 && ELECTRON_CDP_PORT <= 65535
  ? ELECTRON_CDP_PORT
  : 0;

function isPortAvailable(port) {
  return new Promise(resolve => {
    const tester = nodeNet.createServer();
    tester.once('error', () => resolve(false));
    tester.once('listening', () => {
      tester.close(() => resolve(true));
    });
    tester.listen({ host: BACKEND_HOST, port, exclusive: true });
  });
}

// 对齐 desktop_app.DESKTOP_PORT_SCAN_RANGE = 10: base + index*1000 最多扫 10 组。
async function findAvailablePorts(scanRange = 10) {
  for (let i = 0; i < scanRange; i++) {
    const offset = i * 1000;
    const ports = Object.fromEntries(
      Object.entries(BASE_PORTS).map(([name, base]) => [name, base + offset]),
    );
    let groupAvailable = true;
    for (const port of Object.values(ports)) {
      if (!(await isPortAvailable(port))) {
        groupAvailable = false;
        break;
      }
    }
    if (groupAvailable) return ports;
  }
  throw new Error(`No available port group within scan_range=${scanRange}`);
}

let hasCdp = false;

function mainLogPath() {
  return path.join(userWorkspaceDir(), 'logs', 'electron-main.log');
}

function installMainConsoleTee() {
  // 双击启动的 GUI 应用没有控制台，主进程日志（含启动失败的完整原因）会全部
  // 丢失——首次冷启动子进程崩溃的诊断曾因此只剩旁证。打包模式把 console 输出
  // 同步落盘到与子服务日志同目录的 electron-main.log（对应 Python 桌面的
  // desktop.log）。dev 模式保持原样。
  if (!app.isPackaged) return;
  try {
    fsSync.mkdirSync(path.dirname(mainLogPath()), { recursive: true });
    const fd = fsSync.openSync(mainLogPath(), 'a');
    const format = args => args
      .map(arg => (typeof arg === 'string' ? arg : inspect(arg, { depth: 4 })))
      .join(' ');
    const append = (level, args) => {
      try {
        fsSync.appendFileSync(fd, `${new Date().toISOString()} ${level} ${format(args)}\n`);
      } catch { /* 日志失败绝不影响主流程 */ }
    };
    const originalLog = console.log.bind(console);
    const originalError = console.error.bind(console);
    console.log = (...args) => { append('INFO', args); originalLog(...args); };
    console.error = (...args) => { append('ERROR', args); originalError(...args); };
    console.log(`[electron] === main start pid=${process.pid} version=${app.getVersion()} argv=${JSON.stringify(process.argv)} ===`);
  } catch { /* best effort */ }
}

installMainConsoleTee();

if (app.isPackaged && cdpPort === 0) {
  try {
    // Port 0 enables Chromium's AutomationControlled feature in every window,
    // including human-operated OAuth windows. Pass an allocated non-zero port.
    cdpPort = reserveLoopbackPortSync();
  } catch (error) {
    console.error('[electron] failed to reserve CDP port; browser sideview disabled', error);
  }
}
if (cdpPort > 0) {
  app.commandLine.appendSwitch('remote-debugging-address', BACKEND_HOST);
  app.commandLine.appendSwitch('remote-debugging-port', String(cdpPort));
} else if (!app.isPackaged) {
  throw new Error('Electron must be started through launch.cjs with a valid loopback CDP port');
}

let mainWindow = null;
let applicationPresentation = null;
let tray = null;
let closePromptPromise = null;
let quitRequested = false;
// Pages are isolated by conversation/member; their persistent login profile is shared.
const browserViews = new Map();
const browserPanelIdentities = new Map();
const MAX_BROWSER_SESSION_VIEWS = 8;
// 每会话最后浏览的页面 URL：视图被 LRU 回收后重建时还原用。持久化到
// userData/browser-session-urls.json，重启后同样还原（防抖 2s 落盘 + 退出冲刷）。
const sessionLastUrls = new Map();
const BROWSER_SESSION_URLS_FILENAME = 'browser-session-urls.json';
const SESSION_URLS_SAVE_DEBOUNCE_MS = 2_000;
let sessionUrlsSaveTimer = null;
// 下载历史持久化（对齐 Chrome 的下载记录跨重启保留），存储于 userData。
const BROWSER_DOWNLOADS_FILENAME = 'browser-downloads.json';
const DOWNLOADS_SAVE_DEBOUNCE_MS = 2_000;
let downloadsSaveTimer = null;
let pendingDownloadsPayload = null;
let activePaneSessionId = '';
// Stay hidden until the renderer has loaded the saved browser.headless setting.
let browserHeadless = true;
let lastBrowserBounds = null;
let browserTargetResolver = null;
let currentFrontendUrl = '';
// 下载气泡（Chrome 式）：原生子视图悬浮在浏览器内容之上，懒创建、跨面板复用。
let downloadBubble = null;
let shuttingDown = false;
let shutdownComplete = false;
let shutdownPromise = null;
let finalShutdownPromise = null;
let requestedExitCode = 0;
const serviceProcesses = new Map();
// Resolved session port group (null before startWebService / FrontendOnly mode).
let sessionPorts = null;
let recoveryRestartSignalPath = '';
let recoveryRestartWatcher = null;
let backendRestartInProgress = false;
const intentionallyStoppedProcesses = new WeakSet();

function repositoryRoot() {
  return path.resolve(__dirname, '..', '..', '..', '..');
}

function backendExecutable() {
  // Backend exe name follows build_config.executable_name; probe current name
  // first and keep the legacy name as fallback so older bundles still launch.
  const candidates = process.platform === 'win32'
    ? ['workswarm.exe', 'jiuwenswarm.exe']
    : ['workswarm', 'jiuwenswarm'];
  const backendDir = path.join(process.resourcesPath, 'backend');
  for (const executableName of candidates) {
    const candidate = path.join(backendDir, executableName);
    if (fsSync.existsSync(candidate)) return candidate;
  }
  return path.join(backendDir, candidates[0]);
}

function serviceWorkingDirectory() {
  return app.isPackaged ? path.dirname(backendExecutable()) : repositoryRoot();
}

function frontendDir() {
  return path.join(__dirname, '..', '..', 'web', 'frontend');
}

const logStreams = new Map();

function logStreamFor(name) {
  if (!app.isPackaged) return 'inherit';
  if (logStreams.has(name)) return logStreams.get(name);
  const logDir = path.join(userWorkspaceDir(), 'logs');
  const logFile = path.join(logDir, `electron-${name}.log`);
  let fd;
  try {
    fsSync.mkdirSync(logDir, { recursive: true });
    fd = fsSync.openSync(logFile, 'a');
  } catch (error) {
    console.error(`[electron] failed to open ${name} service log, falling back to 'ignore'`, error);
    return 'ignore';
  }
  logStreams.set(name, fd);
  console.log(`[electron] ${name} service log: ${logFile}`);
  return fd;
}

function serviceCommand(name, extraArgs = []) {
  if (app.isPackaged) {
    const flags = { web: '--desktop-run-web', agent: '--desktop-run-agent', gateway: '--desktop-run-gateway', lifecycle: '--desktop-run-worker-lifecycle', recovery: '--extension-recovery-sidecar' };
    const flag = flags[name];
    if (!flag) throw new Error(`Unknown service name: ${name}`);
    return { command: backendExecutable(), args: [flag, ...extraArgs] };
  }

  if (name === 'web' && VITE_DEV_MODE) {
    const viteBin = path.join(frontendDir(), 'node_modules', 'vite', 'bin', 'vite.js');
    return { command: process.execPath, args: [viteBin] };
  }
  const moduleNames = {
    agent: 'jiuwenswarm.server.app_agentserver',
    gateway: 'jiuwenswarm.channels.desktop.gateway_entry',
    web: 'jiuwenswarm.channels.web.app_web',
    lifecycle: 'jiuwenswarm.server.supervisor.shutdown',
    recovery: 'jiuwenswarm.common.system_plugin_recovery_sidecar',
  };
  const moduleName = moduleNames[name];
  if (!moduleName) throw new Error(`Unknown service name: ${name}`);
  return {
    command: 'uv',
    args: ['run', 'python', '-m', moduleName, ...extraArgs],
  };
}

function assertServiceStartAllowed() {
  if (shuttingDown) throw new Error('Application is shutting down; service startup cancelled');
}

function resolveDefaultTasksDir() {
  const configured = String(process.env.JIUWENSWARM_TASKS_DIR || '').trim();
  if (configured) return configured;
  try {
    if (process.platform === 'linux') {
      const homeDir = app.getPath('home');
      return homeDir ? path.join(homeDir, 'WorkPal') : '';
    }
    const documentsDir = app.getPath('documents');
    if (documentsDir) return path.join(documentsDir, 'WorkPal');
  } catch {
    // Fall back to Python's default Documents / writable-fallback resolution.
  }
  return '';
}

function spawnService(name, ports, extraArgs = []) {
  // Keep the guard, spawn and registration synchronous with the shutdown snapshot.
  assertServiceStartAllowed();
  const { command, args } = serviceCommand(name, extraArgs);
  const env = {
    ...getGenesisChildEnv(process.env),
    JIUWENSWARM_DESKTOP: '1',
    JIUWENSWARM_ELECTRON: '1',
    JIUWENSWARM_ELECTRON_PID: String(process.pid),
    ...(name === 'gateway' ? { WORKPAL_UPDATES_ISOLATION: '1' } : {}),
  };
  const defaultTasksDir = resolveDefaultTasksDir();
  if (defaultTasksDir) {
    env.JIUWENSWARM_TASKS_DIR = defaultTasksDir;
  }
  if (!String(env.GENESIS_ENV_CONFIG_PATH || '').trim()) {
    const packagedGenesisEnv = path.join(__dirname, 'genesis-env.json');
    if (fsSync.existsSync(packagedGenesisEnv)) {
      env.GENESIS_ENV_CONFIG_PATH = packagedGenesisEnv;
    }
  }
  // AgentServer only opens the loopback HTTP listener consumed by the workbench
  // runtime proxy when this flag is set (or http_server.enabled is true). The
  // dev start-backend.bat sets it, but packaged launches go straight through
  // here, so without it /api/genesis/workbench/runtime/turn proxies to a dead
  // port and the drawer reports HTTP 502.
  if (name === 'agent' || name === 'app') {
    env.WORKBENCH_LOCAL_RUNTIME = '1';
  }
  if (hasCdp && browserTargetResolver && !forceManagedBrowser) {
    const targetMcpDiagnosticLog = path.join(
      app.getPath('home'),
      '.jiuwenswarm',
      'agent',
      '.logs',
      'target_mcp_wrapper.log',
    );
    env.BROWSER_DRIVER = 'remote';
    env.BROWSER_SHARED_CONTROL = '1';
    env.PLAYWRIGHT_MCP_CDP_ENDPOINT = `http://${BACKEND_HOST}:${cdpPort}`;
    // 每会话隔离：不固定全局 TargetID。Python 侧按会话请求 resolver 拿到本会话
    // 视图的 TargetID，再注入该会话 MCP 配置的 env（原静态 TARGET_ID 通道废弃）。
    env.PLAYWRIGHT_MCP_TARGET_RESOLVER = `http://${BACKEND_HOST}:${browserTargetResolver.port}`;
    env.PLAYWRIGHT_MCP_DIAGNOSTIC_LOG = targetMcpDiagnosticLog;
    // openjiuwen intentionally forwards only an allowlisted MCP subprocess
    // environment. Use its supported extension map so the target adapter sees
    // the exact TargetID as well as the Electron CDP endpoint.
    env.PLAYWRIGHT_MCP_ENV_JSON = JSON.stringify({
      PLAYWRIGHT_MCP_CDP_ENDPOINT: env.PLAYWRIGHT_MCP_CDP_ENDPOINT,
      PLAYWRIGHT_MCP_TARGET_RESOLVER: env.PLAYWRIGHT_MCP_TARGET_RESOLVER,
      PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN: browserResolverToken,
      PLAYWRIGHT_MCP_DIAGNOSTIC_LOG: targetMcpDiagnosticLog,
      // 打包版 MCP 子进程即本应用 exe 以 Node 模式运行 wrapper，需要经由
      // openjiuwen 的 env 白名单转发该开关。
      ...(app.isPackaged ? { ELECTRON_RUN_AS_NODE: '1' } : {}),
    });
    // The upstream BrowserAgent honors PLAYWRIGHT_MCP_ARGS. Route it through
    // our exact-target adapter here, at the Electron/Python process boundary,
    // so an unmodified openjiuwen installation cannot see the trusted UI.
    if (app.isPackaged) {
      // 打包版不依赖用户机器的 Node.js/npx，也无需首启联网下载：MCP 运行时
      // （@playwright/mcp 及其依赖）由构建脚本装进 resources/app/node_modules，
      // wrapper 与其同级，require.resolve 可直接命中；用自身 exe 以 Node 模式
      // 运行 wrapper（ELECTRON_RUN_AS_NODE 经 ENV_JSON 转发）。
      env.PLAYWRIGHT_MCP_COMMAND = process.execPath;
      env.PLAYWRIGHT_MCP_ARGS = JSON.stringify([TARGET_MCP_WRAPPER_PATH]);
    } else {
      env.PLAYWRIGHT_MCP_COMMAND = 'npx';
      env.PLAYWRIGHT_MCP_ARGS = JSON.stringify([
        '-y',
        '--package',
        PLAYWRIGHT_MCP_PACKAGE,
        'node',
        TARGET_MCP_WRAPPER_PATH,
      ]);
    }
  }
  if (forceManagedBrowser) env.BROWSER_DRIVER = 'managed';
  // Mirror the Python desktop child env contract (desktop_app._build_child_env):
  // inject the full session port group so agent/gateway/web agree, and let the
  // children skip workspace preparation because the launcher did it once.
  env.JIUWENSWARM_RUNTIME_WORKSPACE_READY = '1';
  env.JIUWENSWARM_RECOVERY_SESSION_ID = recoverySessionId;
  if (recoveryRestartSignalPath) {
    env.JIUWENSWARM_RECOVERY_RESTART_SIGNAL_PATH = recoveryRestartSignalPath;
  }
  // 桌面锁定契约(desktop_app._build_child_env): 仅 web 静态服务注入 token,
  // 其他子进程不携带; Vite dev 模式的 web 子进程是 Vite 而非 app_web, 同样不注入。
  if (name === 'web' && !VITE_DEV_MODE) {
    env.JIUWENSWARM_DESKTOP_TOKEN = desktopLockToken;
  } else {
    delete env.JIUWENSWARM_DESKTOP_TOKEN;
  }
  // 启动诊断契约(desktop_app._build_child_env): 子进程失败时把 failure-*.json
  // 写入本会话诊断目录(冻结 exe 入口的 _write_child_error)。
  if (startupDiagnosticsDir) {
    env[STARTUP_DIAGNOSTICS_DIR_ENV] = startupDiagnosticsDir;
  }
  env.WEB_HOST = BACKEND_HOST;
  env.WEB_PORT = String(ports.gatewayApi);
  env.GATEWAY_PORT = String(ports.gatewayInternal);
  env.AGENT_SERVER_PORT = String(ports.agentServer);
  env.AGENT_PORT = String(ports.agentServer);
  env.FRONTEND_PORT = String(ports.frontend);
  env.OFFICE_TLS_PORT = String(ports.officeTls);
  // Gateway prefers AGENT_SERVER_URL over AGENT_SERVER_PORT; drop any stale
  // URL from the parent shell so the remapped port is used.
  delete env.AGENT_SERVER_URL;
  if (!env.JIUWENSWARM_START_CMD) {
    env.JIUWENSWARM_START_CMD = JSON.stringify([process.execPath, ...process.argv.slice(1)]);
  }
  if (name === 'web' && VITE_DEV_MODE) {
    env.ELECTRON_RUN_AS_NODE = '1';
  }

  const isViteDev = name === 'web' && VITE_DEV_MODE;
  const child = spawn(command, args, {
    cwd: isViteDev ? frontendDir() : serviceWorkingDirectory(),
    env,
    detached: process.platform !== 'win32',
    stdio: app.isPackaged ? ['ignore', logStreamFor(name), logStreamFor(name)] : 'inherit',
    windowsHide: !isViteDev,
    shell: false,
  });
  child.spawnEnvironment = env;
  serviceProcesses.set(name, child);
  child.once('exit', (code, signal) => {
    if (intentionallyStoppedProcesses.delete(child)) return;
    if (!shuttingDown) {
      console.error(`[electron] ${name} service exited early`, {
        code,
        signal,
      });
      // Keep the process-group identity until Electron exits. A uv wrapper can
      // exit before its Python descendants, and deleting this entry would make
      // the final cleanup lose ownership of that group.
      void terminateService(child).catch(error =>
        console.error('[electron] background service cleanup incomplete', error));
    }
  });
  child.once('error', error => {
    console.error(`[electron] failed to start ${name} service`, error);
  });
  return child;
}

function waitForTcp(host, port, child, timeoutMs = STARTUP_TIMEOUT_MS) {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve, reject) => {
    const attempt = () => {
      if (child.exitCode !== null || child.signalCode !== null) {
        reject(new Error(`Service for ${host}:${port} exited with code ${child.exitCode ?? `signal ${child.signalCode}`}`));
        return;
      }
      const socket = nodeNet.createConnection({ host, port });
      socket.setTimeout(1_500);
      socket.once('connect', () => {
        socket.destroy();
        resolve();
      });
      const retry = error => {
        socket.destroy();
        if (Date.now() >= deadline) {
          reject(new Error(`Timed out waiting for ${host}:${port}: ${error?.message || 'unavailable'}`));
          return;
        }
        setTimeout(attempt, 100);
      };
      socket.once('timeout', () => retry(new Error('socket timeout')));
      socket.once('error', retry);
    };
    attempt();
  });
}

async function waitForHttp(host, port, child, timeoutMs = STARTUP_TIMEOUT_MS) {
  const deadline = Date.now() + timeoutMs;
  const url = `http://${host}:${port}/`;
  for (;;) {
    if (child && (child.exitCode !== null || child.signalCode !== null)) {
      throw new Error(`Service for HTTP ${url} exited with code ${child.exitCode ?? `signal ${child.signalCode}`}`);
    }
    try {
      const response = await net.fetch(url);
      // 与 desktop_app._wait_for_http 一致: <500 即就绪(403 桌面锁定页等 4xx
      // 也算服务已起); 5xx 说明服务起来了但内部错误, 继续等待。
      if (response.status > 0 && response.status < 500) return;
    } catch (error) {
      if (Date.now() >= deadline) {
        throw new Error(`Timed out waiting for HTTP ${url}: ${error?.message || 'unavailable'}`);
      }
    }
    await new Promise(resolve => setTimeout(resolve, 100));
  }
}

function runToExit(command, args, { cwd } = {}) {
  const name = 'workspace-prepare';
  return new Promise((resolve, reject) => {
    assertServiceStartAllowed();
    const env = {
      ...process.env,
      JIUWENSWARM_DESKTOP: '1',
      JIUWENSWARM_ELECTRON: '1',
    };
    if (startupDiagnosticsDir) {
      env[STARTUP_DIAGNOSTICS_DIR_ENV] = startupDiagnosticsDir;
    }
    const child = spawn(command, args, {
      cwd: cwd ?? serviceWorkingDirectory(),
      env,
      detached: process.platform !== 'win32',
      stdio: app.isPackaged ? ['ignore', logStreamFor(name), logStreamFor(name)] : 'inherit',
      windowsHide: true,
      shell: false,
    });
    serviceProcesses.set(name, child);
    child.once('error', reject);
    child.once('exit', code => {
      if (code === 0) resolve();
      else reject(new Error(`${command} workspace preparation exited with code ${code ?? 'signal'}`));
    });
  });
}

function prepareRuntimeWorkspace() {
  // Aligned with the Python desktop launcher (desktop_app.start_services):
  // workspace migration/repair runs exactly once in the launcher, then
  // agent/gateway skip the same disk work via
  // JIUWENSWARM_RUNTIME_WORKSPACE_READY=1. This removes the app supervisor
  // process and its full cold-start import from the startup path.
  if (app.isPackaged) {
    return runToExit(backendExecutable(), ['--desktop-prepare-runtime-workspace']);
  }
  return runToExit('uv', [
    'run',
    'python',
    '-c',
    'from jiuwenswarm.common.utils import ensure_gateway_config, prepare_runtime_workspace; ' +
      'prepare_runtime_workspace(cleanup_stale_descs=False); ensure_gateway_config()',
  ]);
}

function watchBackendPair(agentProcess, gatewayProcess) {
  // Same paired-lifecycle rule as the Python desktop: if either backend exits
  // after startup, promptly stop its peer so it cannot keep ports, cron jobs,
  // or the gateway singleton lock alive.
  const watcher = setInterval(() => {
    if (shuttingDown) {
      clearInterval(watcher);
      return;
    }
    if (backendRestartInProgress) return;
    if (
      serviceProcesses.get('agent') !== agentProcess
      || serviceProcesses.get('gateway') !== gatewayProcess
    ) {
      clearInterval(watcher);
      return;
    }
    const agentExited = agentProcess.exitCode !== null;
    const gatewayExited = gatewayProcess.exitCode !== null;
    if (!agentExited && !gatewayExited) return;
    clearInterval(watcher);
    console.error('[electron] backend service exited after startup; terminating peer', {
      agentExited,
      gatewayExited,
    });
    if (agentExited && gatewayProcess.exitCode === null) {
      void terminateService(gatewayProcess).catch(error =>
        console.error('[electron] background service cleanup incomplete', error));
    }
    if (gatewayExited && agentProcess.exitCode === null) {
      void terminateService(agentProcess).catch(error =>
        console.error('[electron] background service cleanup incomplete', error));
    }
  }, 250);
}

async function consumeRecoveryRestartSignal() {
  if (!recoveryRestartSignalPath) return false;
  let request;
  try {
    request = JSON.parse(await fs.readFile(recoveryRestartSignalPath, 'utf8'));
  } catch (error) {
    if (error?.code !== 'ENOENT') {
      console.warn('[electron] could not read system plugin recovery restart request', error);
    }
    return false;
  }
  if (
    !request
    || request.session_id !== recoverySessionId
    || typeof request.not_before !== 'number'
  ) {
    await fs.unlink(recoveryRestartSignalPath).catch(() => {});
    return false;
  }
  if (Date.now() / 1000 < request.not_before) return false;
  await fs.unlink(recoveryRestartSignalPath).catch(() => {});
  return true;
}

async function restartBackendServices(ports) {
  if (backendRestartInProgress || shuttingDown) return false;
  backendRestartInProgress = true;
  const agent = serviceProcesses.get('agent');
  const current = [serviceProcesses.get('gateway'), agent].filter(Boolean);
  const restarted = [];
  const deadline = Date.now() + RUNTIME_SHUTDOWN_TIMEOUT_MS;
  try {
    for (const child of current) intentionallyStoppedProcesses.add(child);
    for (const child of current) {
      await terminateService(child);
      if (serviceTreeRunning(child)) throw new Error('Recovery service exit was not confirmed');
    }
    await shutdownResidentWorker(agent, Math.max(1, deadline - Date.now()));
    for (const [name, child] of serviceProcesses.entries()) {
      if (current.includes(child)) serviceProcesses.delete(name);
    }
    if (shuttingDown) return false;

    const agentProcess = spawnService('agent', ports);
    restarted.push(agentProcess);
    const gatewayProcess = spawnService('gateway', ports);
    restarted.push(gatewayProcess);
    await Promise.all([
      waitForTcp(BACKEND_HOST, ports.agentServer, agentProcess),
      waitForTcp(BACKEND_HOST, ports.gatewayApi, gatewayProcess),
    ]);
    if (shuttingDown) return false;
    watchBackendPair(agentProcess, gatewayProcess);
    console.log('[electron] AgentServer and Gateway restarted after system plugin recovery');
    return true;
  } catch (error) {
    console.error('[electron] backend restart after system plugin recovery failed', error);
    let cleanupComplete = true;
    for (const child of restarted.slice().reverse()) {
      intentionallyStoppedProcesses.add(child);
      try {
        await terminateService(child);
        if (serviceTreeRunning(child)) throw new Error('Replacement service exit was not confirmed');
      } catch (cleanupError) {
        cleanupComplete = false;
        console.error('[electron] recovery replacement cleanup incomplete', cleanupError);
      }
    }
    if (restarted.length && cleanupComplete) {
      try {
        await shutdownResidentWorker(restarted[0], Math.max(1, deadline - Date.now()));
      } catch (cleanupError) {
        console.error('[electron] recovery replacement Worker shutdown incomplete', cleanupError);
      }
    }
    return false;
  } finally {
    backendRestartInProgress = false;
  }
}

function watchRecoveryRestartRequests(ports) {
  if (recoveryRestartWatcher) clearInterval(recoveryRestartWatcher);
  let polling = false;
  recoveryRestartWatcher = setInterval(() => {
    if (shuttingDown) {
      clearInterval(recoveryRestartWatcher);
      recoveryRestartWatcher = null;
      return;
    }
    if (polling || backendRestartInProgress) return;
    polling = true;
    void consumeRecoveryRestartSignal().then(restartRequested => {
      if (restartRequested) return restartBackendServices(ports);
      return undefined;
    }).catch(error => {
      console.error('[electron] recovery restart request failed', error);
    }).finally(() => { polling = false; });
  }, 250);
}

// ─── Gateway 单例预检 ────────────────────────────────────────────────────────
// 对齐 desktop_app._preflight_gateway_singleton: 权威互斥由 Gateway 进程自身的
// OS 级文件锁(~/.jiuwenswarm/.gateway.lock.lock, portalocker 独占字节锁)保证;
// 预检只负责提前给出明确报错, 并等待升级重启中正在退出的旧 Gateway 释放
// (最多 15s, 每 0.5s 轮询)。
const GATEWAY_LOCK_FILENAME = '.gateway.lock';
const GATEWAY_PREFLIGHT_WAIT_MS = 15_000;

function userWorkspaceDir() {
  const home = process.env.JIUWENSWARM_HOME || app.getPath('home');
  return process.env.JIUWENSWARM_DATA_DIR || path.join(home, '.jiuwenswarm');
}

function desktopWindowPreferencesPath() {
  const workspaceDir = userWorkspaceDir();
  return path.join(workspaceDir, 'config', DESKTOP_WINDOW_PREFERENCES_FILENAME);
}

function loadCloseAction() {
  const payload = readJsonPreferences(desktopWindowPreferencesPath());
  return payload?.close_action === CLOSE_ACTION_ASK
    || payload?.close_action === CLOSE_ACTION_HIDE
    || payload?.close_action === CLOSE_ACTION_QUIT
    ? payload.close_action
    : null;
}

function saveCloseAction(action) {
  if (action !== CLOSE_ACTION_ASK && action !== CLOSE_ACTION_HIDE && action !== CLOSE_ACTION_QUIT) return false;
  try {
    updateJsonPreferences(desktopWindowPreferencesPath(), { close_action: action });
    return true;
  } catch (error) {
    console.error('[electron] failed to save window preferences', error);
    return false;
  }
}

const autoLaunchManager = createAutoLaunchManager({
  app,
  preferencesPath: desktopWindowPreferencesPath,
  defaultsCandidatePaths: [
    process.env.WORKPAL_DEFAULTS_PATH || '',
    path.join(__dirname, 'workpal-defaults.json'),
    path.join(process.resourcesPath || '', 'workpal-defaults.json'),
    path.resolve(__dirname, '..', '..', '..', 'resources', 'workpal-defaults.json'),
  ],
});

function shouldStartSilentlyInTray() {
  return process.platform === 'win32' && autoLaunchManager.isAutostartLaunch() && ensureTray();
}

function isPidAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return error?.code === 'EPERM';
  }
}

function isGatewayOsLockHeld(workspaceDir) {
  // 伴生 OS 锁文件被持有方以 [0,0x10000) 独占字节锁锁住(实测 Node readSync
  // 报 EBUSY)。文件缺失视为无持有者(对齐 Python 探测的 a+ 创建语义);
  // 其他打开失败按已持有处理(安全默认, 对齐 Python 的 OSError→True)。
  const osLockPath = path.join(workspaceDir, `${GATEWAY_LOCK_FILENAME}.lock`);
  let fd;
  try {
    fd = fsSync.openSync(osLockPath, 'r+');
  } catch (error) {
    return error?.code !== 'ENOENT';
  }
  try {
    fsSync.readSync(fd, Buffer.alloc(1), 0, 1, 0);
    return false;
  } catch {
    return true;
  } finally {
    try { fsSync.closeSync(fd); } catch { /* ignore */ }
  }
}

function findGatewayLockHolder(workspaceDir) {
  // 对齐 GatewayLock.find_holder: 元数据 pid 存活且伴生 OS 锁仍被持有才算数
  // (防 PID 复用误报)。.gateway.lock 元数据文件永不加锁、永远可读。
  const lockPath = path.join(workspaceDir, GATEWAY_LOCK_FILENAME);
  let data;
  try {
    data = JSON.parse(fsSync.readFileSync(lockPath, 'utf8'));
  } catch {
    return null;
  }
  if (!data || typeof data !== 'object' || Array.isArray(data)) return null;
  const pid = Number(data.pid) || 0;
  if (pid <= 0 || !isPidAlive(pid)) return null;
  if (!isGatewayOsLockHeld(workspaceDir)) return null;
  return data;
}

async function preflightGatewaySingleton() {
  const workspaceDir = userWorkspaceDir();
  let holder = findGatewayLockHolder(workspaceDir);
  if (holder === null) return;
  const deadline = Date.now() + GATEWAY_PREFLIGHT_WAIT_MS;
  while (holder !== null && Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, 500));
    holder = findGatewayLockHolder(workspaceDir);
  }
  if (holder !== null) {
    console.error('[electron] another Gateway is already serving this workspace', {
      pid: holder.pid,
      workspace: holder.workspace,
    });
    throw new Error(
      `Another Gateway instance is running (pid=${holder.pid}, `
      + `workspace=${holder.workspace}). Stop the existing one first.`,
    );
  }
}

const WARMUP_PACKAGES = [
  'jiuwenswarm',
  'openjiuwen',
  'pymilvus',
  'google',
  'a2ui',
  'sqlite_vec',
  'tree_sitter',
  'tiktoken',
  'tiktoken_ext',
];
const WARMUP_READ_BYTES = 64 * 1024;

async function warmupPackageDir(pkgDir) {
  let entries = [];
  try {
    entries = await fs.readdir(pkgDir, { withFileTypes: true });
  } catch {
    return;
  }
  for (const entry of entries) {
    const entryPath = path.join(pkgDir, entry.name);
    if (entry.isDirectory()) {
      await warmupPackageDir(entryPath);
      continue;
    }
    try {
      const handle = await fs.open(entryPath, 'r');
      try {
        await handle.read(Buffer.alloc(WARMUP_READ_BYTES), 0, WARMUP_READ_BYTES, 0);
      } finally {
        await handle.close();
      }
    } catch { /* best-effort prefetch */ }
  }
}

function startBackendPageCacheWarmup() {
  // Frozen backend children pay a slow first read of .pyd/.py files from disk.
  // Prefetch the head of each file in the key packages into the OS page cache
  // in the background (aligned with desktop_app._warmup_page_cache_background)
  // so the reads overlap with process spawning instead of serializing it.
  // Dev mode skips this: uv already has warm pyc and OS cache.
  if (!app.isPackaged) return;
  const internalDir = path.join(process.resourcesPath, 'backend', '_internal');
  void (async () => {
    for (const pkg of WARMUP_PACKAGES) {
      await warmupPackageDir(path.join(internalDir, pkg));
    }
  })().catch(() => {});
}

function frontendOnlyUrl() {
  if (VITE_DEV_MODE) {
    return String(process.env.JIUWENSWARM_ELECTRON_DEV_URL || 'http://127.0.0.1:5173').replace(/\/$/, '');
  }
  const localIndex = path.join(__dirname, 'dist', 'index.html');
  if (!fsSync.existsSync(localIndex)) {
    throw new Error(`FrontendOnly: dist/index.html not found at ${localIndex}`);
  }
  return `file://${localIndex.replace(/\\/g, '/')}`;
}

function desktopEntryUrl(baseUrl) {
  // 对齐 desktop_app.DesktopRuntime.frontend_url: 首导航带 ?dt=<token>,
  // web 静态服务据此下发 HttpOnly Cookie 并 302 到去掉 token 的干净 URL。
  return `${baseUrl}/?dt=${encodeURIComponent(desktopLockToken)}`;
}

async function startWebService(onWebReady) {
  // 诊断会话目录必须在首个子进程 spawn 前创建(env 注入)。
  createStartupDiagnosticsSession();
  const ports = await findAvailablePorts();
  sessionPorts = ports;
  console.log('[electron] Ports:', ports);
  startBackendPageCacheWarmup();

  // Aligned with the Python desktop flow: the web service only depends on
  // static assets/proxying, so it starts first and triggers early navigation
  // as soon as its HTTP server answers - the frontend reconnect logic covers
  // the remaining backend bring-up, so there is no need to serialize on it.
  const webProcess = spawnService('web', ports, [
    '--host',
    FRONTEND_HOST,
    '--port',
    String(ports.frontend),
    '--proxy-target',
    `http://${BACKEND_HOST}:${ports.gatewayApi}`,
  ]);
  const webReady = waitForHttp(FRONTEND_HOST, ports.frontend, webProcess);
  void webReady.then(() => {
    const baseUrl = `http://${FRONTEND_HOST}:${ports.frontend}`;
    // 日志只记不含 token 的展示 URL(desktop_app.frontend_display_url 语义)。
    console.log(`[electron] web ready, navigating early to ${baseUrl}`);
    const entryUrl = VITE_DEV_MODE ? baseUrl : desktopEntryUrl(baseUrl);
    if (typeof onWebReady === 'function') onWebReady(entryUrl);
  }, () => {});
  return { ports, webProcess, webReady };
}

async function startBackendServices({ ports, webProcess, webReady }) {
  // Spawned after the per-session target resolver is listening: agent/gateway
  // consume PLAYWRIGHT_MCP_TARGET_RESOLVER through their spawn env.
  let agentProcess = null;
  let gatewayProcess = null;
  if (shuttingDown) return;
  let recoveryProcess = null;
  try {
    await prepareRuntimeWorkspace();
    if (shuttingDown) return;
    recoveryRestartSignalPath = path.join(app.getPath('userData'), 'system-plugin-recovery-restart.json');
    await fs.mkdir(path.dirname(recoveryRestartSignalPath), { recursive: true });
    await fs.unlink(recoveryRestartSignalPath).catch(() => {});
    if (shuttingDown) return;
    recoveryProcess = spawnService('recovery', ports);
    agentProcess = spawnService('agent', ports);
    gatewayProcess = spawnService('gateway', ports);

    // Both backend readiness waits run in parallel; the first failure tears
    // down the whole group so the other wait exits via its child exit check
    // instead of waiting for the full timeout.
    await Promise.all([
      waitForTcp(BACKEND_HOST, ports.agentServer, agentProcess),
      waitForTcp(BACKEND_HOST, ports.gatewayApi, gatewayProcess),
      webReady,
    ]);
  } catch (error) {
    // Quit owns cleanup. A cancelled preparation/readiness wait is not a startup failure.
    if (shuttingDown) return;
    const recoveryAvailable = Boolean(recoveryProcess && serviceTreeRunning(recoveryProcess));
    let webAvailable = false;
    if (recoveryAvailable && webProcess) {
      try {
        await webReady;
        webAvailable = serviceTreeRunning(webProcess);
      } catch {
        webAvailable = false;
      }
    }
    if (recoveryAvailable && webAvailable) {
      const failedBackends = [agentProcess, gatewayProcess].filter(Boolean);
      for (const child of failedBackends) intentionallyStoppedProcesses.add(child);
      const cleanupResults = await Promise.allSettled(failedBackends.map(terminateService));
      for (const result of cleanupResults) {
        if (result.status === 'rejected') {
          console.error('[electron] failed backend startup cleanup incomplete', result.reason);
        }
      }
      for (const [name, child] of serviceProcesses.entries()) {
        if (failedBackends.includes(child) && !serviceTreeRunning(child)) {
          serviceProcesses.delete(name);
        }
      }
      watchRecoveryRestartRequests(ports);
      console.error(
        '[electron] backend startup failed; keeping Web and recovery services available',
        error,
      );
      return;
    }
    for (const child of [webProcess, recoveryProcess, agentProcess, gatewayProcess]) {
      if (child) {
        void terminateService(child).catch(error =>
          console.error('[electron] background service cleanup incomplete', error));
      }
    }
    throw error;
  }

  if (shuttingDown) return;
  watchBackendPair(agentProcess, gatewayProcess);
  watchRecoveryRestartRequests(ports);
  // 健康启动不产生 failure 记录, 删除空的会话诊断目录避免累积
  // (对齐 desktop_app; 非空目录保留)。
  if (startupDiagnosticsDir) {
    await fs.rmdir(startupDiagnosticsDir).catch(() => {});
  }
  console.log(`[electron] services ready: http://${FRONTEND_HOST}:${ports.frontend}`);
}

function signalServiceTree(child, signal) {
  if (!child?.pid) return false;
  try {
    if (process.platform === 'win32') {
      if (serviceProcesses.get('agent') === child) {
        const timeout = signal === 'SIGKILL' ? SERVICE_KILL_TIMEOUT_MS : SERVICE_SHUTDOWN_TIMEOUT_MS;
        const { command, args } = serviceCommand('lifecycle', [
          '--detach-front', String(child.pid), '--timeout', String(timeout / 1000),
          ...(signal === 'SIGKILL' ? ['--force'] : []),
        ]);
        const helper = spawn(command, args, { windowsHide: true, stdio: 'ignore', cwd: serviceWorkingDirectory(), env: child.spawnEnvironment || process.env });
        child.frontDetachPromise = new Promise((resolve, reject) => {
          // The helper starts its own budget after Python has initialized.
          const timer = setTimeout(() => {
            helper.kill();
            reject(new Error('Front detach helper exceeded deadline'));
          }, timeout + 2_000);
          helper.once('error', error => { clearTimeout(timer); reject(error); });
          helper.once('exit', code => {
            clearTimeout(timer);
            if (code === 0) resolve();
            else reject(new Error(`Front detach incomplete (exit=${code})`));
          });
        });
        void child.frontDetachPromise.catch(error => console.error('[electron] Front detach helper failed', error));
        helper.unref();
        return true;
      }
      const taskkill = spawn('taskkill', ['/pid', String(child.pid), '/t', '/f'], {
        windowsHide: true,
        stdio: 'ignore',
      });
      taskkill.unref();
    } else {
      process.kill(-child.pid, signal);
    }
    return true;
  } catch (error) {
    if (error?.code !== 'ESRCH') {
      console.warn(`[electron] failed to send ${signal} to service tree`, error);
    }
    return false;
  }
}

function serviceTreeRunning(child) {
  if (!child?.pid) return false;
  if (process.platform === 'win32') return child.exitCode === null;
  try {
    process.kill(-child.pid, 0);
    return true;
  } catch (error) {
    return error?.code !== 'ESRCH';
  }
}

function waitForServiceTreeExit(child, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  return new Promise(resolve => {
    const poll = () => {
      if (!serviceTreeRunning(child)) {
        resolve(true);
        return;
      }
      if (Date.now() >= deadline) {
        resolve(false);
        return;
      }
      setTimeout(poll, 100);
    };
    poll();
  });
}

async function terminateService(child) {
  if (!child?.pid) return;
  if (!serviceTreeRunning(child)) {
    await child.frontDetachPromise;
    return;
  }
  const signaled = signalServiceTree(child, 'SIGTERM');
  try {
    if (!signaled) throw new Error('Failed to start service shutdown');
    const stopped = await waitForServiceTreeExit(child, SERVICE_SHUTDOWN_TIMEOUT_MS);
    await child.frontDetachPromise;
    if (stopped || !serviceTreeRunning(child)) return;
  } catch (error) {
    console.warn('[electron] graceful Front detach incomplete', error);
    if (!serviceTreeRunning(child)) throw error;
  }

  console.warn(`[electron] service tree ${child.pid} did not stop after SIGTERM; forcing shutdown`);
  if (!signalServiceTree(child, 'SIGKILL')) throw new Error('Failed to start forced service shutdown');
  const stopped = await waitForServiceTreeExit(child, SERVICE_KILL_TIMEOUT_MS);
  await child.frontDetachPromise;
  if (!stopped) {
    throw new Error(`Service tree ${child.pid} is still running after SIGKILL`);
  }
}

async function shutdownResidentWorker(agent, timeoutMs) {
  const { command, args } = serviceCommand('lifecycle', ['--shutdown-worker', '--timeout', String(timeoutMs / 1000)]);
  await new Promise((resolve, reject) => {
    const helper = spawn(command, args, { windowsHide: true, stdio: 'inherit', cwd: serviceWorkingDirectory(), env: agent?.spawnEnvironment || process.env });
    const timer = setTimeout(() => { helper.kill(); reject(new Error('Worker shutdown helper exceeded deadline')); }, timeoutMs + 500);
    helper.once('error', error => { clearTimeout(timer); reject(error); });
    helper.once('exit', code => {
      clearTimeout(timer);
      if (code !== 0) reject(new Error(`Worker shutdown incomplete (exit=${code})`));
      else resolve();
    });
  });
}

function stopServices() {
  if (shutdownPromise) return shutdownPromise;
  shuttingDown = true;
  if (recoveryRestartWatcher) {
    clearInterval(recoveryRestartWatcher);
    recoveryRestartWatcher = null;
  }
  const services = [...serviceProcesses.entries()];
  for (const [name, child] of services) {
    console.log(`[electron] stopping ${name} service tree`, { pid: child.pid });
  }
  const deadline = Date.now() + RUNTIME_SHUTDOWN_TIMEOUT_MS;
  shutdownPromise = Promise.allSettled(services.map(async ([, child]) => {
    await terminateService(child);
    if (serviceTreeRunning(child)) throw new Error(`Service tree ${child.pid} is still running`);
  })).then(async results => {
    let failure = null;
    for (const result of results) {
      if (result.status === 'rejected') {
        console.error('[electron] service shutdown failed', result.reason);
        failure ||= result.reason;
      }
    }
    // A previous Front may have left this deployment's resident Worker alive,
    // even when Quit precedes this launch's AgentServer registration.
    if (!isFrontendOnly) {
      const remaining = Math.max(1, deadline - Date.now());
      const agent = services.find(([name]) => name === 'agent')?.[1];
      try {
        await shutdownResidentWorker(agent, remaining);
      } catch (error) {
        failure ||= error;
      }
    }
    serviceProcesses.clear();
    if (failure) throw failure;
  });
  return shutdownPromise;
}

function forceStopServices() {
  for (const child of serviceProcesses.values()) signalServiceTree(child, 'SIGKILL');
}

function requestShutdown(exitCode = 0) {
  requestedExitCode = Math.max(requestedExitCode, exitCode);
  quitRequested = true;
  stopBrowserEndpointsPublisher();
  app.quit();
}

function resolveLogoSvg() {
  const genesisPngCandidates = [
    path.join(__dirname, 'dist', 'genesis', 'logo@128x128.png'),
    path.join(__dirname, '..', '..', 'web', 'frontend', 'public', 'genesis', 'logo@128x128.png'),
    path.join(__dirname, '..', '..', 'web', 'frontend', 'dist', 'genesis', 'logo@128x128.png'),
  ];
  for (const candidate of genesisPngCandidates) {
    try {
      if (fsSync.existsSync(candidate)) {
        const b64 = fsSync.readFileSync(candidate).toString('base64');
        return `<img class="genesis-logo" src="data:image/png;base64,${b64}" alt="启元AI Logo" />`;
      }
    } catch { /* try next */ }
  }
  const logoCandidates = [
    path.join(__dirname, '..', '..', 'web', 'frontend', 'dist', 'genesis', 'favicon.svg'),
    path.join(__dirname, '..', '..', 'web', 'frontend', 'public', 'genesis', 'favicon.svg'),
    path.join(__dirname, 'logo.svg'),
    path.join(__dirname, 'dist', 'logo.svg'),
    path.join(__dirname, '..', '..', 'web', 'frontend', 'public', 'logo.svg'),
    path.join(__dirname, '..', '..', 'web', 'frontend', 'dist', 'logo.svg'),
  ];
  for (const candidate of logoCandidates) {
    try {
      if (fsSync.existsSync(candidate)) {
        const b64 = fsSync.readFileSync(candidate).toString('base64');
        return `<img class="genesis-logo" src="data:image/svg+xml;base64,${b64}" alt="启元AI Logo" />`;
      }
    } catch { /* try next */ }
  }
  return '';
}

function resolveIconPath() {
  const iconFiles = process.platform === 'win32'
    ? ['logo.ico']
    : (process.platform === 'darwin' ? ['logo.icns'] : ['logo.png', 'logo@128x128.png']);
  for (const iconFile of iconFiles) {
    const bundledIcon = path.join(__dirname, iconFile);
    if (fsSync.existsSync(bundledIcon)) return bundledIcon;
    const genesisIcon = path.join(__dirname, '..', '..', 'web', 'frontend', 'public', 'genesis', iconFile);
    if (fsSync.existsSync(genesisIcon)) return genesisIcon;
    const publicIcon = path.join(__dirname, '..', '..', 'web', 'frontend', 'public', iconFile);
    if (fsSync.existsSync(publicIcon)) return publicIcon;
  }
  const fallback = path.join(__dirname, '..', '..', 'web', 'frontend', 'public', 'genesis', 'logo.ico');
  return fsSync.existsSync(fallback) ? fallback : undefined;
}

function showAndMaximizeMainWindow() {
  if (quitRequested) return false;
  if (!mainWindow || mainWindow.isDestroyed()) return false;
  mainWindow.show();
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.maximize();
  mainWindow.focus();
  return true;
}

function ensureTray() {
  if (tray && !tray.isDestroyed()) return true;
  const iconPath = resolveIconPath();
  if (!iconPath) return false;
  try {
    tray = new Tray(iconPath);
    tray.setToolTip('启元AI WorkPal');
    tray.setContextMenu(Menu.buildFromTemplate([
      { label: '显示并最大化', click: showAndMaximizeMainWindow },
      { type: 'separator' },
      { label: '退出', click: () => requestShutdown(0) },
    ]));
    tray.on('double-click', showAndMaximizeMainWindow);
    return true;
  } catch (error) {
    console.error('[electron] failed to create tray icon', error);
    tray = null;
    return false;
  }
}

function destroyTray() {
  try {
    if (tray && !tray.isDestroyed()) tray.destroy();
  } catch (error) {
    console.error('[electron] failed to destroy tray', error);
  } finally {
    tray = null;
  }
}

async function promptCloseAction() {
  if (!mainWindow || mainWindow.isDestroyed()) return { action: null, remember: false };
  const promptWindow = new BrowserWindow({
    parent: mainWindow,
    modal: true,
    show: false,
    width: 430,
    height: 310,
    resizable: false,
    minimizable: false,
    maximizable: false,
    autoHideMenuBar: true,
    title: '关闭 启元AI WorkPal',
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
  });
  const html = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="color-scheme" content="light dark"><style>
    *{box-sizing:border-box}body{margin:0;padding:24px;font:14px/1.5 system-ui,sans-serif;color:CanvasText;background:Canvas}
    h1{margin:0 0 16px;font-size:16px}fieldset{margin:0;padding:0;border:0}label{display:block;margin:12px 0}
    .remember{margin-top:20px}.actions{display:flex;justify-content:flex-end;gap:8px;margin-top:24px}
    button{min-width:80px;padding:6px 16px;color:ButtonText;background:ButtonFace;border:1px solid ButtonBorder;border-radius:4px}
  </style></head><body><h1>关闭窗口后，您希望执行什么操作？</h1>
  <form action="jiuwenswarm-close-choice://submit" method="get"><fieldset>
    <label><input type="radio" name="action" value="hide" checked> 最小化到托盘</label>
    <label><input type="radio" name="action" value="quit"> 退出应用</label>
    <label class="remember"><input type="checkbox" name="remember" value="1"> 记住我的选择</label>
  </fieldset><div class="actions"><button type="button" onclick="location.href='jiuwenswarm-close-choice://cancel'">取消</button><button type="submit">确认</button></div></form>
  </body></html>`;
  return new Promise(resolve => {
    let settled = false;
    const finish = result => {
      if (settled) return;
      settled = true;
      resolve(result);
      if (!promptWindow.isDestroyed()) promptWindow.destroy();
    };
    promptWindow.webContents.on('will-navigate', (event, targetUrl) => {
      const target = new URL(targetUrl);
      if (target.protocol !== 'jiuwenswarm-close-choice:') return;
      event.preventDefault();
      if (target.hostname !== 'submit') {
        finish({ action: null, remember: false });
        return;
      }
      const action = target.searchParams.get('action') === CLOSE_ACTION_QUIT
        ? CLOSE_ACTION_QUIT
        : CLOSE_ACTION_HIDE;
      finish({ action, remember: target.searchParams.get('remember') === '1' });
    });
    promptWindow.on('closed', () => finish({ action: null, remember: false }));
    promptWindow.once('ready-to-show', () => promptWindow.show());
    void promptWindow.loadURL(`data:text/html;charset=UTF-8,${encodeURIComponent(html)}`);
  });
}

async function handleMainWindowCloseRequest() {
  let action = loadCloseAction();
  if (action === null || action === CLOSE_ACTION_ASK) {
    const choice = await promptCloseAction();
    action = choice.action;
    if (choice.remember) saveCloseAction(action);
  }
  if (quitRequested || action === null) return;
  if (action === CLOSE_ACTION_QUIT) {
    requestShutdown(0);
    return;
  }
  if (!mainWindow || mainWindow.isDestroyed()) return;
  if (ensureTray()) mainWindow.hide();
  else mainWindow.minimize();
}

function loadingHtml() {
  const html = `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{
  --bg-canvas:#f7fafe;--bg-radial-center:#ffffff;--bg-radial-edge:#eef4fc;
  --ink-strong:#0f172a;--ink-primary:#1e293b;--ink-secondary:#475569;--ink-muted:#64748b;
  --brand-primary:#2563eb;--brand-soft:#eaf2ff;--brand-border:rgba(37,99,235,.16);
  --aura-1:rgba(96,165,250,.17);--aura-2:rgba(56,189,248,.12);--aura-3:rgba(99,102,241,.08);
  --dot-grid:rgba(37,99,235,.085);
  --font-sans:'PingFang SC','HarmonyOS Sans SC','Microsoft YaHei UI',-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
}
*{margin:0;padding:0;box-sizing:border-box}
html,body{width:100%;height:100%;overflow:hidden;background:var(--bg-canvas);
  font-family:var(--font-sans);color:var(--ink-primary);-webkit-font-smoothing:antialiased;user-select:none}
.stage{position:relative;width:100%;height:100%;display:flex;align-items:center;justify-content:center;
  background:radial-gradient(ellipse 74% 68% at 50% 42%,var(--bg-radial-center) 0%,var(--bg-canvas) 58%,var(--bg-radial-edge) 100%)}
.dot-field{position:absolute;inset:0;background-image:radial-gradient(circle,var(--dot-grid) 1.15px,transparent 1.15px);
  background-size:26px 26px;pointer-events:none;
  -webkit-mask-image:radial-gradient(ellipse 56% 52% at 50% 44%,rgba(0,0,0,.9) 0%,rgba(0,0,0,.25) 55%,transparent 86%);
  mask-image:radial-gradient(ellipse 56% 52% at 50% 44%,rgba(0,0,0,.9) 0%,rgba(0,0,0,.25) 55%,transparent 86%)}
.ambient-layer{position:absolute;inset:-12%;pointer-events:none;overflow:hidden;will-change:transform;
  transition:transform .65s cubic-bezier(.22,1,.36,1)}
.aura{position:absolute;border-radius:50%;filter:blur(78px);will-change:transform,opacity}
.aura--one{width:560px;height:560px;top:12%;left:24%;background:radial-gradient(circle,var(--aura-1) 0%,transparent 70%);
  animation:driftA 16s ease-in-out infinite alternate}
.aura--two{width:500px;height:500px;bottom:8%;right:20%;background:radial-gradient(circle,var(--aura-2) 0%,transparent 70%);
  animation:driftB 19s ease-in-out infinite alternate}
.aura--three{width:420px;height:420px;top:26%;right:28%;background:radial-gradient(circle,var(--aura-3) 0%,transparent 72%);
  animation:driftC 14s ease-in-out infinite alternate}
@keyframes driftA{0%{transform:translate3d(0,0,0) scale(1);opacity:.85}100%{transform:translate3d(54px,32px,0) scale(1.14);opacity:1}}
@keyframes driftB{0%{transform:translate3d(0,0,0) scale(1.06);opacity:.78}100%{transform:translate3d(-48px,-36px,0) scale(.94);opacity:1}}
@keyframes driftC{0%{transform:translate3d(0,0,0) scale(.92);opacity:.65}100%{transform:translate3d(-32px,44px,0) scale(1.12);opacity:.95}}
#swarm-canvas{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}
.root{position:relative;z-index:2;width:min(680px,calc(100% - 48px));display:flex;flex-direction:column;align-items:center;text-align:center}
.reveal-seq>*{opacity:0;transform:translateY(12px);animation:riseIn .7s cubic-bezier(.16,1,.3,1) forwards}
.reveal-seq>*:nth-child(1){animation-delay:.04s}
.reveal-seq>*:nth-child(2){animation-delay:.14s}
.reveal-seq>*:nth-child(3){animation-delay:.24s}
.reveal-seq>*:nth-child(4){animation-delay:.34s}
@keyframes riseIn{to{opacity:1;transform:translateY(0)}}
.emblem-stage{position:relative;width:220px;height:220px;display:flex;align-items:center;justify-content:center;margin-bottom:14px}
.ripple-ring{position:absolute;width:106px;height:106px;border-radius:50%;border:1px solid rgba(59,130,246,.28);
  background:radial-gradient(circle,rgba(147,197,253,.07) 0%,transparent 68%);opacity:0;
  animation:genesisRipple 3.6s cubic-bezier(.22,.61,.36,1) infinite;pointer-events:none}
.ripple-ring:nth-child(2){animation-delay:1.8s}
@keyframes genesisRipple{0%{transform:scale(.86);opacity:0}18%{opacity:.62}100%{transform:scale(2.04);opacity:0}}
.orbit-svg{position:absolute;inset:0;width:220px;height:220px;overflow:visible;pointer-events:none}
.medallion{position:relative;width:96px;height:96px;border-radius:50%;padding:6px;
  background:linear-gradient(155deg,rgba(255,255,255,.98) 0%,rgba(238,246,255,.92) 100%);
  border:1px solid rgba(255,255,255,.95);
  box-shadow:0 18px 40px -6px rgba(37,99,235,.16),0 6px 16px -4px rgba(15,23,42,.07),inset 0 1px 1px #fff;
  display:flex;align-items:center;justify-content:center;overflow:hidden;
  animation:emblemFloat 5.2s ease-in-out infinite}
@keyframes emblemFloat{0%,100%{transform:translateY(0) scale(1)}50%{transform:translateY(-3px) scale(1.016)}}
.medallion::after{content:'';position:absolute;inset:-25%;
  background:linear-gradient(115deg,transparent 34%,rgba(255,255,255,.64) 48%,rgba(255,255,255,.08) 56%,transparent 66%);
  transform:translateX(-115%) rotate(8deg);animation:glassSheen 4.4s cubic-bezier(.4,0,.2,1) infinite;pointer-events:none}
@keyframes glassSheen{0%,58%{transform:translateX(-120%) rotate(8deg)}100%{transform:translateX(130%) rotate(8deg)}}
.genesis-logo{width:82px;height:82px;display:block;object-fit:contain}
.brand-block{display:flex;flex-direction:column;align-items:center;gap:8px;margin-bottom:28px}
.brand-row{display:flex;align-items:center;gap:10px}
.app-name{font-size:28px;font-weight:700;letter-spacing:-.02em;color:var(--ink-strong);line-height:1.2}
.brand-badge{font-size:12px;font-weight:600;letter-spacing:.02em;padding:3.5px 10px;border-radius:9999px;
  background:var(--brand-soft);color:var(--brand-primary);border:1px solid var(--brand-border);
  box-shadow:0 1px 2px rgba(37,99,235,.06)}
.brand-subtitle{font-size:13.5px;font-weight:450;letter-spacing:.04em;color:var(--ink-muted)}
.progress-group{display:flex;flex-direction:column;align-items:center;gap:12px;margin-bottom:30px}
.progress-rail{position:relative;width:224px;height:4px;border-radius:9999px;background:#e4edf9;overflow:hidden;
  box-shadow:inset 0 1px 1px rgba(15,23,42,.04)}
.progress-beam{position:absolute;top:0;left:0;width:44%;height:100%;border-radius:9999px;
  background:linear-gradient(90deg,rgba(37,99,235,.15) 0%,#2563eb 48%,#38bdf8 86%,rgba(56,189,248,.2) 100%);
  animation:beamSlide 1.85s cubic-bezier(.45,.05,.55,.95) infinite}
@keyframes beamSlide{0%{transform:translateX(-115%)}100%{transform:translateX(255%)}}
.status-pill{display:inline-flex;align-items:center;gap:8px;font-size:12.5px;color:var(--ink-muted);letter-spacing:.02em}
.status-dot{position:relative;width:7px;height:7px;border-radius:50%;background:var(--brand-primary)}
.status-dot::after{content:'';position:absolute;inset:-4px;border-radius:50%;background:rgba(37,99,235,.26);
  animation:dotPing 1.8s cubic-bezier(0,0,.2,1) infinite}
@keyframes dotPing{0%{transform:scale(.65);opacity:.9}80%,100%{transform:scale(2);opacity:0}}
.insight-zone{width:min(460px,100%);display:flex;flex-direction:column;align-items:center;gap:14px}
.insight-viewport{width:100%;min-height:54px;padding:12px 20px;border-radius:14px;
  background:rgba(255,255,255,.72);border:1px solid rgba(226,236,248,.95);
  box-shadow:0 4px 18px rgba(15,23,42,.035),inset 0 1px 0 rgba(255,255,255,.9);
  backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);
  display:flex;align-items:center;justify-content:center}
.tip-content{display:flex;flex-direction:column;align-items:center;gap:3px;
  transition:opacity .36s cubic-bezier(.22,1,.36,1),transform .36s cubic-bezier(.22,1,.36,1)}
.tip-content.fade-out{opacity:0;transform:translateY(-7px)}
.tip-content.fade-in{opacity:1;transform:translateY(0)}
.tip-heading{font-size:13.5px;font-weight:600;color:var(--ink-primary);line-height:1.4}
.tip-desc{font-size:13px;color:var(--ink-secondary);line-height:1.55}
.dots{display:flex;align-items:center;gap:6px}
.dot-btn{position:relative;height:5px;width:6px;border:0;padding:0;border-radius:9999px;background:#cbd5e1;
  cursor:pointer;overflow:hidden;transition:width .32s cubic-bezier(.22,1,.36,1),background-color .25s ease}
.dot-btn:hover{background:#94a3b8}
.dot-btn.active{width:26px;background:#dbeafe}
.dot-btn.active::after{content:'';position:absolute;inset:0;border-radius:9999px;background:var(--brand-primary);
  transform-origin:left center;animation:dotFill 3.8s linear forwards}
@keyframes dotFill{from{transform:scaleX(0)}to{transform:scaleX(1)}}
.dot-btn:focus-visible{outline:2px solid var(--brand-primary);outline-offset:2px}
@media (prefers-reduced-motion:reduce){
  .aura,.ripple-ring,.medallion,.medallion::after,
  .status-dot::after{animation:none!important}
  .reveal-seq>*{animation:none!important;opacity:1!important;transform:none!important}
  .progress-beam{animation-duration:3.6s}
}
</style>
</head>
<body>
<div class="stage">
  <div class="dot-field" aria-hidden="true"></div>
  <div class="ambient-layer" id="ambient-layer" aria-hidden="true">
    <div class="aura aura--one"></div>
    <div class="aura aura--two"></div>
    <div class="aura aura--three"></div>
  </div>
  <canvas id="swarm-canvas" aria-hidden="true"></canvas>
  <main class="root reveal-seq" aria-live="polite">
    <div class="emblem-stage" aria-hidden="true">
      <span class="ripple-ring"></span>
      <span class="ripple-ring"></span>
      <svg class="orbit-svg" viewBox="0 0 220 220" fill="none" xmlns="http://www.w3.org/2000/svg">
        <circle cx="110" cy="110" r="88" stroke="rgba(37,99,235,.11)" stroke-width="1"/>
        <circle cx="110" cy="110" r="68" stroke="rgba(14,165,233,.15)" stroke-width="1" stroke-dasharray="3 6"/>
      </svg>
      <div class="medallion">
        ${resolveLogoSvg()}
      </div>
    </div>
    <div class="brand-block">
      <div class="brand-row"><h1 class="app-name">启元AI</h1><span class="brand-badge">WorkPal</span></div>
      <p class="brand-subtitle">启元智能 AI Agent 协同工作台</p>
    </div>
    <div class="progress-group">
      <div class="progress-rail" role="progressbar" aria-label="正在启动服务"><div class="progress-beam"></div></div>
      <div class="status-pill"><span class="status-dot" aria-hidden="true"></span><span>服务启动加载中</span></div>
    </div>
    <div class="insight-zone">
      <div class="insight-viewport">
        <div class="tip-content fade-in" id="tip-content">
          <div class="tip-heading" id="tip-heading"></div>
          <div class="tip-desc" id="tip-desc"></div>
        </div>
      </div>
      <div class="dots" id="dots" role="tablist" aria-label="功能介绍"></div>
    </div>
  </main>
</div>
<script>
(()=>{
const tips=[
  {title:'多智能体协作',desc:'编排多个专业 Agent 协同工作，群体智能自然涌现'},
  {title:'多端无缝接入',desc:'支持 Web、飞书、钉钉、Telegram 等多种交互方式'},
  {title:'贴身任务管家',desc:'精准理解复杂指令，智能排期，有条不紊完成任务'},
  {title:'自主持续演进',desc:'根据你的反馈自动调整技能，持续进化，越用越懂你'}
];
const tipContent=document.getElementById('tip-content');
const tipHeading=document.getElementById('tip-heading');
const tipDesc=document.getElementById('tip-desc');
const dotsEl=document.getElementById('dots');
let idx=0,tipTimer=null;
function renderDots(){
  dotsEl.innerHTML='';
  tips.forEach((t,i)=>{
    const b=document.createElement('button');
    b.type='button';
    b.className='dot-btn'+(i===idx?' active':'');
    b.setAttribute('aria-label',t.title);
    b.addEventListener('click',()=>showTip(i,true));
    dotsEl.appendChild(b);
  });
}
function resetTipInterval(){
  if(tipTimer) clearInterval(tipTimer);
  tipTimer=setInterval(()=>showTip((idx+1)%tips.length,false),3800);
}
function showTip(next,immediate){
  idx=next%tips.length;
  const apply=()=>{
    tipHeading.textContent=tips[idx].title;
    tipDesc.textContent=tips[idx].desc;
    tipContent.className='tip-content fade-in';
    renderDots();
  };
  if(immediate){apply();resetTipInterval();return;}
  tipContent.className='tip-content fade-out';
  setTimeout(apply,240);
}
showTip(0,true);

const canvas=document.getElementById('swarm-canvas');
const ctx=canvas.getContext('2d');
const reduceMotion=window.matchMedia('(prefers-reduced-motion: reduce)').matches;
let width=0,height=0,particles=[],pointer={x:-9999,y:-9999};
function resizeCanvas(){
  width=window.innerWidth;height=window.innerHeight;
  const dpr=Math.min(window.devicePixelRatio||1,2);
  canvas.width=Math.floor(width*dpr);canvas.height=Math.floor(height*dpr);
  ctx.setTransform(dpr,0,0,dpr,0,0);
}
function initParticles(){
  const count=Math.max(18,Math.min(30,Math.floor((width*height)/48000)));
  const palette=['rgba(37,99,235,.24)','rgba(14,165,233,.22)','rgba(96,165,250,.26)','rgba(99,102,241,.18)'];
  particles=Array.from({length:count},(_,i)=>({
    x:Math.random()*width,y:Math.random()*height,
    vx:(Math.random()-.5)*.28,vy:(Math.random()-.5)*.24-.06,
    r:1.4+Math.random()*1.9,color:palette[i%palette.length],phase:Math.random()*Math.PI*2
  }));
}
function drawSwarm(now){
  ctx.clearRect(0,0,width,height);
  for(let i=0;i<particles.length;i++){
    const p=particles[i];
    if(!reduceMotion){
      p.x+=p.vx;p.y+=p.vy;
      if(p.x<-20)p.x=width+20;else if(p.x>width+20)p.x=-20;
      if(p.y<-20)p.y=height+20;else if(p.y>height+20)p.y=-20;
    }
    const pulse=.65+.35*Math.sin(now*.0014+p.phase);
    ctx.beginPath();ctx.arc(p.x,p.y,p.r,0,Math.PI*2);
    ctx.fillStyle=p.color;ctx.globalAlpha=pulse*.78;ctx.fill();
    for(let j=i+1;j<particles.length;j++){
      const q=particles[j],dist=Math.hypot(p.x-q.x,p.y-q.y);
      if(dist<132){
        ctx.beginPath();ctx.moveTo(p.x,p.y);ctx.lineTo(q.x,q.y);
        ctx.strokeStyle='rgba(59,130,246,'+((1-dist/132)*.085).toFixed(3)+')';
        ctx.lineWidth=.85;ctx.globalAlpha=1;ctx.stroke();
      }
    }
    const mdist=Math.hypot(p.x-pointer.x,p.y-pointer.y);
    if(mdist<145){
      ctx.beginPath();ctx.moveTo(p.x,p.y);ctx.lineTo(pointer.x,pointer.y);
      ctx.strokeStyle='rgba(37,99,235,'+((1-mdist/145)*.15).toFixed(3)+')';
      ctx.lineWidth=.9;ctx.globalAlpha=1;ctx.stroke();
    }
  }
  ctx.globalAlpha=1;
  if(!reduceMotion) requestAnimationFrame(drawSwarm);
}
resizeCanvas();initParticles();
window.addEventListener('resize',()=>{resizeCanvas();initParticles();});
requestAnimationFrame(drawSwarm);
const ambient=document.getElementById('ambient-layer');
if(!reduceMotion){
  window.addEventListener('pointermove',e=>{
    pointer.x=e.clientX;pointer.y=e.clientY;
    ambient.style.transform='translate3d('+((e.clientX/window.innerWidth-.5)*-18).toFixed(1)+'px,'+((e.clientY/window.innerHeight-.5)*-14).toFixed(1)+'px,0)';
  },{passive:true});
  window.addEventListener('pointerleave',()=>{pointer.x=-9999;pointer.y=-9999;ambient.style.transform='translate3d(0,0,0)';});
}
})();
</script>
</body>
</html>`;
  return 'data:text/html;charset=utf-8;base64,' + Buffer.from(html, 'utf-8').toString('base64');
}

function currentBrowserState(entry) {
  const identity = {
    panelId: entry?.panelId ?? '',
    sessionId: entry?.sessionId ?? '',
    memberId: entry?.memberId ?? '',
    label: entry?.label ?? '',
    busy: entry?.leases ? hasLiveLease(entry) : false,
  };
  const view = entry?.view;
  if (!view || view.webContents.isDestroyed()) {
    return {
      ...identity,
      url: sessionLastUrls.get(entry?.panelId) || '',
      title: '',
      loading: false,
      canGoBack: false,
      canGoForward: false,
    };
  }
  return {
    ...identity,
    url: view.webContents.getURL(),
    title: view.webContents.getTitle(),
    loading: view.webContents.isLoading(),
    canGoBack: webContentsCanGoBack(view.webContents),
    canGoForward: webContentsCanGoForward(view.webContents),
  };
}

function emitBrowserState(entry) {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send('browser:state-changed', currentBrowserState(entry));
  }
}

function emitBrowserPanels() {
  if (mainWindow && !mainWindow.isDestroyed()) {
    const panels = allBrowserPanels();
    for (const panel of panels) {
      const entry = browserViews.get(panel.panelId);
      if (entry) entry.publishedBusy = panel.busy;
    }
    mainWindow.webContents.send('browser:panels-changed', panels);
  }
}

function allBrowserPanels() {
  return [...browserPanelIdentities.values()].map(identity =>
    currentBrowserState(browserViews.get(identity.panelId) || identity));
}

function emitLayoutInvalidated() {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send('desktop:layout-invalidated');
  }
}

// 地址栏输入分流：看起来像主机名才导航，否则交给必应搜索。
// 只看有没有空格不够：纯中文裸词（如"清华大学"）会被 WHATWG URL 解析成
// xn-- punycode 假域名（https://xn--xkry9kk1bz66a/），DNS 必然失败。
function looksLikeBrowserHost(raw) {
  // 显式 http(s) 优先于空白判定：含字面空格的 URL（如复制自邮件正文的
  // https://example.com/foo bar）应交给 URL 解析器编码成 %20 正常导航，
  // 而不是拿去检索——旧实现的豁免语义（/\s/ && !/^https?:\/\//）必须保留。
  if (/^https?:\/\//i.test(raw)) return true;
  if (/\s/.test(raw)) return false;
  if (/^about:/i.test(raw)) return true;
  // IPv4：每段需 ≤255（WHATWG 会拒绝 999.1.1.1 这类地址，Chrome 对其走搜索）。
  if (/^\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?(?:[/?#].*)?$/.test(raw)) {
    return raw.split(/[/:?#]/)[0].split('.').every(octet => Number(octet) <= 255);
  }
  if (/^localhost(?::\d+)?(?:[/?#].*)?$/i.test(raw)) return true;
  // 主机名需含点号 + TLD（标签允许中文域名字符，允许末尾 FQDN 点）；
  // "清华大学"这类裸词走搜索。
  return /^(?:[a-z\d\u00a1-\uffff](?:[a-z\d\u00a1-\uffff-]*[a-z\d\u00a1-\uffff])?\.)+[a-z\u00a1-\uffff]{2,}\.?(?::\d+)?(?:[/?#].*)?$/i.test(raw);
}

function normalizeBrowserTarget(rawValue) {
  const raw = String(rawValue || '').trim();
  if (!raw) return 'about:blank';
  if (!looksLikeBrowserHost(raw)) {
    return `https://cn.bing.com/search?q=${encodeURIComponent(raw)}`;
  }
  // 仅认 http(s)/about 为显式协议；example.com:8080、localhost:3000 里的冒号
  // 是端口分隔符，之前会被误判成协议导致解析抛错。
  const candidate = /^(?:https?|about):/i.test(raw) ? raw : `https://${raw}`;
  const parsed = new URL(candidate);
  if (!['https:', 'http:', 'about:'].includes(parsed.protocol)) {
    throw new Error(`Unsupported browser URL protocol: ${parsed.protocol}`);
  }
  if (parsed.protocol === 'about:' && parsed.href !== 'about:blank') {
    throw new Error('Only about:blank is allowed');
  }
  return parsed.href;
}

async function waitForCdpTarget(targetId, timeoutMs = CDP_TARGET_TIMEOUT_MS) {
  const endpoint = `http://${BACKEND_HOST}:${cdpPort}/json/list`;
  const deadline = Date.now() + timeoutMs;
  let lastError = null;
  do {
    try {
      const response = await net.fetch(endpoint);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const targets = await response.json();
      if (Array.isArray(targets) && targets.some(target => target?.id === targetId)) return;
      lastError = new Error(`target ${targetId} is not present`);
    } catch (error) {
      lastError = error;
    }
    await new Promise(resolve => setTimeout(resolve, 100));
  } while (Date.now() < deadline);
  throw new Error(
    `Electron CDP target did not become ready at ${endpoint}: ${lastError?.message || 'unknown error'}`,
  );
}

async function initializeBrowserCdp() {
  hasCdp = false;
  const window = mainWindow;
  if (!(cdpPort > 0) || !window || window.isDestroyed()) return false;
  try {
    // A free port is only a candidate: Chromium may lose the bind race. Match
    // an ID obtained directly from our window, rather than any CDP listener.
    const targetId = await resolveDevToolsTargetId(window.webContents);
    if (!targetId) throw new Error('Unable to resolve Electron CDP targetId');
    await waitForOwnedCdpTarget({
      port: cdpPort,
      targetId,
    });
    if (shuttingDown || mainWindow !== window || window.isDestroyed()) return false;
    hasCdp = true;
  } catch (error) {
    console.error('[electron] CDP verification failed; browser sideview disabled', error);
  }
  return hasCdp;
}

function normalizeBrowserSessionId(rawValue) {
  const normalized = String(rawValue || '').trim();
  return normalized || 'default';
}

function browserSessionUrlsPath() {
  return path.join(app.getPath('userData'), BROWSER_SESSION_URLS_FILENAME);
}

function loadSessionLastUrls() {
  try {
    const parsed = JSON.parse(fsSync.readFileSync(browserSessionUrlsPath(), 'utf8'));
    if (parsed && typeof parsed === 'object') {
      for (const [sessionId, url] of Object.entries(parsed)) {
        if (typeof url === 'string' && /^https?:/i.test(url)) {
          sessionLastUrls.set(String(sessionId), url);
        }
      }
    }
  } catch {
    // 首次启动或文件损坏：从空开始，不影响任何启动路径。
  }
}

function saveSessionLastUrls() {
  if (sessionUrlsSaveTimer) {
    clearTimeout(sessionUrlsSaveTimer);
    sessionUrlsSaveTimer = null;
  }
  try {
    fsSync.mkdirSync(app.getPath('userData'), { recursive: true });
    fsSync.writeFileSync(
      browserSessionUrlsPath(),
      JSON.stringify(Object.fromEntries(sessionLastUrls), null, 2),
      'utf8',
    );
  } catch (error) {
    console.warn('[electron] failed to persist browser session urls', error);
  }
}

function scheduleSessionUrlsSave() {
  if (sessionUrlsSaveTimer) return;
  sessionUrlsSaveTimer = setTimeout(() => {
    sessionUrlsSaveTimer = null;
    saveSessionLastUrls();
  }, SESSION_URLS_SAVE_DEBOUNCE_MS);
}

// 下载历史：读写 userData/browser-downloads.json。服务每次变更传入最新快照，
// 这里只负责防抖落盘与退出冲刷；记录的校验与状态迁移在 browser_downloads.cjs。
function browserDownloadsStorePath() {
  return path.join(app.getPath('userData'), BROWSER_DOWNLOADS_FILENAME);
}

function loadStoredDownloads() {
  try {
    const parsed = JSON.parse(fsSync.readFileSync(browserDownloadsStorePath(), 'utf8'));
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    // 首次启动或文件损坏：从空历史开始，不影响任何启动路径。
    return [];
  }
}

function persistDownloadsRecords(records) {
  pendingDownloadsPayload = records;
  scheduleDownloadsSave();
}

function saveStoredDownloads() {
  if (downloadsSaveTimer) {
    clearTimeout(downloadsSaveTimer);
    downloadsSaveTimer = null;
  }
  if (!pendingDownloadsPayload) return;
  const payload = pendingDownloadsPayload;
  pendingDownloadsPayload = null;
  try {
    fsSync.mkdirSync(app.getPath('userData'), { recursive: true });
    fsSync.writeFileSync(browserDownloadsStorePath(), JSON.stringify(payload, null, 2), 'utf8');
  } catch (error) {
    console.warn('[electron] failed to persist browser download records', error);
  }
}

function scheduleDownloadsSave() {
  if (downloadsSaveTimer) return;
  downloadsSaveTimer = setTimeout(() => {
    downloadsSaveTimer = null;
    saveStoredDownloads();
  }, DOWNLOADS_SAVE_DEBOUNCE_MS);
}

function evictIdleBrowserViews(preserveSessionId) {
  // 上限保护：桌面长会话里视图不能无限累积；优先回收最久未用且未显示的。
  // 被回收视图的最后页面 URL 已由 recordLastUrl 记入 sessionLastUrls，
  // 该会话再次打开时 ensureBrowserView 会还原页面（cookie/登录态随 partition 保留）。
  while (browserViews.size >= MAX_BROWSER_SESSION_VIEWS) {
    const candidates = evictionCandidates(browserViews, preserveSessionId, activePaneSessionId);
    // The limit is soft: live MCP owners are never evicted, even while hidden.
    if (candidates.length === 0) return;
    const [victimId, victim] = candidates[0];
    browserViews.delete(victimId);
    emitBrowserPanels();
    try {
      mainWindow?.contentView?.removeChildView(victim.view);
      victim.view.webContents.close();
    } catch (error) {
      console.warn('[electron] failed to close evicted sideview', victimId, error);
    }
  }
}

async function ensureBrowserView(sessionId, lease = null) {
  if (!hasCdp || !mainWindow || mainWindow.isDestroyed()) return null;
  const identity = typeof sessionId === 'object' ? sessionId
    : browserPanelIdentities.get(normalizeBrowserSessionId(sessionId)) || panelIdentity(sessionId);
  const key = identity.panelId;
  browserPanelIdentities.set(key, identity);
  const existing = browserViews.get(key);
  if (existing && !existing.view.webContents.isDestroyed()) {
    existing.lastActive = Date.now();
    if (lease) existing.leases.set(lease.leaseId, lease.ownerPid);
    return existing.ready;
  }
  if (existing) browserViews.delete(key);
  evictIdleBrowserViews(key);

  const partition = SHARED_BROWSER_PARTITION;
  const partitionSession = session.fromPartition(partition);
  partitionSession.setPermissionRequestHandler((_webContents, _permission, callback) => callback(false));
  const view = new WebContentsView({
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
      backgroundThrottling: false,
      partition,
    },
  });
  mainWindow.contentView.addChildView(view);
  // 浏览器视图追加在 contentView 顶层，若下载气泡正显示会被盖住，重新置顶。
  downloadBubble?.raise();
  const entry = {
    ...identity, view, targetId: '', crashCount: 0, lastActive: Date.now(), visible: false,
    creating: true, leases: new Map(), ready: null,
  };
  // Initialize before clipping to the window: a minimized window or stale pane
  // rectangle may be empty, but a newly created background page must not be.
  const contentBounds = mainWindow.getContentBounds();
  const zoomFactor = mainWindow.webContents.getZoomFactor();
  const initialWidth = Math.round((Number(lastBrowserBounds?.width) || 0) * zoomFactor);
  const initialHeight = Math.round((Number(lastBrowserBounds?.height) || 0) * zoomFactor);
  entry.viewportSize = {
    width: initialWidth > 0 ? initialWidth : Math.max(contentBounds.width, 1024),
    height: initialHeight > 0 ? initialHeight : Math.max(contentBounds.height, 768),
  };
  view.setBounds({ x: 0, y: 0, ...entry.viewportSize });
  view.setVisible(false);
  applyBrowserBounds(entry, lastBrowserBounds?.width > 0 && lastBrowserBounds?.height > 0
    ? lastBrowserBounds : { x: 0, y: 0, width: contentBounds.width, height: contentBounds.height }, 'create-init');
  if (lease) entry.leases.set(lease.leaseId, lease.ownerPid);
  browserViews.set(key, entry);
  entry.ready = initializeBrowserView(entry).catch(error => {
    if (browserViews.get(key) === entry) browserViews.delete(key);
    mainWindow?.contentView?.removeChildView(view);
    if (!view.webContents.isDestroyed()) view.webContents.close();
    emitBrowserPanels();
    throw error;
  }).finally(() => { entry.creating = false; });
  emitBrowserPanels();
  return entry.ready;
}

async function initializeBrowserView(entry) {
  const { view, panelId: key } = entry;
  view.webContents.on('did-finish-load', () => {
    entry.loaded = true;
    syncBrowserViewport(entry);
  });

  for (const eventName of ['did-start-loading', 'did-stop-loading', 'did-navigate', 'did-navigate-in-page', 'page-title-updated']) {
    view.webContents.on(eventName, () => emitBrowserState(entry));
  }
  // 点击浏览器页面（气泡外区域）时收起下载气泡，对齐 Chrome 气泡的外点关闭。
  view.webContents.on('input-event', (_event, input) => {
    if (input.type === 'mouseDown' && downloadBubble?.isVisible()) downloadBubble.hide();
  });
  // 记录最后浏览的页面：视图被 LRU 回收后重建时据此还原，而不是回到默认页。
  // 仅记录 http(s)；about:blank#jiuwen-session 标记页与空白态不入册。
  const recordLastUrl = () => {
    try {
      const url = view.webContents.getURL();
      if (/^https?:/i.test(url)) {
        sessionLastUrls.set(key, url);
        scheduleSessionUrlsSave();
      }
    } catch { /* webContents 可能正在销毁 */ }
  };
  view.webContents.on('did-navigate-in-page', recordLastUrl);
  view.webContents.setWindowOpenHandler(details => {
    try {
      void view.webContents.loadURL(normalizeBrowserTarget(details.url));
    } catch (error) {
      console.warn('[electron] blocked popup URL', details.url, error);
    }
    return { action: 'deny' };
  });
  view.webContents.on('render-process-gone', (_event, details) => {
    entry.loaded = false;
    if (shuttingDown) return;
    // 连续崩溃（如显卡/站点问题）时放弃无限 reload，避免 crash loop。
    entry.crashCount += 1;
    if (entry.crashCount > BROWSER_VIEW_MAX_CRASHES) {
      console.error('[electron] sideview renderer keeps crashing; leaving it down', { sessionId: key, details });
      return;
    }
    console.warn('[electron] sideview renderer exited; reloading the owned WebContents', { sessionId: key, details });
    view.webContents.reload();
  });
  view.webContents.on('did-navigate', () => {
    entry.crashCount = 0;
    recordLastUrl();
  });
  // 首屏提交本地空白页：CDP target 立即注册。此前的 `loadURL(DEFAULT_BROWSER_URL)`
  // 会阻塞创建流程——外网不可达时 Chromium 连接超时曾把加载卡住数十秒。
  // 会话 id 藏在 fragment 里，只出现在首次导航，供 resolver 侧诊断定位。
  try {
    await view.webContents.loadURL(`about:blank#jiuwen-session=${encodeURIComponent(key)}`);
  } catch (error) {
    console.warn('[electron] sideview about:blank load failed', { sessionId: key, error });
  }
  entry.targetId = await resolveDevToolsTargetId(view.webContents);
  if (!entry.targetId) throw new Error('Unable to resolve sideview CDP targetId');
  await waitForCdpTarget(entry.targetId);
  // 后台加载最后浏览的页面（视图被回收过则还原，否则默认页）：失败（如离线/
  // 代理受限）不影响启动，也不影响浏览器 Agent 的 target 绑定——TargetID 随
  // WebContents 不随导航变化。
  const restoreUrl = sessionLastUrls.get(key) || getDefaultBrowserHomeUrl();
  void view.webContents.loadURL(restoreUrl).catch(error => {
    console.warn('[electron] initial sideview navigation failed', { sessionId: key, error });
  });
  console.log('[electron] sideview CDP target ready', {
    sessionId: key,
    endpoint: `http://${BACKEND_HOST}:${cdpPort}`,
    targetId: entry.targetId,
  });
  return entry;
}

function applyBrowserBounds(entry, bounds, source = 'unknown') {
  if (!entry?.view || !mainWindow || mainWindow.isDestroyed()) return { x: 0, y: 0, width: 0, height: 0 };
  if (!(Number(bounds?.width) > 0 && Number(bounds?.height) > 0)) {
    console.log('[browser-bounds]', 'skip-invalid', { panelId: entry.panelId, source, requested: bounds });
    return entry.view.getBounds();
  }
  const contentBounds = mainWindow.getContentBounds();
  // Renderer rectangles are expressed in CSS pixels. Electron View bounds
  // use device-independent pixels, which only match CSS pixels at 100% zoom.
  const zoomFactor = mainWindow.webContents.getZoomFactor();
  const scaledX = Math.round((Number(bounds?.x) || 0) * zoomFactor);
  const scaledY = Math.round((Number(bounds?.y) || 0) * zoomFactor);
  const x = Math.max(0, Math.min(scaledX, contentBounds.width));
  const y = Math.max(0, Math.min(scaledY, contentBounds.height));
  const width = Math.max(0, Math.min(Math.round((Number(bounds?.width) || 0) * zoomFactor), contentBounds.width - x));
  const height = Math.max(0, Math.min(Math.round((Number(bounds?.height) || 0) * zoomFactor), contentBounds.height - y));
  if (width === 0 || height === 0) {
    console.log('[browser-bounds]', 'skip-clamped-zero', { panelId: entry.panelId, source, requested: bounds, clamped: { x, y, width, height } });
    return entry.view.getBounds();
  }
  console.log('[browser-bounds]', 'apply', { panelId: entry.panelId, source, requested: bounds, applied: { x, y, width, height }, zoomFactor });
  entry.view.setBounds({ x, y, width, height });
  // Native hidden views can have a zero layout viewport on Windows. Keep the
  // renderer's desktop viewport in sync with the pane even when not displayed.
  entry.viewportSize = { width, height };
  syncBrowserViewport(entry);
  entry.view.setVisible(entry.visible);
  return { x, y, width, height };
}

function syncBrowserViewport(entry) {
  if (!entry.loaded || !entry.viewportSize || entry.view.webContents.isDestroyed()) return;
  entry.view.webContents.enableDeviceEmulation({
    screenPosition: 'desktop', viewSize: entry.viewportSize, deviceScaleFactor: 0, scale: 1,
  });
}

function hideBrowserView(entry) {
  entry.visible = false;
  entry.view.setVisible(false);
}

function setBrowserHeadless(headless) {
  if (typeof headless !== 'boolean') throw new TypeError('headless must be boolean');
  browserHeadless = headless;
  if (headless) {
    activePaneSessionId = '';
    for (const entry of browserViews.values()) hideBrowserView(entry);
  }
  return browserHeadless;
}

function setBrowserPaneVisible(sessionId, visible, focus = true) {
  const key = normalizeBrowserSessionId(sessionId);
  if (!visible || browserHeadless) {
    const entry = browserViews.get(key);
    if (entry) {
      hideBrowserView(entry);
    }
    if (activePaneSessionId === key) activePaneSessionId = '';
    return false;
  }
  activePaneSessionId = key;
  // 同屏只允许一个会话的视图：激活前先隐藏其它会话视图。
  for (const [sid, entry] of browserViews) {
    if (sid !== key) {
      hideBrowserView(entry);
    }
  }
  // 视图可能尚未创建（首次切到 browser 页签）：创建完成后兜底应用边界与可见性。
  void ensureBrowserView(key)
    .then(entry => {
      if (!entry || browserHeadless || activePaneSessionId !== key) return;
      entry.visible = true;
      entry.view.setVisible(true);
      if (lastBrowserBounds) applyBrowserBounds(entry, lastBrowserBounds, 'activate-cache');
      // focus=false 用于模态弹窗关闭后的恢复显示：不抢主窗口焦点。
      if (entry.visible && focus) entry.view.webContents.focus();
      emitBrowserState(entry);
    })
    .catch(error => console.warn('[electron] sideview activation failed', { sessionId: key, error }));
  return true;
}

// ─── 浏览器端点发现文件（跨进程交接）──────────────────────────────────────
// Electron 的 CDP 端口与 target resolver 端口每次启动随机分配，且只在
// spawnService 里注入给亲自拉起的后端。FrontendOnly 场景后端由外部启动，
// 因此把端点心跳写入用户数据目录的 runtime_state/ 下；外部后端必须设置
// JIUWENSWARM_ELECTRON_BROWSER=1 才能读取，不能覆盖已有 managed 配置。
const BROWSER_ENDPOINTS_FILE_NAME = 'electron-browser-endpoints.json';
const BROWSER_ENDPOINTS_HEARTBEAT_MS = 10_000;
let browserEndpointsTimer = null;

function browserEndpointsFilePath() {
  const dataDir = process.env.JIUWENSWARM_DATA_DIR || path.join(app.getPath('home'), '.jiuwenswarm');
  return path.join(dataDir, 'profile', 'runtime_state', BROWSER_ENDPOINTS_FILE_NAME);
}

function buildBrowserEndpointsPayload() {
  if (!hasCdp || !browserTargetResolver) throw new Error('Electron CDP has not been verified');
  const cdpEndpoint = `http://${BACKEND_HOST}:${cdpPort}`;
  const targetResolver = `http://${BACKEND_HOST}:${browserTargetResolver.port}`;
  const envJson = {
    PLAYWRIGHT_MCP_CDP_ENDPOINT: cdpEndpoint,
    PLAYWRIGHT_MCP_TARGET_RESOLVER: targetResolver,
    PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN: browserResolverToken,
    // 打包版 wrapper 以本应用 exe 的 Node 模式运行；该开关需经
    // PLAYWRIGHT_MCP_ENV_JSON 白名单转发进 MCP 子进程。
    ...(app.isPackaged ? { ELECTRON_RUN_AS_NODE: '1' } : {}),
  };
  return {
    pid: process.pid,
    app_type: isFrontendOnly ? 'frontend-only' : (app.isPackaged ? 'packaged' : 'dev'),
    cdp_endpoint: cdpEndpoint,
    target_resolver: targetResolver,
    // 与 spawnService 的 target wrapper 契约一致（main.cjs spawnService 分支）。
    mcp_command: app.isPackaged ? process.execPath : 'npx',
    mcp_args: app.isPackaged
      ? [TARGET_MCP_WRAPPER_PATH]
      : ['-y', '--package', PLAYWRIGHT_MCP_PACKAGE, 'node', TARGET_MCP_WRAPPER_PATH],
    env_json: envJson,
    written_at: Date.now(),
  };
}

function writeBrowserEndpointsFile() {
  if (!hasCdp || !browserTargetResolver) return;
  const target = browserEndpointsFilePath();
  const tmp = `${target}.tmp-${process.pid}`;
  try {
    fsSync.mkdirSync(path.dirname(target), { recursive: true });
    fsSync.writeFileSync(tmp, JSON.stringify(buildBrowserEndpointsPayload()));
    fsSync.renameSync(tmp, target);
  } catch (error) {
    try { fsSync.rmSync(tmp, { force: true }); } catch { /* best effort */ }
    console.warn('[electron] failed to publish browser endpoints file', error);
  }
}

function startBrowserEndpointsPublisher() {
  if (!hasCdp || !browserTargetResolver) return;
  writeBrowserEndpointsFile();
  if (browserEndpointsTimer) clearInterval(browserEndpointsTimer);
  browserEndpointsTimer = setInterval(() => {
    writeBrowserEndpointsFile();
    // Reconcile leases even when an MCP process exits without DELETE or a page event.
    // Only publish a busy transition, not every historical panel on every tick.
    for (const entry of browserViews.values()) {
      if (hasLiveLease(entry) !== entry.publishedBusy) {
        emitBrowserPanels();
        break;
      }
    }
  }, BROWSER_ENDPOINTS_HEARTBEAT_MS);
  browserEndpointsTimer.unref();
}

function stopBrowserEndpointsPublisher() {
  if (browserEndpointsTimer) {
    clearInterval(browserEndpointsTimer);
    browserEndpointsTimer = null;
  }
  // 仅删除自己写的文件；另一只 Electron（last-writer-wins）的文件保留。
  const target = browserEndpointsFilePath();
  try {
    const raw = fsSync.readFileSync(target, 'utf8');
    if (JSON.parse(raw).pid === process.pid) fsSync.rmSync(target, { force: true });
  } catch { /* missing or not ours: leave it */ }
}

function startBrowserTargetResolver() {
  if (!hasCdp) return Promise.reject(new Error('Electron CDP has not been verified'));
  const WORKBENCH_PREFIX = 'workbench:';
  return new Promise((resolve, reject) => {
    const server = nodeHttp.createServer(createTargetHandler({
      token: browserResolverToken,
      ensureView: (identity, lease) => {
        if (identity?.sessionId?.startsWith(WORKBENCH_PREFIX)) {
          return workbenchViews.acquireMcpTarget(identity.sessionId.slice(WORKBENCH_PREFIX.length), lease);
        }
        return ensureBrowserView(identity, lease);
      },
      getView: (id, leaseId) => {
        if (typeof id === 'string' && id.startsWith(WORKBENCH_PREFIX)) {
          return workbenchViews.getMcpTarget(id.slice(WORKBENCH_PREFIX.length), leaseId);
        }
        return browserViews.get(id);
      },
      changed: emitBrowserPanels,
      handleAutomation: async (pathname, body) => {
        const tabId = String(body?.tabId || '').trim();
        if (!tabId) return { statusCode: 400, body: { ok: false, status: 'tab_id_required' } };
        if (pathname === '/automation/handoff') {
          return { statusCode: 200, body: await workbenchViews.authenticationHandoff(body) };
        }
        if (pathname === '/automation/begin') {
          return { statusCode: 200, body: await workbenchViews.beginAutomation(tabId, body) };
        }
        if (pathname === '/automation/end') {
          return { statusCode: 200, body: await workbenchViews.endAutomation(tabId, body) };
        }
        if (pathname === '/automation/scan-table') {
          return { statusCode: 200, body: await workbenchViews.scanTablePage(tabId, body) };
        }
        if (pathname === '/automation/exec-step') {
          return { statusCode: 200, body: await workbenchViews.execAutomationStep(tabId, body) };
        }
        if (pathname === '/automation/mask') {
          return { statusCode: 200, body: await workbenchViews.setExecutionMask(tabId, body) };
        }
        if (pathname === '/automation/observe-candidates') {
          return { statusCode: 200, body: await workbenchViews.observeAutomationCandidates(tabId, body) };
        }
        if (pathname === '/automation/download-begin') {
          return { statusCode: 200, body: await workbenchViews.beginControlledDownload(tabId, body) };
        }
        if (pathname === '/automation/download-consume') {
          return { statusCode: 200, body: await workbenchViews.consumeControlledDownload(tabId, body) };
        }
        if (pathname === '/automation/download-close') {
          return { statusCode: 200, body: await workbenchViews.closeControlledDownload(tabId, body) };
        }
        return { statusCode: 404, body: { ok: false, status: 'unknown_automation_route' } };
      },
    }));
    server.once('error', reject);
    server.listen({ host: BACKEND_HOST, port: 0 }, () => {
      const address = server.address();
      resolve({ server, port: address.port });
    });
  });
}

function escapeHtml(value) {
  return String(value)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
}

function failureHtml(status) {
  // 对齐 Python 桌面失败页（desktop_app._build_loading_html 的 error-panel +
  // _build_failed_status 的标题/原因/诊断路径）：Genesis 亮色瓷白主题、错误原因可选中复制、
  // 日志与诊断文件路径、一键复制、退出按钮。窗口保留由用户退出，不做"弹原生框即退出"。
  const diagnosticMeta = status.diagnosticPath
    ? `\n诊断文件：${escapeHtml(status.diagnosticPath)}`
    : '';
  const html = `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
*{margin:0;padding:0;box-sizing:border-box}
html,body{width:100%;height:100%;overflow:hidden;
  background:radial-gradient(ellipse 74% 68% at 50% 42%,#ffffff 0%,#f7fafe 58%,#eef4fc 100%);
  font-family:'PingFang SC','HarmonyOS Sans SC','Microsoft YaHei UI',-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
  color:#1e293b;display:flex;align-items:center;justify-content:center;-webkit-font-smoothing:antialiased}
.dot-field{position:fixed;inset:0;background-image:radial-gradient(circle,rgba(37,99,235,.08) 1.15px,transparent 1.15px);
  background-size:26px 26px;pointer-events:none;
  -webkit-mask-image:radial-gradient(ellipse 56% 52% at 50% 44%,rgba(0,0,0,.85) 0%,rgba(0,0,0,.2) 55%,transparent 86%);
  mask-image:radial-gradient(ellipse 56% 52% at 50% 44%,rgba(0,0,0,.85) 0%,rgba(0,0,0,.2) 55%,transparent 86%)}
.root{position:relative;z-index:2;width:min(620px,calc(100% - 48px));padding:24px}
.error-card{width:100%;padding:32px 32px 28px;border-radius:20px;background:rgba(255,255,255,.94);
  border:1px solid #e2ecf8;box-shadow:0 22px 54px -12px rgba(15,23,42,.1),0 4px 14px -2px rgba(15,23,42,.04);
  backdrop-filter:blur(14px);display:flex;flex-direction:column;align-items:center;gap:16px;text-align:center}
.error-header{display:flex;align-items:center;gap:12px}
.error-icon{width:44px;height:44px;border-radius:14px;background:#fef2f2;border:1px solid #fecaca;
  color:#dc2626;display:flex;align-items:center;justify-content:center;flex-shrink:0}
.error-title{font-size:20px;font-weight:700;color:#0f172a;letter-spacing:-.015em}
.error-message{width:100%;padding:13px 16px;border-radius:12px;background:#fff8f8;border:1px solid #fee2e2;
  color:#991b1b;font-size:13px;line-height:1.65;text-align:left;white-space:pre-wrap;overflow-wrap:anywhere;user-select:text}
.error-meta-wrap{position:relative;width:100%}
.error-meta{width:100%;padding:13px 16px;padding-right:84px;border-radius:12px;background:#f8fafd;
  border:1px solid #e2ecf8;color:#475569;font-family:'Cascadia Code','JetBrains Mono','SFMono-Regular',Consolas,monospace;
  font-size:12px;line-height:1.65;text-align:left;white-space:pre-wrap;overflow-wrap:anywhere;user-select:text}
.copy-btn{position:absolute;top:10px;right:10px;border:1px solid #cbd9ee;border-radius:8px;padding:5px 10px;
  background:#fff;color:#475569;font-family:inherit;font-size:11.5px;font-weight:500;cursor:pointer;
  transition:background-color .16s ease,color .16s ease,border-color .16s ease}
.copy-btn:hover{background:#eaf2ff;border-color:rgba(37,99,235,.35);color:#2563eb}
.hint{color:#64748b;font-size:12.5px;max-width:490px;line-height:1.6}
.close-button{border:0;border-radius:10px;padding:10px 26px;background:#2563eb;color:#fff;font-family:inherit;
  font-size:13.5px;font-weight:600;cursor:pointer;margin-top:4px;box-shadow:0 4px 12px rgba(37,99,235,.24);
  transition:background-color .18s ease,transform .15s ease,box-shadow .18s ease}
.close-button:hover{background:#1d4ed8;transform:translateY(-1px);box-shadow:0 6px 16px rgba(37,99,235,.3)}
.close-button:active{transform:translateY(0)}
.close-button:focus-visible,.copy-btn:focus-visible{outline:2px solid #2563eb;outline-offset:2px}
</style>
</head>
<body>
<div class="dot-field" aria-hidden="true"></div>
<div class="root">
<div class="error-card" role="alert">
  <div class="error-header">
    <div class="error-icon" aria-hidden="true">
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
        <circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12.5"/><line x1="12" y1="16" x2="12.01" y2="16"/>
      </svg>
    </div>
    <h2 class="error-title" id="error-title">${escapeHtml(status.title)}</h2>
  </div>
  <div class="error-message" id="error-message">${escapeHtml(status.message)}</div>
  <div class="error-meta-wrap">
    <div class="error-meta" id="error-meta">日志文件：${escapeHtml(mainLogPath())}${diagnosticMeta}

排查时可将上述文件提供给支持人员。</div>
    <button class="copy-btn" id="copy-meta-btn" type="button">复制信息</button>
  </div>
  <div class="hint">若为安装后的首次启动，常见原因是安全软件扫描新文件导致的瞬时故障，重新启动应用通常可恢复。</div>
  <button class="close-button" id="close-button" type="button">退出 启元AI</button>
</div>
</div>
<script>
document.getElementById('copy-meta-btn').addEventListener('click', async () => {
  const btn = document.getElementById('copy-meta-btn');
  const text = [
    document.getElementById('error-title').textContent,
    document.getElementById('error-message').textContent,
    document.getElementById('error-meta').textContent,
  ].join('\\n\\n');
  try {
    await navigator.clipboard.writeText(text);
    btn.textContent = '已复制';
    setTimeout(() => { btn.textContent = '复制信息'; }, 1800);
  } catch {
    btn.textContent = '请手动选中';
    setTimeout(() => { btn.textContent = '复制信息'; }, 1800);
  }
});
document.getElementById('close-button').addEventListener('click', () => {
  if (window.jiuwenDesktop && typeof window.jiuwenDesktop.closeWindow === 'function') {
    window.jiuwenDesktop.closeWindow();
  } else {
    window.close();
  }
});
</script>
</body>
</html>`;
  return 'data:text/html;charset=utf-8;base64,' + Buffer.from(html, 'utf-8').toString('base64');
}

function diagnosingHtml() {
  // 对齐 Python 桌面 diagnosing 态（"正在诊断启动失败原因"）：doctor 运行期间
  // （最长 60s）的亮色过渡页，避免用户面对空白或旧页面。
  const html = `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
*{margin:0;padding:0;box-sizing:border-box}
html,body{width:100%;height:100%;overflow:hidden;
  background:radial-gradient(ellipse 74% 68% at 50% 42%,#ffffff 0%,#f7fafe 58%,#eef4fc 100%);
  font-family:'PingFang SC','HarmonyOS Sans SC','Microsoft YaHei UI',-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
  color:#1e293b;display:flex;align-items:center;justify-content:center;-webkit-font-smoothing:antialiased;user-select:none}
.dot-field{position:fixed;inset:0;background-image:radial-gradient(circle,rgba(37,99,235,.08) 1.15px,transparent 1.15px);
  background-size:26px 26px;pointer-events:none;
  -webkit-mask-image:radial-gradient(ellipse 56% 52% at 50% 44%,rgba(0,0,0,.85) 0%,rgba(0,0,0,.2) 55%,transparent 86%);
  mask-image:radial-gradient(ellipse 56% 52% at 50% 44%,rgba(0,0,0,.85) 0%,rgba(0,0,0,.2) 55%,transparent 86%)}
.panel{position:relative;z-index:2;display:flex;flex-direction:column;align-items:center;text-align:center;padding:40px}
.diag-emblem{position:relative;width:148px;height:148px;display:flex;align-items:center;justify-content:center;margin-bottom:18px}
.diag-radar{position:absolute;inset:0;width:148px;height:148px;animation:spinCW 2.4s linear infinite}
@keyframes spinCW{from{transform:rotate(0deg)}to{transform:rotate(360deg)}}
.medallion{width:84px;height:84px;border-radius:50%;padding:6px;
  background:linear-gradient(155deg,rgba(255,255,255,.98) 0%,rgba(238,246,255,.92) 100%);
  border:1px solid rgba(255,255,255,.95);
  box-shadow:0 16px 36px -6px rgba(37,99,235,.15),0 4px 12px -4px rgba(15,23,42,.07);
  display:flex;align-items:center;justify-content:center}
.genesis-logo{width:70px;height:70px;display:block;object-fit:contain}
.diag-badge{display:inline-flex;align-items:center;padding:4px 12px;border-radius:9999px;
  background:#fef3c7;color:#b45309;font-size:12px;font-weight:600;margin-bottom:12px}
.diag-title{font-size:21px;font-weight:700;color:#0f172a;margin-bottom:8px}
.diag-desc{font-size:13.5px;color:#475569;line-height:1.65;max-width:420px;margin-bottom:24px}
.progress-rail{position:relative;width:224px;height:4px;border-radius:9999px;background:#fef3c7;overflow:hidden}
.progress-beam{position:absolute;top:0;left:0;width:44%;height:100%;border-radius:9999px;
  background:linear-gradient(90deg,rgba(217,119,6,.15) 0%,#d97706 50%,#f59e0b 88%,rgba(245,158,11,.2) 100%);
  animation:beamSlide 1.85s cubic-bezier(.45,.05,.55,.95) infinite}
@keyframes beamSlide{0%{transform:translateX(-115%)}100%{transform:translateX(255%)}}
@media (prefers-reduced-motion:reduce){.diag-radar{animation:none!important}.progress-beam{animation-duration:3.6s}}
</style>
</head>
<body>
<div class="dot-field" aria-hidden="true"></div>
<div class="panel" aria-live="polite">
  <div class="diag-emblem" aria-hidden="true">
    <svg class="diag-radar" viewBox="0 0 148 148" fill="none" xmlns="http://www.w3.org/2000/svg">
      <defs>
        <linearGradient id="radarWarn" x1="0%" y1="0%" x2="100%" y2="0%">
          <stop offset="0%" stop-color="#D97706" stop-opacity="0"/>
          <stop offset="100%" stop-color="#D97706" stop-opacity=".9"/>
        </linearGradient>
      </defs>
      <circle cx="74" cy="74" r="64" stroke="rgba(217,119,6,.16)" stroke-width="1.5" stroke-dasharray="4 6"/>
      <path d="M 74 10 A 64 64 0 0 1 138 74" stroke="url(#radarWarn)" stroke-width="2.5" stroke-linecap="round"/>
      <circle cx="138" cy="74" r="3.8" fill="#D97706" stroke="#FFFFFF" stroke-width="1.8"/>
    </svg>
    <div class="medallion">
      ${resolveLogoSvg()}
    </div>
  </div>
  <span class="diag-badge">运行环境自检中</span>
  <h2 class="diag-title">正在诊断启动失败原因</h2>
  <p class="diag-desc">服务启动失败，正在检查本机运行环境…</p>
  <div class="progress-rail" role="progressbar" aria-label="诊断进度"><div class="progress-beam"></div></div>
</div>
</body>
</html>`;
  return 'data:text/html;charset=utf-8;base64,' + Buffer.from(html, 'utf8').toString('base64');
}

async function showStartupFailure(error) {
  // 对齐 Python 桌面的失败呈现链（start_services 异常分支）：读子进程 failure
  // 记录 → 按需运行 doctor（期间显示 diagnosing 页）→ 构建 failed status →
  // 失败页呈现诊断信息，用户自行退出；残余服务树立即清理，
  // 但不退出应用。仅当窗口本身不可用时才回退到原生错误框 + 退出。
  console.error('[electron] startup failed', error);
  if (!mainWindow || mainWindow.isDestroyed()) {
    const detail = error instanceof Error ? `${error.message}\n${error.stack || ''}` : String(error);
    dialog.showErrorBox('启元AI WorkPal failed to start', detail);
    requestShutdown(1);
    return;
  }
  void stopServices().catch(error => console.error('[electron] startup cleanup incomplete', error));
  let status;
  try {
    const records = await loadStartupFailures();
    const childFailure = selectStartupFailure(records);
    let doctorResult = null;
    if (shouldRunStartupDoctor(error, childFailure)) {
      try {
        await mainWindow.loadURL(diagnosingHtml());
        if (quitRequested) return;
        mainWindow.show();
        mainWindow.focus();
      } catch (loadError) {
        console.error('[electron] failed to render diagnosing page', loadError);
      }
      doctorResult = await runStartupDoctor();
    } else {
      console.log('[electron] startup doctor skipped; failure already has a non-native cause');
    }
    status = buildStartupFailureStatus(error, doctorResult, childFailure);
  } catch (diagnosticError) {
    console.error('[electron] failed to build startup diagnostics', diagnosticError);
    status = {
      title: '启元AI WorkPal 服务启动失败',
      message: shortStartupError(error?.message) || '未知启动错误',
      component: 'desktop-startup',
      diagnosticPath: startupDiagnosticsDir,
    };
  }
  try {
    await mainWindow.loadURL(failureHtml(status));
    if (quitRequested) return;
    mainWindow.show();
    mainWindow.focus();
  } catch (loadError) {
    console.error('[electron] failed to render startup failure page', loadError);
    dialog.showErrorBox('启元AI WorkPal failed to start', status.message);
    requestShutdown(1);
  }
}

function trustedSender(event) {
  if (!(mainWindow && !mainWindow.isDestroyed())) return false;
  if (event.sender === mainWindow.webContents) return true;
  // 下载气泡是主窗口 contentView 上的原生子视图，复用同一套 browser IPC。
  const bubbleWebContents = downloadBubble?.getWebContents();
  return Boolean(bubbleWebContents && event.sender === bubbleWebContents);
}

function registerHandler(channel, handler) {
  ipcMain.handle(channel, async (event, ...args) => {
    if (!trustedSender(event)) throw new Error('Untrusted IPC sender');
    return handler(...args);
  });
}

function sanitizeFilename(filename, fallback = 'download') {
  const base = path
    .basename(String(filename || ''))
    .replace(/[\0<>:"/\\|?*]/g, '_')
    .trim();
  return base || fallback;
}

function getPreferredDownloadPath(filename) {
  return path.join(app.getPath('downloads'), sanitizeFilename(filename));
}

async function uniqueDownloadPath(filename) {
  const downloads = app.getPath('downloads');
  const safeName = sanitizeFilename(filename);
  const extension = path.extname(safeName);
  const stem = path.basename(safeName, extension);
  let candidate = path.join(downloads, safeName);
  for (let counter = 1; ; counter += 1) {
    try {
      await fs.access(candidate);
      candidate = path.join(downloads, `${stem} (${counter})${extension}`);
    } catch {
      return candidate;
    }
  }
}

/** Decode a browser FileReader-style data URL into bytes for local save. */
function decodeDownloadDataUrl(dataUrl) {
  const raw = String(dataUrl);
  if (!raw.startsWith('data:')) throw new Error('Unsupported download protocol: data-url');
  const comma = raw.indexOf(',');
  if (comma < 0) throw new Error('Invalid data URL');
  const metadata = raw.slice(5, comma);
  const payload = raw.slice(comma + 1);
  const isBase64 = /(?:^|;)base64$/i.test(metadata);
  if (isBase64) return Buffer.from(payload, 'base64');
  return Buffer.from(decodeURIComponent(payload), 'utf8');
}

async function saveDownloadedFile(url, filename) {
  // File-preview text downloads (e.g. manifest.json) pass a data: URL from the
  // renderer. Accept those locally; keep rejecting other non-http(s) schemes.
  const rawUrl = String(url);
  let inlineBytes = null;
  let targetUrl = null;
  if (rawUrl.startsWith('data:')) {
    inlineBytes = decodeDownloadDataUrl(rawUrl);
  } else {
    targetUrl = new URL(rawUrl, currentFrontendUrl);
    if (targetUrl.protocol !== 'http:' && targetUrl.protocol !== 'https:') {
      throw new Error(`Unsupported download protocol: ${targetUrl.protocol}`);
    }
  }
  const result = await dialog.showSaveDialog(mainWindow, {
    defaultPath: path.join(app.getPath('downloads'), sanitizeFilename(filename)),
  });
  if (result.canceled || !result.filePath) return { ok: false, cancelled: true };
  const targetPath = result.filePath;
  const temporaryPath = path.join(path.dirname(targetPath), `.${path.basename(targetPath)}.${randomUUID()}.part`);
  let temporaryCreated = false;
  try {
    if (inlineBytes) {
      // Mark created as soon as the exclusive create succeeds so a mid-write
      // failure (e.g. ENOSPC) still removes the leftover .part in finally.
      const handle = await fs.open(temporaryPath, 'wx');
      temporaryCreated = true;
      try {
        await handle.writeFile(inlineBytes);
      } finally {
        await handle.close().catch(() => {});
      }
    } else {
      const response = await net.fetch(targetUrl);
      if (!response.ok) throw new Error(`Download failed with HTTP ${response.status}`);
      if (!response.body) throw new Error('Download response has no body');
      const handle = await fs.open(temporaryPath, 'wx');
      temporaryCreated = true;
      await pipeline(Readable.fromWeb(response.body), handle.createWriteStream());
    }
    await fs.rename(temporaryPath, targetPath);
    temporaryCreated = false;
  } finally {
    if (temporaryCreated) await fs.unlink(temporaryPath).catch(error => console.warn('Failed to remove partial download:', error));
  }
  shell.showItemInFolder(targetPath);
  return { ok: true, cancelled: false };
}

// ─── Blob 分块保存事务 ──────────────────────────────────────────────────────
// 契约对齐 Python 桌面 desktop_app 的 begin/append/finish/abort_blob_save：
// 元数据白名单、1MiB 分块、校验 PNG 签名、同目录临时文件 + 原子替换。
const BLOB_EXPORT_SPECS = {
  'image/png': { suffixes: ['.png'], parameters: [], filter: { name: 'PNG Image', extensions: ['png'] } },
  'image/svg+xml': { suffixes: ['.svg'], parameters: ['charset=utf-8'], filter: { name: 'SVG Image', extensions: ['svg'] } },
  'text/plain': { suffixes: ['.mmd'], parameters: ['charset=utf-8'], filter: { name: 'Mermaid Diagram', extensions: ['mmd'] } },
  'application/json': { suffixes: ['.json'], parameters: ['charset=utf-8'], filter: { name: 'JSON Archive', extensions: ['json'] } },
  // Trajectory panel exports (.trajectory.zip / .trajectory.jsonl). Keep in sync
  // with DATA_URL_EXPORT_SPECS in desktop_app.py (contract test enforces this).
  'application/zip': { suffixes: ['.zip'], parameters: [], filter: { name: 'ZIP Archive', extensions: ['zip'] } },
  // Windows registry often maps .zip to this legacy alias and the download
  // response may carry it, so treat it as the same archive format.
  'application/x-zip-compressed': { suffixes: ['.zip'], parameters: [], filter: { name: 'ZIP Archive', extensions: ['zip'] } },
  'application/jsonl': { suffixes: ['.jsonl'], parameters: ['charset=utf-8'], filter: { name: 'JSONL Archive', extensions: ['jsonl'] } },
};
const BASE64_CHUNK_PATTERN = /^[A-Za-z0-9+/]+={0,2}$/;
const blobSaveTransfers = new Map();

function resolveBlobExport(filename, mimeType, totalSize) {
  const safeName = sanitizeFilename(filename, '');
  if (!safeName) throw new Error('empty_filename');
  if (typeof totalSize !== 'number' || !Number.isInteger(totalSize)
    || totalSize < 0 || totalSize > MAX_JAVASCRIPT_SAFE_INTEGER) {
    throw new Error('invalid_blob_size');
  }
  if (typeof mimeType !== 'string') throw new Error('invalid_blob_mime_type');
  const metadata = mimeType.split(';').map(part => part.trim().toLowerCase());
  const spec = BLOB_EXPORT_SPECS[metadata[0]];
  if (!spec) throw new Error('unsupported_blob_mime_type');
  const parameters = metadata.slice(1);
  if (new Set(parameters).size !== parameters.length
    || parameters.some(parameter => !spec.parameters.includes(parameter))) {
    throw new Error('unsupported_blob_mime_parameters');
  }
  if (!spec.suffixes.includes(path.extname(safeName).toLowerCase())) {
    throw new Error('blob_filename_extension_mismatch');
  }
  return { safeName, mimeType: metadata[0], spec };
}

async function discardBlobSaveTransfer(transfer) {
  try {
    await transfer.handle.close();
  } catch { /* already closed */ }
  try {
    await fs.rm(transfer.tempPath, { force: true });
  } catch (error) {
    console.warn('[electron] failed to remove partial blob export', transfer.tempPath, error);
  }
}

async function abortAllBlobSaves() {
  const transfers = [...blobSaveTransfers.values()];
  blobSaveTransfers.clear();
  for (const transfer of transfers) {
    await discardBlobSaveTransfer(transfer);
  }
}

// ─── 本机文件选择 / 附件元数据 ───────────────────────────────────────────────
// 契约对齐 desktop_app 的四个 pywebview API(select_local_files /
// select_local_file_path / describe_local_files / get_clipboard_files):
// 白名单对话框过滤、图片内联 base64(≤10MiB)、黑名单扩展名返回 error 字段、
// 上次选择目录记忆(~/.jiuwenswarm/last_file_picker_dir.txt, 与 Python 桌面
// 及 web 通道共享该状态文件)。
const ATTACHMENT_DIALOG_EXTENSIONS = [
  '.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.svg', '.ico', '.jfif',
  '.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx',
  '.txt', '.md', '.markdown', '.csv', '.tsv', '.rtf',
  '.odt', '.ods', '.odp', '.json', '.xml', '.yaml', '.yml',
  '.html', '.htm', '.css', '.js', '.ts', '.tsx', '.jsx',
  '.py', '.java', '.c', '.cpp', '.h', '.go', '.rs', '.rb', '.php', '.sql',
  '.ipynb', '.toml', '.ini', '.log',
  '.zip', '.rar', '.7z', '.tar', '.gz',
  '.mp3', '.wav', '.flac', '.aac', '.ogg', '.m4a', '.wma',
  '.mp4', '.avi', '.mov', '.mkv', '.webm', '.wmv', '.flv',
];
// 与 file_picker.ATTACHMENT_DIALOG_EXTENSIONS 保持同步: 故意不含黑名单扩展名,
// 也不提供 All files 项。
const ATTACHMENT_DIALOG_FILTER = [{
  name: 'Allowed files',
  extensions: ATTACHMENT_DIALOG_EXTENSIONS.map(ext => ext.slice(1)),
}];
const IMAGE_PICK_EXTENSIONS = new Set(['.png', '.jpg', '.jpeg', '.webp', '.gif', '.jfif']);
const MAX_IMAGE_PICK_BYTES = 10 * 1024 * 1024;
const FORBIDDEN_PICK_EXTENSIONS = new Set([
  '.exe', '.dll', '.msi', '.scr', '.bat', '.cmd', '.ps1', '.vbs', '.wsf', '.hta',
  '.jar', '.lnk', '.bin', '.so', '.dylib', '.app', '.dmg', '.pkg', '.command',
  '.scpt', '.scptd', '.workflow', '.xpc', '.bundle', '.framework', '.kext',
  '.prefpane', '.saver', '.component',
]);
const MIME_BY_EXTENSION = new Map(Object.entries({
  '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp',
  '.gif': 'image/gif', '.bmp': 'image/bmp', '.svg': 'image/svg+xml',
  '.ico': 'image/vnd.microsoft.icon', '.jfif': 'image/jpeg',
  '.pdf': 'application/pdf', '.doc': 'application/msword',
  '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  '.xls': 'application/vnd.ms-excel',
  '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  '.ppt': 'application/vnd.ms-powerpoint',
  '.pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
  '.txt': 'text/plain', '.md': 'text/markdown', '.markdown': 'text/markdown',
  '.csv': 'text/csv', '.tsv': 'text/tab-separated-values', '.rtf': 'application/rtf',
  '.odt': 'application/vnd.oasis.opendocument.text',
  '.ods': 'application/vnd.oasis.opendocument.spreadsheet',
  '.odp': 'application/vnd.oasis.opendocument.presentation',
  '.json': 'application/json', '.xml': 'text/xml', '.yaml': 'text/yaml', '.yml': 'text/yaml',
  '.html': 'text/html', '.htm': 'text/html', '.css': 'text/css', '.js': 'text/javascript',
  '.ts': 'video/mp2t', '.py': 'text/x-python', '.java': 'text/x-java-source',
  '.c': 'text/x-c', '.cpp': 'text/x-c++', '.h': 'text/x-chdr', '.go': 'text/x-go',
  '.rs': 'text/rust', '.rb': 'text/x-ruby', '.php': 'application/x-httpd-php',
  '.sql': 'text/x-sql', '.ipynb': 'application/x-ipynb+json', '.toml': 'application/toml',
  '.log': 'text/plain', '.zip': 'application/zip', '.rar': 'application/vnd.rar',
  '.7z': 'application/x-7z-compressed', '.tar': 'application/x-tar', '.gz': 'application/gzip',
  '.mp3': 'audio/mpeg', '.wav': 'audio/wav', '.flac': 'audio/flac', '.aac': 'audio/aac',
  '.ogg': 'audio/ogg', '.m4a': 'audio/mp4', '.wma': 'audio/x-ms-wma',
  '.mp4': 'video/mp4', '.avi': 'video/x-msvideo', '.mov': 'video/quicktime',
  '.mkv': 'video/x-matroska', '.webm': 'video/webm', '.wmv': 'video/x-ms-wmv',
  '.flv': 'video/x-flv',
}));
const LAST_FILE_PICKER_DIR_FILENAME = 'last_file_picker_dir.txt';

function lastFilePickerDirPath() {
  return path.join(app.getPath('home'), '.jiuwenswarm', LAST_FILE_PICKER_DIR_FILENAME);
}

function expandHomePath(input) {
  const trimmed = String(input ?? '').trim();
  if (trimmed === '~' || trimmed.startsWith('~/') || trimmed.startsWith('~\\')) {
    return path.join(app.getPath('home'), trimmed.slice(1));
  }
  return trimmed;
}

async function readRememberedPickerDir() {
  // 与 file_picker.get_last_file_picker_dir 一致: 目录不存在时返回 null。
  try {
    const raw = (await fs.readFile(lastFilePickerDirPath(), 'utf8')).trim();
    if (!raw) return null;
    const stat = await fs.stat(raw).catch(() => null);
    if (!stat?.isDirectory()) return null;
    return raw;
  } catch {
    return null;
  }
}

async function rememberPickerDir(filePath) {
  // 与 file_picker.remember_file_picker_dir 一致: 记住所选文件的父目录。
  try {
    const directory = path.dirname(String(filePath || ''));
    if (!directory) return;
    const stat = await fs.stat(directory).catch(() => null);
    if (!stat?.isDirectory()) return;
    await fs.mkdir(path.dirname(lastFilePickerDirPath()), { recursive: true });
    await fs.writeFile(lastFilePickerDirPath(), `${directory}\n`, 'utf8');
  } catch { /* best effort */ }
}

async function resolveFilePickerInitialDir(initialDir) {
  // explicit → remembered → home(file_picker.resolve_file_picker_initial_dir)。
  for (const raw of [initialDir, await readRememberedPickerDir()]) {
    const expanded = expandHomePath(raw);
    if (!expanded) continue;
    const stat = await fs.stat(expanded).catch(() => null);
    if (stat?.isDirectory()) return expanded;
  }
  return app.getPath('home');
}

async function describeLocalFile(rawPath) {
  // 与 desktop_app._describe_local_file 同形: 非文件跳过; 图片内联 base64,
  // 超限/读失败/黑名单扩展名返回 error 字段, 其余为 document。
  const input = expandHomePath(rawPath);
  if (!input) return null;
  let absolute;
  try {
    absolute = await fs.realpath(input);
  } catch {
    absolute = path.resolve(input);
  }
  const stat = await fs.stat(absolute).catch(() => null);
  if (!stat?.isFile()) {
    console.warn(`[electron] picked path is not a file: ${absolute}`);
    return null;
  }
  const ext = path.extname(absolute).toLowerCase();
  const base = {
    path: absolute,
    filename: path.basename(absolute),
    size: stat.size,
    mime_type: MIME_BY_EXTENSION.get(ext) || 'application/octet-stream',
  };
  if (IMAGE_PICK_EXTENSIONS.has(ext)) {
    if (base.size > MAX_IMAGE_PICK_BYTES) {
      return { ...base, kind: 'image', error: 'image_too_large' };
    }
    try {
      const payload = await fs.readFile(absolute);
      return { ...base, kind: 'image', base64: payload.toString('base64') };
    } catch (error) {
      console.warn(`[electron] failed to read image ${absolute}:`, error?.message || error);
      return { ...base, kind: 'image', error: 'read_failed' };
    }
  }
  if (FORBIDDEN_PICK_EXTENSIONS.has(ext)) {
    return { ...base, kind: 'document', error: 'forbidden' };
  }
  return { ...base, kind: 'document' };
}

async function describeLocalPaths(paths) {
  const results = [];
  for (const raw of paths) {
    const item = await describeLocalFile(raw);
    if (item) results.push(item);
  }
  return results;
}

function clipboardFileNameW() {
  // Explorer 复制文件时写 FileNameW(宽字符、仅单个路径)。
  try {
    if (!clipboard.has('FileNameW')) return null;
    const first = clipboard.readBuffer('FileNameW').toString('ucs2').split('\0', 1)[0];
    const trimmed = first.trim();
    return trimmed || null;
  } catch {
    return null;
  }
}

function readClipboardFileDropList() {
  // Electron clipboard 无法按名读取 CF_HDROP(标准格式, 不经 RegisterClipboardFormat
  // 解析, 已实测 has('CF_HDROP')=false), 多文件列表经 PowerShell GetFileDropList
  // 读取, 与 desktop_app._clipboard_file_paths_windows 的 CF_HDROP 语义一致。
  // 仅在 FileNameW 门控命中(剪贴板确实有文件)后调用; 文本粘贴不触发。
  return new Promise(resolve => {
    const script = '[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; '
      + 'Add-Type -AssemblyName System.Windows.Forms; '
      + '[System.Windows.Forms.Clipboard]::GetFileDropList() | ForEach-Object { $_ }';
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', script],
      { windowsHide: true, timeout: 8000, maxBuffer: 1024 * 1024, encoding: 'utf8' },
      (error, stdout) => {
        if (error) {
          console.warn('[electron] clipboard FileDropList read failed', error?.message || error);
          resolve([]);
          return;
        }
        resolve(stdout.split(/\r?\n/).map(item => item.trim()).filter(Boolean));
      },
    );
  });
}

function clipboardFilePathsMacos() {
  // best effort: NSFilenamesPboardType 是 plist XML, 提取 <string> 路径项。
  try {
    const raw = clipboard.read('NSFilenamesPboardType');
    if (!raw || !raw.includes('<string>')) return [];
    return [...raw.matchAll(/<string>([^<]*)<\/string>/g)]
      .map(match => match[1]
        .replaceAll('&lt;', '<')
        .replaceAll('&gt;', '>')
        .replaceAll('&quot;', '"')
        .replaceAll('&apos;', "'")
        .replaceAll('&amp;', '&')
        .trim())
      .filter(Boolean);
  } catch {
    return [];
  }
}

async function clipboardFilePaths() {
  // 对齐 desktop_app._clipboard_file_paths: Windows 多文件、macOS 尽力、Linux 空。
  if (process.platform === 'win32') {
    if (!clipboard.has('FileNameW')) return [];
    const multi = await readClipboardFileDropList();
    if (multi.length) return multi;
    const single = clipboardFileNameW();
    return single ? [single] : [];
  }
  if (process.platform === 'darwin') return clipboardFilePathsMacos();
  return [];
}

// ─── 启动诊断 / doctor ───────────────────────────────────────────────────────
// 对齐 desktop_app 的启动诊断链: 每次启动创建会话诊断目录并注入子进程
// (JIUWENSWARM_STARTUP_DIAGNOSTICS_DIR), 冻结 exe 子进程失败时把 failure-*.json
// 写入该目录; 启动失败后按需运行后端 --doctor 自检, 用 child failure + doctor
// 结果构建明确的失败页信息(_build_failed_status 同形契约)。
const STARTUP_DIAGNOSTICS_DIR_ENV = 'JIUWENSWARM_STARTUP_DIAGNOSTICS_DIR';
// desktop_app.STARTUP_DOCTOR_TIMEOUT_SECONDS = DOCTOR_TIMEOUT_SECONDS(45) + 15
const STARTUP_DOCTOR_TIMEOUT_MS = 60_000;
const FAILURE_MESSAGE_MAX_CHARS = 700;
const NATIVE_FAILURE_MARKERS = [
  'dll load failed',
  '.pyd',
  'dynamic module',
  'native extension',
  'cannot open shared object file',
  'failed to load shared library',
  'mach-o',
];
// startup_diagnostics._NATIVE_SYSTEM_DEPENDENCIES: 扩展与其已知系统级前置库,
// 两者同时失败时优先报系统库为根因。
const NATIVE_SYSTEM_DEPENDENCIES = new Map([
  ['grpc._cython.cygrpc', ['dbghelp.dll']],
]);
let startupDiagnosticsDir = null;
let doctorOutputPath = null;

function createStartupDiagnosticsSession() {
  // 对齐 DesktopRuntime.__init__: ~/.jiuwenswarm/agent/.logs/startup/<id>,
  // 创建失败时回退到系统临时目录。
  const startupId = randomUUID().replaceAll('-', '');
  const preferred = path.join(
    app.getPath('home'), '.jiuwenswarm', 'agent', '.logs', 'startup', startupId,
  );
  try {
    fsSync.mkdirSync(preferred, { recursive: true });
    startupDiagnosticsDir = preferred;
  } catch (error) {
    console.warn('[electron] failed to create startup diagnostics dir', error);
    const fallback = path.join(os.tmpdir(), 'jiuwenswarm-startup', startupId);
    fsSync.mkdirSync(fallback, { recursive: true });
    startupDiagnosticsDir = fallback;
  }
  doctorOutputPath = path.join(startupDiagnosticsDir, 'doctor.json');
}

async function loadStartupFailures() {
  // 对齐 load_startup_failures: 只读本会话目录, 按时间升序。
  const records = [];
  if (!startupDiagnosticsDir) return records;
  let entries;
  try {
    entries = await fs.readdir(startupDiagnosticsDir);
  } catch {
    return records;
  }
  for (const name of entries) {
    if (!name.startsWith('failure-') || !name.endsWith('.json')) continue;
    try {
      const payload = JSON.parse(await fs.readFile(path.join(startupDiagnosticsDir, name), 'utf8'));
      if (payload && typeof payload === 'object' && payload.type === 'startup_failure') {
        payload.diagnostic_path = path.join(startupDiagnosticsDir, name);
        records.push(payload);
      }
    } catch { /* unreadable record: skip */ }
  }
  records.sort((a, b) => String(a.timestamp_utc || '').localeCompare(String(b.timestamp_utc || '')));
  return records;
}

function isNativeStartupFailure(record) {
  // 对齐 is_native_startup_failure: import 错误或 native 加载特征。
  if (!record) return false;
  const errorType = String(record.error_type || '');
  if (errorType === 'ImportError' || errorType === 'ModuleNotFoundError') return true;
  const details = `${record.message || ''}\n${record.traceback || ''}`.toLowerCase();
  return NATIVE_FAILURE_MARKERS.some(marker => details.includes(marker));
}

function selectStartupFailure(records) {
  // 对齐 select_startup_failure: 优先可操作的 native/import 错误
  // (×10), 其次非 SystemExit(×1), 同分取时间序最早的(与 Python max 一致)。
  let best = null;
  let bestScore = -1;
  for (const record of records) {
    const score = (isNativeStartupFailure(record) ? 10 : 0)
      + (String(record.error_type || '') !== 'SystemExit' ? 1 : 0);
    if (score > bestScore) {
      bestScore = score;
      best = record;
    }
  }
  return best;
}

function shouldRunStartupDoctor(error, childFailure) {
  // 对齐 _should_run_startup_doctor: 仅打包版; native 失败必跑;
  // 无失败记录/SystemExit 且错误文本含子进程退出码时跑(诊断未知退出)。
  if (!app.isPackaged) return false;
  if (isNativeStartupFailure(childFailure)) return true;
  const childErrorType = String((childFailure || {}).error_type || '');
  const unexplainedChildExit = childFailure == null || childErrorType === 'SystemExit';
  return unexplainedChildExit && String(error?.message || '').includes('exited with code');
}

function runStartupDoctor() {
  // 对齐 _run_doctor_after_failure: 后端 exe --doctor(自带 45s supervisor 超时),
  // 结果写 doctor.json; 外层 60s 硬超时, 超时杀树。
  if (!app.isPackaged) return Promise.resolve(null);
  console.log('[electron] running startup doctor after service failure');
  return new Promise(resolve => {
    let child;
    try {
      const env = {
        ...process.env,
        JIUWENSWARM_DESKTOP: '1',
        JIUWENSWARM_ELECTRON: '1',
      };
      if (startupDiagnosticsDir) env[STARTUP_DIAGNOSTICS_DIR_ENV] = startupDiagnosticsDir;
      child = spawn(backendExecutable(), ['--doctor', '--doctor-output', doctorOutputPath], {
        cwd: serviceWorkingDirectory(),
        env,
        detached: process.platform !== 'win32',
        stdio: app.isPackaged ? ['ignore', logStreamFor('doctor'), logStreamFor('doctor')] : 'inherit',
        windowsHide: true,
        shell: false,
      });
    } catch (error) {
      console.warn('[electron] startup doctor failed to run', error);
      resolve(null);
      return;
    }
    serviceProcesses.set('doctor', child);
    const finish = () => {
      clearTimeout(timer);
      serviceProcesses.delete('doctor');
      resolve(loadDoctorResult());
    };
    const timer = setTimeout(() => {
      console.warn('[electron] startup doctor timed out');
      void terminateService(child).catch(error =>
        console.error('[electron] background service cleanup incomplete', error));
    }, STARTUP_DOCTOR_TIMEOUT_MS);
    child.once('exit', finish);
    child.once('error', error => {
      console.warn('[electron] startup doctor failed to run', error);
      finish();
    });
  });
}

async function loadDoctorResult() {
  try {
    const payload = JSON.parse(await fs.readFile(doctorOutputPath, 'utf8'));
    if (payload && typeof payload === 'object' && payload.type === 'doctor_result') return payload;
  } catch { /* absent or invalid */ }
  return null;
}

function selectBlockingDoctorCheck(doctorResult, startupFailure) {
  // 对齐 select_blocking_doctor_check: 仅当 doctor 失败项能解释启动阻塞时
  // 上报(匹配失败记录中的 native 组件名; 系统库前置依赖优先报根因)。
  if (!doctorResult || doctorResult.status !== 'environment_error') return null;
  const checks = Array.isArray(doctorResult.checks) ? doctorResult.checks : [];
  const failedChecks = checks.filter(check => check && typeof check === 'object' && check.status === 'failed');
  if (!failedChecks.length) return null;
  if (startupFailure != null && !isNativeStartupFailure(startupFailure)) return null;
  const failureText = startupFailure
    ? `${startupFailure.message || ''}\n${startupFailure.traceback || ''}`.toLowerCase()
    : '';
  const nameAppears = (name, leafName) => failureText.includes(name)
    || (leafName.length >= 4 && failureText.includes(leafName));
  const matchedNativeChecks = [];
  for (const check of failedChecks) {
    if (check.kind !== 'native_import') continue;
    const name = String(check.name || '').toLowerCase();
    if (failureText && nameAppears(name, name.split('.').pop())) matchedNativeChecks.push(check);
  }
  const dependencyCandidates = startupFailure == null
    ? failedChecks.filter(check => check.kind === 'native_import')
    : matchedNativeChecks;
  const failedByName = new Map(failedChecks.map(check => [String(check.name || '').toLowerCase(), check]));
  for (const nativeCheck of dependencyCandidates) {
    const dependencies = NATIVE_SYSTEM_DEPENDENCIES.get(String(nativeCheck.name || '').toLowerCase()) || [];
    for (const dependency of dependencies) {
      const rootCheck = failedByName.get(dependency.toLowerCase());
      if (rootCheck) return rootCheck;
    }
  }
  if (matchedNativeChecks.length) return matchedNativeChecks[0];
  if (startupFailure == null && failedChecks.length === 1) return failedChecks[0];
  return null;
}

function shortStartupError(value, maxChars = FAILURE_MESSAGE_MAX_CHARS) {
  // 对齐 desktop_app._short_error。
  const message = String(value ?? '').trim();
  if (message.length <= maxChars) return message;
  return message.slice(0, maxChars - 3) + '...';
}

function buildStartupFailureStatus(error, doctorResult, childFailure) {
  // 对齐 _build_failed_status: doctor 阻塞项 > 子进程失败记录 > 原始异常。
  const blockingCheck = selectBlockingDoctorCheck(doctorResult, childFailure);
  if (blockingCheck != null) {
    const component = String(blockingCheck.name || 'unknown');
    const displayName = String(blockingCheck.display_name || component);
    return {
      title: '运行环境缺少必要组件',
      message: `${displayName} 无法加载：${shortStartupError(blockingCheck.message || '加载失败')}`,
      component,
      diagnosticPath: doctorOutputPath,
    };
  }
  if (childFailure != null) {
    const role = String(childFailure.process_role || 'service');
    const errorType = String(childFailure.error_type || 'Error');
    return {
      title: '启元AI WorkPal 服务启动失败',
      message: `${role}: ${errorType}: ${shortStartupError(childFailure.message || error?.message)}`,
      component: role,
      diagnosticPath: childFailure.diagnostic_path || startupDiagnosticsDir,
    };
  }
  return {
    title: '启元AI WorkPal 服务启动失败',
    message: shortStartupError(error?.message) || '未知启动错误',
    component: 'desktop-startup',
    diagnosticPath: startupDiagnosticsDir,
  };
}

// 从厂商文档页 HTML 实时提取隐式授权直链。只接受落在 successOrigin 下、路径含
// /oauth/ 且以 authorize 结尾的链接（即授权端点与成功页同源），HTML 实体会反转义
// （文档页把查询参数里的 & 写成 &#x26; / &amp;）。抓取失败或页面中没有授权链接时
// 返回 null，前端保持手动粘贴流程。
async function fetchImplicitAuthorizeUrl(docPage, successOrigin) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 10000);
  let html;
  try {
    const response = await net.fetch(docPage.href, { signal: controller.signal });
    if (!response.ok) return null;
    html = await response.text();
  } catch (error) {
    console.warn('[electron] fetch oauth doc page failed', error);
    return null;
  } finally {
    clearTimeout(timer);
  }
  const pattern = new RegExp(
    `${successOrigin.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}/[\\w./-]*authorize\\?[^"'<>\\s]+`,
  );
  const match = pattern.exec(html);
  if (!match) return null;
  const href = match[0]
    .replace(/&#x26;/gi, '&')
    .replace(/&#38;/g, '&')
    .replace(/&amp;/g, '&');
  try {
    return new URL(href);
  } catch {
    return null;
  }
}

// One identifier per application start; every window of this start shares it, so a
// startup splash plays once (Gateway S_09).
const LAUNCH_ID = randomUUID();

let workpalUpdatesInstance = null;

function runWorkpalUpdateHelper(args, { detached = false, stdinJson = null, onProgress = null, captureStdout = false } = {}) {
  const command = app.isPackaged ? backendExecutable() : 'uv';
  const fullArgs = app.isPackaged
    ? ['--workpal-update-helper', ...args]
    : ['run', 'python', '-m', 'jiuwenswarm.genesis_updates.helper_cli', ...args];
  const helperEnv = {
    ...getGenesisChildEnv(process.env),
    JIUWENSWARM_DESKTOP: '1',
    JIUWENSWARM_ELECTRON: '1',
  };
  if (detached) {
    try {
      const hasStdin = stdinJson !== null && stdinJson !== undefined;
      const child = spawn(command, fullArgs, {
        cwd: serviceWorkingDirectory(),
        env: helperEnv,
        detached: true,
        stdio: hasStdin ? ['pipe', 'ignore', 'ignore'] : 'ignore',
        windowsHide: true,
        shell: false,
      });
      child.once('error', () => {});
      if (hasStdin && child.stdin) {
        try {
          child.stdin.write(`${JSON.stringify(stdinJson)}\n`);
          child.stdin.end();
        } catch {}
      }
      child.unref();
      return Promise.resolve({ ok: true, code: '' });
    } catch {
      return Promise.resolve({ ok: false, code: 'UPDATE_HELPER_SPAWN_FAILED' });
    }
  }
  return new Promise(resolve => {
    try {
      const hasStdin = stdinJson !== null && stdinJson !== undefined;
      const needStdout = Boolean(onProgress || captureStdout);
      const child = spawn(command, fullArgs, {
        cwd: serviceWorkingDirectory(),
        env: helperEnv,
        stdio: [hasStdin ? 'pipe' : 'ignore', needStdout ? 'pipe' : 'ignore', 'ignore'],
        windowsHide: true,
        shell: false,
      });
      if (hasStdin && child.stdin) {
        try {
          child.stdin.write(`${JSON.stringify(stdinJson)}\n`);
          child.stdin.end();
        } catch {}
      }
      let stdoutBuf = '';
      let lineRemainder = '';
      if (needStdout && child.stdout) {
        child.stdout.on('data', chunk => {
          const text = chunk.toString('utf8');
          if (captureStdout && stdoutBuf.length < 1024 * 1024) stdoutBuf += text;
          if (onProgress) {
            lineRemainder += text;
            const lines = lineRemainder.split(/\r?\n/);
            lineRemainder = lines.pop() || '';
            for (const line of lines) {
              const trimmed = line.trim();
              if (!trimmed.startsWith('{')) continue;
              try {
                const parsed = JSON.parse(trimmed);
                if (parsed && parsed.event === 'progress') onProgress(parsed);
              } catch {}
            }
          }
        });
      }
      child.once('error', () => resolve({ ok: false, code: 'UPDATE_HELPER_SPAWN_FAILED', stdout: '' }));
      child.once('exit', code => resolve({
        ok: code === 0,
        code: code === 0 ? '' : `UPDATE_HELPER_EXIT_${code}`,
        stdout: stdoutBuf,
      }));
    } catch {
      resolve({ ok: false, code: 'UPDATE_HELPER_SPAWN_FAILED', stdout: '' });
    }
  });
}

function runWorkpalAptProbe(args) {
  const command = app.isPackaged ? backendExecutable() : 'uv';
  const fullArgs = app.isPackaged
    ? ['--workpal-apt-probe', ...args]
    : ['run', 'python', '-m', 'jiuwenswarm.genesis_linux.apt_probe', ...args];
  return new Promise(resolve => {
    try {
      const child = spawn(command, fullArgs, {
        cwd: serviceWorkingDirectory(),
        env: {
          ...getGenesisChildEnv(process.env),
          JIUWENSWARM_DESKTOP: '1',
          JIUWENSWARM_ELECTRON: '1',
        },
        stdio: ['ignore', 'pipe', 'ignore'],
        windowsHide: true,
        shell: false,
      });
      let output = '';
      const timer = setTimeout(() => {
        try { child.kill(); } catch {}
        resolve({ ok: false, reason: 'PACKAGE_MANAGER_VERIFY_TIMEOUT' });
      }, 15000);
      child.stdout.on('data', chunk => {
        if (output.length < 1024 * 1024) output += chunk.toString('utf8');
      });
      child.once('error', () => {
        clearTimeout(timer);
        resolve({ ok: false, reason: 'PACKAGE_MANAGER_VERIFY_FAILED' });
      });
      child.once('exit', code => {
        clearTimeout(timer);
        if (code !== 0) {
          resolve({ ok: false, reason: 'PACKAGE_MANAGER_VERIFY_FAILED' });
          return;
        }
        try {
          const line = output.trim().split(/\r?\n/).filter(Boolean).pop() || '{}';
          const result = JSON.parse(line);
          if (result.action === 'none' || result.reason === 'UP_TO_DATE') {
            resolve({ ok: true, action: 'none', reason: 'UP_TO_DATE' });
          } else if (result.action === 'use_package_manager' && result.allowed === true) {
            resolve({ ok: true, action: 'use_package_manager', reason: result.reason || 'UPDATE_AVAILABLE' });
          } else {
            resolve({ ok: false, reason: typeof result.reason === 'string' ? result.reason : 'PACKAGE_MANAGER_UNAVAILABLE' });
          }
        } catch {
          resolve({ ok: false, reason: 'PACKAGE_MANAGER_VERIFY_FAILED' });
        }
      });
    } catch {
      resolve({ ok: false, reason: 'PACKAGE_MANAGER_VERIFY_FAILED' });
    }
  });
}

function createPackageManagerVerifier(signedSourceConfig = {}, resolvedGenesisEnv = null) {
  if (process.platform !== 'linux') return undefined;
  return async ({ destinationRef, identity }) => {
    const envApt = resolvedGenesisEnv?.endpoints?.update_apt_source_uri || '';
    const sourceUri = (envApt || (resolvedGenesisEnv?.deployment_mode === 'private' ? '' : signedSourceConfig.apt_source_uri) || '').trim();
    if (!sourceUri) return { ok: false, reason: 'SOURCE_NOT_CONFIGURED' };
    if (typeof destinationRef !== 'string' || !destinationRef) {
      return { ok: false, reason: 'PACKAGE_MANAGER_DESTINATION_INVALID' };
    }
    const packageName = process.env.WORKPAL_APT_PACKAGE || 'workpal';
    const currentVersion = typeof identity?.native_version === 'string' ? identity.native_version : '';
    const archTag = typeof identity?.native_arch_tag === 'string' && identity.native_arch_tag.trim()
      ? identity.native_arch_tag.trim()
      : 'loongarch64';
    if (!currentVersion) return { ok: false, reason: 'PACKAGE_MANAGER_VERSION_UNKNOWN' };
    return runWorkpalAptProbe([
      '--destination-uri', sourceUri,
      '--current-version', currentVersion,
      '--package', packageName,
      '--arch', archTag,
    ]);
  };
}

function registerIpcHandlers() {
  const workpalInstallDir = path.join(__dirname, 'workpal-update');
  const loadedIdentity = loadInstallIdentity({
    installDir: workpalInstallDir,
    fsSync,
    crypto: require('node:crypto'),
  });
  const signedSourceConfig = loadedIdentity.identity?.status === 'verified' && loadedIdentity.sourceConfig
    ? loadedIdentity.sourceConfig
    : {};
  const packagedTufRoot = path.join(workpalInstallDir, 'tuf-root.json');
  const defaultTufRoot = fsSync.existsSync(packagedTufRoot) ? packagedTufRoot : '';
  const envAutoUpdate = process.env.WORKPAL_AUTO_UPDATE_ENABLED;
  const resolvedAutoUpdate = envAutoUpdate !== undefined
    ? envAutoUpdate === '1'
    : signedSourceConfig.auto_update_enabled === true;

  const resolvedPublisher = (process.env.WORKPAL_UPDATE_EXPECTED_PUBLISHER || signedSourceConfig.expected_publisher || '').trim();
  const rawSigningMode = (process.env.WORKPAL_CODE_SIGNING_MODE || signedSourceConfig.code_signing_mode || '').trim().toLowerCase();
  const requireWindowsSignature = rawSigningMode === 'strict'
    ? true
    : rawSigningMode === 'advisory'
      ? false
      : Boolean(resolvedPublisher);

  const resolvedGenesisEnv = getResolvedGenesisEnv();
  const { apiBaseUrl: resolvedApiBaseUrl, portalUrl: resolvedPortalUrl, tufBaseUrl, pinMismatch } =
    resolveUpdateEndpoints(resolvedGenesisEnv, signedSourceConfig);
  if (pinMismatch) console.error('[electron] Update source disabled due to managed endpoint mismatch');
  const allowLocalHttp = !app.isPackaged || process.env.WORKPAL_ALLOW_LOCAL_HTTP_UPDATES === '1';
  const allowPrivateHttp = Boolean(resolvedGenesisEnv.network?.allow_private_http);
  let customCaFetch = null;
  if (resolvedGenesisEnv.network?.ca_bundle_path) {
    try {
      const caCerts = loadCaCertificatesForNode(resolvedGenesisEnv, fsSync);
      customCaFetch = createCaAwareFetch(caCerts);
    } catch (caErr) {
      console.error('[electron] private CA bundle load failed (fail-closed):', caErr);
      customCaFetch = async () => {
        throw new Error('GENESIS_CA_BUNDLE_INVALID');
      };
    }
  }

  const workpalUpdates = createWorkpalUpdates({
    installDir: workpalInstallDir,
    userDataDir: app.getPath('userData'),
    isOnline: () => (typeof net.isOnline === 'function' ? net.isOnline() : null),
    ...(customCaFetch ? { fetchImpl: customCaFetch } : {}),
    apiBaseUrl: resolvedApiBaseUrl,
    portalUrl: resolvedPortalUrl,
    allowLocalHttp,
    allowPrivateHttp,
    autoUpdateEnabled: resolvedAutoUpdate,
    getAuthToken: async ({ minTtlSeconds = 60 } = {}) => {
      const res = await runWorkpalUpdateHelper(
        ['auth-token', '--min-ttl-seconds', String(minTtlSeconds)],
        { captureStdout: true },
      );
      if (!res || res.ok !== true || !res.stdout) return { ok: false, reason: 'AUTH_UNAVAILABLE' };
      try {
        const line = res.stdout.trim().split(/\r?\n/).filter(Boolean).pop() || '{}';
        return JSON.parse(line);
      } catch {
        return { ok: false, reason: 'AUTH_UNAVAILABLE' };
      }
    },
    verificationConfig: {
      tuf: {
        metadata_dir: path.join(app.getPath('userData'), 'workpal-updates', 'tuf-metadata'),
        metadata_base_url: tufBaseUrl,
        bootstrap_root_path: process.env.WORKPAL_UPDATE_TUF_BOOTSTRAP_ROOT || defaultTufRoot,
      },
      windows: {
        publisher: resolvedPublisher,
        require_signature: requireWindowsSignature,
      },
    },
    packageManagerVerifier: pinMismatch ? undefined : createPackageManagerVerifier(signedSourceConfig, resolvedGenesisEnv),
    directBridge: {
      download: ({ stateDir, attemptId, apiBaseUrl, authToken, onProgress }) => {
        const args = ['download', '--state-dir', stateDir, '--attempt-id', attemptId, '--api-base', apiBaseUrl];
        if (authToken) args.push('--auth-stdin');
        return runWorkpalUpdateHelper(args, {
          stdinJson: authToken ? { auth_token: authToken } : null,
          onProgress,
        });
      },
      install: async ({ stateDir, attemptId, apiBaseUrl, installedBuildNo, authToken, onQuit = false }) => {
        const activePorts = [
          sessionPorts?.gatewayApi,
          sessionPorts?.gatewayInternal,
          sessionPorts?.agentServer,
          sessionPorts?.frontend,
        ]
          .filter(value => Number.isInteger(value) && value > 0)
          .join(',');
        const args = [
          'handoff', '--state-dir', stateDir, '--attempt-id', attemptId, '--api-base', apiBaseUrl,
          '--installed-build-no', String(installedBuildNo), '--parent-pid', String(process.pid),
        ];
        if (!onQuit) {
          args.push('--relaunch-exe', process.execPath);
        }
        if (activePorts) args.push('--ports', activePorts);
        if (authToken) args.push('--auth-stdin');
        const result = await runWorkpalUpdateHelper(args, {
          detached: true,
          stdinJson: authToken ? { auth_token: authToken } : null,
        });
        if (!onQuit && result && result.ok === true) {
          // 交给 detached 助手等待本次正常退出、Worker 停机和端口释放后再复核文件/许可并启动安装器。
          setTimeout(() => requestShutdown(0), 300);
        }
        return result;
      },
      observeHealth: async ({ stateDir, installDir, servicesHealthy, migrationComplete, dataReadable }) => {
        const res = await runWorkpalUpdateHelper(
          [
            'health',
            '--state-dir', stateDir,
            '--install-dir', installDir,
            '--services-healthy', servicesHealthy ? 'true' : 'false',
            '--migration-complete', migrationComplete ? 'true' : 'false',
            '--data-readable', dataReadable ? 'true' : 'false',
          ],
          { captureStdout: true },
        );
        if (!res || res.ok !== true || !res.stdout) return null;
        try {
          const line = res.stdout.trim().split(/\r?\n/).filter(Boolean).pop() || '{}';
          return JSON.parse(line);
        } catch {
          return null;
        }
      },
    },
    openExternal: url => shell.openExternal(url),
  });
  workpalUpdatesInstance = workpalUpdates;
  registerWorkpalUpdatesIpc({ ipcMain, updates: workpalUpdates, getMainWindow: () => mainWindow });
  // 开启错峰后台检查；重启健康自检延后到后端服务实际就绪后触发，避免服务未启动前误判 healthy
  workpalUpdates.startBackgroundPolling();
  registerHandler('desktop:open-market-app', appMarketWindows.open);
  registerHandler('desktop:close-market-app', appMarketWindows.close);
  registerHandler('desktop:set-market-app-viewport', appMarketWindows.setViewport);
  registerHandler('desktop:reload-market-app', appMarketWindows.reload);
  registerHandler('desktop:market-app-resources', appMarketWindows.getResources);
  registerHandler('workbench:open', workbenchViews.open);
  registerHandler('workbench:set-viewport', workbenchViews.setViewport);
  registerHandler('workbench:hide-all', workbenchViews.hideAllEmbedded);
  registerHandler('workbench:capture-thumbnail', workbenchViews.captureThumbnail);
  registerHandler('workbench:navigate', workbenchViews.navigate);
  registerHandler('workbench:go-back', workbenchViews.goBack);
  registerHandler('workbench:go-forward', workbenchViews.goForward);
  registerHandler('workbench:reload', workbenchViews.reload);
  registerHandler('workbench:popout', workbenchViews.popout);
  registerHandler('workbench:dock', workbenchViews.dock);
  registerHandler('workbench:set-always-on-top', workbenchViews.setAlwaysOnTop);
  registerHandler('workbench:open-external', workbenchViews.openExternal);
  registerHandler('workbench:close', workbenchViews.close);
  registerHandler('workbench:clear-session-data', workbenchViews.clearSessionData);
  registerHandler('workbench:list-tabs', workbenchViews.listTabs);
  registerHandler('workbench:register-catalog-apps', workbenchViews.registerCatalogApps);
  registerHandler('workbench:get-cdp-target', workbenchViews.getCdpTargetId);
  registerHandler('workbench:inspect-page', workbenchViews.inspectPage);
  registerHandler('workbench:apply-fill-plan', workbenchViews.applyFillPlan);
  registerHandler('workbench:execute-action', workbenchViews.executePageAction);
  registerHandler('workbench:set-ai-active', workbenchViews.setAiActiveVisual);
  registerHandler('workbench:list-apis', workbenchViews.listCapturedApis);
  registerHandler('workbench:get-api-data', workbenchViews.getCapturedApiData);
  registerHandler('workbench:fetch-paginated-api', workbenchViews.fetchPaginatedApi);
  registerHandler('workbench:acquire-lease', workbenchViews.acquireLease);
  registerHandler('workbench:release-lease', workbenchViews.releaseLease);
  registerHandler('workbench:acquire-multi-lease', workbenchViews.acquireMultiLease);
  registerHandler('workbench:undo-last-fill', workbenchViews.undoLastFill);
  registerHandler('workbench:clear-highlights', workbenchViews.clearHighlights);
  registerHandler('workbench:start-recording', workbenchViews.startRecording);
  registerHandler('workbench:pause-recording', workbenchViews.pauseRecording);
  registerHandler('workbench:stop-recording', workbenchViews.stopRecording);
  registerHandler('workbench:get-recording-status', workbenchViews.getRecordingStatus);
  registerHandler('workbench:pick-target', workbenchViews.pickTargetElement);
  registerHandler('workbench:cancel-pick-target', workbenchViews.cancelPickTarget);
  ipcMain.on('workbench:session-storage-load', (event, origin) => {
    event.returnValue = workbenchViews.handleSessionStorageLoad(event.sender, origin);
  });
  ipcMain.on('workbench:session-storage-save', (event, payload) => {
    event.returnValue = workbenchViews.handleSessionStorageSave(event.sender, payload);
  });
  ipcMain.on('workbench:session-storage-save-async', (event, payload) => {
    workbenchViews.handleSessionStorageSave(event.sender, payload);
  });
  ipcMain.on('desktop:launch-id', event => {
    event.returnValue = LAUNCH_ID;
  });
  ipcMain.on('desktop:is-frontend-only', event => {
    if (mainWindow && !mainWindow.isDestroyed() && event.sender === mainWindow.webContents) {
      event.returnValue = isFrontendOnly && !VITE_DEV_MODE;
    } else {
      event.returnValue = false;
    }
  });
  registerHandler('desktop:minimize-window', () => {
    mainWindow.minimize();
    return true;
  });
  registerHandler('desktop:focus-window', () => {
    if (quitRequested || !mainWindow || mainWindow.isDestroyed()) return false;
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.show();
    if (process.platform === 'darwin') {
      app.focus({ steal: true });
      mainWindow.focus();
    } else if (process.platform === 'win32') {
      const wasAlwaysOnTop = mainWindow.isAlwaysOnTop();
      if (!wasAlwaysOnTop) mainWindow.setAlwaysOnTop(true);
      mainWindow.focus();
      if (!wasAlwaysOnTop) mainWindow.setAlwaysOnTop(false);
    } else {
      mainWindow.focus();
    }
    return true;
  });
  registerHandler('desktop:toggle-fullscreen-window', () => {
    mainWindow.setFullScreen(!mainWindow.isFullScreen());
    return true;
  });
  registerHandler('desktop:close-window', () => {
    requestShutdown();
    return true;
  });
  registerHandler('desktop:get-close-action', () => (
    process.platform === 'win32' ? loadCloseAction() || CLOSE_ACTION_ASK : null
  ));
  registerHandler('desktop:set-close-action', action => (
    process.platform === 'win32' && saveCloseAction(action)
  ));
  registerHandler('desktop:get-auto-launch', () => autoLaunchManager.getState());
  registerHandler('desktop:set-auto-launch', enabled => autoLaunchManager.setEnabled(Boolean(enabled)));
  registerHandler('desktop:open-external-url', async url => {
    const activeEnv = getResolvedGenesisEnv();
    if (activeEnv.network?.private_hub_lock || activeEnv.deployment_mode === 'private') {
      return false;
    }
    const hubBase = (
      process.env.SKILLHUB_OAUTH_BASE_URL
      || activeEnv.endpoints?.hub_base_url
      || process.env.TEAM_SKILLS_HUB_BASE_URL
      || 'https://swarmskills.openjiuwen.com'
    ).replace(/\/$/, '');
    try {
      const target = new URL(String(url));
      const expected = new URL(hubBase);
      const allowedPath = /^\/api\/v1\/auth\/oauth\/(gitcode|github)\/start$/;
      if (target.origin !== expected.origin
          || target.username || target.password
          || !allowedPath.test(target.pathname)) {
        return false;
      }
      await shell.openExternal(target.href);
      return true;
    } catch {
      return false;
    }
  });
  // MCP Apps ui/open-link: any plain http(s) URL, no embedded credentials.
  // Kept separate from the OAuth-only desktop:open-external-url above.
  registerHandler('desktop:open-app-link', async url => {
    try {
      const target = new URL(String(url));
      if (!['http:', 'https:'].includes(target.protocol)
          || !target.hostname || target.username || target.password) {
        return false;
      }
      await shell.openExternal(target.href);
      return true;
    } catch {
      return false;
    }
  });
  // 连接器隐式授权截取：部分远程 MCP（如百度网盘）官方只提供隐式授权——授权成功后
  // 302 到厂商的 login_success 静态页，access_token 放在 URL # 片段里。网页受同源策略
  // 限制读不到跨域跳转目标的 URL，Electron 作为浏览器宿主可以在导航事件层截取。
  //
  // 授权直链不在连接器包里硬编码（百度个人体验密钥 client_id 会不定期变更，固定直链
  // 会失效——见连接器设计文档风险 #1）；包只声明 docPageUrl（厂商文档页）与
  // successUrlPrefix（授权成功页前缀），这里实时抓取文档页 HTML 提取当前授权链接。
  registerHandler('desktop:capture-oauth-token', async options => {
    let docPage, successPrefix, successOrigin;
    try {
      docPage = new URL(String(options?.docPageUrl || ''));
      successPrefix = String(options?.successUrlPrefix || '');
      successOrigin = new URL(successPrefix).origin;
    } catch {
      return null;
    }
    // 校验：仅 https、不带内嵌凭据；成功页前缀必须是该 origin 下的路径。
    if (docPage.protocol !== 'https:' || docPage.username || docPage.password
        || !successPrefix.startsWith(`${successOrigin}/`)) {
      return null;
    }
    if (!mainWindow || mainWindow.isDestroyed()) return null;
    const authorizeUrl = await fetchImplicitAuthorizeUrl(docPage, successOrigin);
    if (!authorizeUrl) return null;
    const title = String(options?.title || '').trim().slice(0, 64);
    return new Promise(resolve => {
      const authWindow = new BrowserWindow({
        parent: mainWindow,
        modal: true,
        width: 480,
        height: 720,
        autoHideMenuBar: true,
        title: title || '授权',
        webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
      });
      let settled = false;
      const finish = result => {
        if (settled) return;
        settled = true;
        resolve(result);
        if (!authWindow.isDestroyed()) authWindow.destroy();
      };
      // 授权流程内禁止弹新窗口；target=_blank 的链接收回本窗内跳转。
      authWindow.webContents.setWindowOpenHandler(({ url }) => {
        if (url.startsWith('https://')) void authWindow.loadURL(url);
        return { action: 'deny' };
      });
      // 返回 true 表示命中成功页且已截取 token，调用方应拦截这次导航。
      const capture = rawUrl => {
        if (typeof rawUrl !== 'string' || !rawUrl.startsWith(successPrefix)) return false;
        let params;
        try {
          params = new URLSearchParams(new URL(rawUrl).hash.replace(/^#/, ''));
        } catch {
          return false;
        }
        const token = params.get('access_token');
        if (!token) return false;
        finish({ accessToken: token });
        return true;
      };
      const { webContents } = authWindow;
      webContents.on('will-redirect', (event, targetUrl) => {
        if (capture(targetUrl)) event.preventDefault();
      });
      webContents.on('will-navigate', (event, targetUrl) => {
        if (capture(targetUrl)) event.preventDefault();
      });
      webContents.on('did-navigate', (_event, targetUrl) => { capture(targetUrl); });
      webContents.on('did-redirect-navigation', (_event, targetUrl) => { capture(targetUrl); });
      authWindow.on('closed', () => finish(null));
      void authWindow.loadURL(authorizeUrl.href);
    });
  });
  registerHandler('desktop:select-project-directory', async () => {
    const result = await dialog.showOpenDialog(mainWindow, {
      properties: ['openDirectory', 'createDirectory'],
    });
    return result.canceled ? null : result.filePaths[0] || null;
  });
  registerHandler('desktop:select-local-files', async (allowMultiple, initialDir) => {
    const startDir = await resolveFilePickerInitialDir(initialDir);
    let result;
    try {
      result = await dialog.showOpenDialog(mainWindow, {
        defaultPath: startDir,
        properties: allowMultiple === false ? ['openFile'] : ['openFile', 'multiSelections'],
        filters: ATTACHMENT_DIALOG_FILTER,
      });
    } catch (error) {
      console.error('[electron] local file picker failed', error);
      return [];
    }
    if (result.canceled || !result.filePaths.length) return [];
    const picks = await describeLocalPaths(result.filePaths);
    if (picks.length) await rememberPickerDir(picks[0].path || result.filePaths[0]);
    return picks;
  });
  registerHandler('desktop:select-local-file-path', async (initialPath, title) => {
    const options = {
      defaultPath: expandHomePath(initialPath) || app.getPath('home'),
      properties: ['openFile'],
    };
    if (typeof title === 'string' && title.trim()) options.title = title.trim();
    if (process.platform === 'win32') {
      options.filters = [
        { name: 'Executable files', extensions: ['exe'] },
        { name: 'All files', extensions: ['*'] },
      ];
    }
    const result = await dialog.showOpenDialog(mainWindow, options);
    if (result.canceled || !result.filePaths.length) return null;
    return path.resolve(result.filePaths[0]);
  });
  registerHandler('desktop:describe-local-files', async paths => {
    const list = typeof paths === 'string' ? [paths]
      : Array.isArray(paths) ? paths.filter(item => typeof item === 'string' && item.trim())
        : [];
    return describeLocalPaths(list);
  });
  const FORBIDDEN_LOCAL_OPEN_EXTENSIONS = new Set([
    '.exe', '.msi', '.bat', '.cmd', '.ps1', '.vbs', '.vbe', '.wsf', '.wsh',
    '.hta', '.scr', '.com', '.pif', '.lnk', '.reg', '.app', '.command', '.sh',
    '.dmg', '.pkg', '.jar',
  ]);
  registerHandler('desktop:detect-local-app', appId => detectLocalApp(appId));
  registerHandler('desktop:open-local-app', appId => openLocalApp(appId));
  registerHandler('desktop:open-local-file', async rawPath => {
    if (typeof rawPath !== 'string' || !rawPath.trim()) {
      return { ok: false, error: 'missing_path' };
    }
    const target = path.resolve(expandHomePath(rawPath) || rawPath.trim());
    if (FORBIDDEN_LOCAL_OPEN_EXTENSIONS.has(path.extname(target).toLowerCase())) {
      return { ok: false, error: 'executable_blocked' };
    }
    try {
      const stat = await fs.stat(target);
      if (!stat.isFile()) return { ok: false, error: 'not_found' };
    } catch {
      return { ok: false, error: 'not_found' };
    }
    const errorMessage = await shell.openPath(target);
    if (errorMessage) return { ok: false, error: errorMessage };
    return { ok: true, path: target };
  });
  registerHandler('desktop:show-item-in-folder', async rawPath => {
    if (typeof rawPath !== 'string' || !rawPath.trim()) {
      return { ok: false, error: 'missing_path' };
    }
    const target = path.resolve(expandHomePath(rawPath) || rawPath.trim());
    try {
      await fs.stat(target);
    } catch {
      return { ok: false, error: 'not_found' };
    }
    shell.showItemInFolder(target);
    return { ok: true, path: target };
  });
  // 切换账号需要清掉华为账号在应用内浏览器里的登录态
  registerHandler('auth:clear-huawei-sign-in', async () => {
    const all = await session.defaultSession.cookies.get({});
    const cookies = all.filter(cookie => /(^|\.)huawei\.com$/i.test(cookie.domain.replace(/^\./, '')));
    let removed = 0;
    for (const cookie of cookies) {
      const host = cookie.domain.replace(/^\./, '');
      const url = `${cookie.secure ? 'https' : 'http'}://${host}${cookie.path || '/'}`;
      try {
        await session.defaultSession.cookies.remove(url, cookie.name);
        removed += 1;
      } catch (error) {
        console.warn('[electron] failed to remove cookie', cookie.name, error);
      }
    }
    console.log('[electron] cleared huawei sign-in cookies', removed);
    return removed;
  });
  registerHandler('desktop:get-clipboard-files', async () => {
    const paths = await clipboardFilePaths();
    return describeLocalPaths(paths);
  });
  registerHandler('desktop:paste-clipboard', () => {
    mainWindow.webContents.paste();
  });
  registerHandler('desktop:write-clipboard-text', (text) => {
    if (typeof text !== 'string' || !text || text.length > 1024 * 1024) {
      return false;
    }
    try {
      clipboard.writeText(text);
      return true;
    } catch (error) {
      console.warn('[electron] clipboard writeText failed', error?.message || error);
      return false;
    }
  });
  registerHandler('desktop:save-data-url', async (dataUrl, filename) => {
    if (typeof dataUrl !== 'string' || !dataUrl.startsWith(PNG_DATA_URL_PREFIX)) {
      return { ok: false, cancelled: false };
    }
    const result = await dialog.showSaveDialog(mainWindow, {
      defaultPath: path.join(app.getPath('downloads'), sanitizeFilename(filename, 'share.png')),
      filters: [{ name: 'PNG Image', extensions: ['png'] }],
    });
    if (result.canceled || !result.filePath) return { ok: false, cancelled: true };
    const bytes = Buffer.from(dataUrl.slice(PNG_DATA_URL_PREFIX.length), 'base64');
    if (!bytes.subarray(0, 8).equals(PNG_SIGNATURE)) {
      return { ok: false, cancelled: false };
    }
    await fs.writeFile(result.filePath, bytes);
    return { ok: true, cancelled: false };
  });
  registerHandler('desktop:begin-blob-save', async (filename, mimeType, totalSize) => {
    let resolved;
    try {
      resolved = resolveBlobExport(filename, mimeType, totalSize);
    } catch (error) {
      console.error('[electron] invalid blob export metadata', error);
      return { ok: false, cancelled: false };
    }
    let targetPath = null;
    try {
      const result = await dialog.showSaveDialog(mainWindow, {
        defaultPath: path.join(app.getPath('downloads'), resolved.safeName),
        filters: [resolved.spec.filter],
      });
      if (!result.canceled && result.filePath) targetPath = result.filePath;
    } catch (error) {
      console.error('[electron] failed to begin blob export', error);
      return { ok: false, cancelled: false };
    }
    if (targetPath === null) return { ok: false, cancelled: true };
    const tempPath = path.join(
      path.dirname(targetPath),
      `.${path.basename(targetPath)}.${randomUUID().replaceAll('-', '')}.part`,
    );
    let handle;
    try {
      handle = await fs.open(tempPath, 'wx');
    } catch (error) {
      console.error('[electron] failed to create blob export transaction', error);
      return { ok: false, cancelled: false };
    }
    const transferId = randomUUID().replaceAll('-', '');
    blobSaveTransfers.set(transferId, {
      expectedSize: totalSize,
      mimeType: resolved.mimeType,
      targetPath,
      tempPath,
      handle,
      bytesWritten: 0,
      signature: Buffer.alloc(0),
    });
    return { ok: true, cancelled: false, transfer_id: transferId };
  });
  registerHandler('desktop:append-blob-save', async (transferId, encodedChunk) => {
    if (typeof transferId !== 'string') return false;
    const transfer = blobSaveTransfers.get(transferId);
    if (!transfer) return false;
    const maxEncodedSize = Math.floor((DESKTOP_BLOB_CHUNK_SIZE + 2) / 3) * 4;
    try {
      if (typeof encodedChunk !== 'string' || !encodedChunk
        || encodedChunk.length > maxEncodedSize
        || encodedChunk.length % 4 !== 0
        || !BASE64_CHUNK_PATTERN.test(encodedChunk)) {
        throw new Error('invalid_blob_chunk');
      }
      const chunk = Buffer.from(encodedChunk, 'base64');
      if (chunk.length === 0 || chunk.length > DESKTOP_BLOB_CHUNK_SIZE) {
        throw new Error('invalid_blob_chunk_size');
      }
      if (transfer.bytesWritten + chunk.length > transfer.expectedSize) {
        throw new Error('blob_size_exceeded');
      }
      const { bytesWritten } = await transfer.handle.write(chunk);
      if (bytesWritten !== chunk.length) throw new Error('incomplete_blob_chunk_write');
      transfer.bytesWritten += bytesWritten;
      if (transfer.signature.length < PNG_SIGNATURE.length) {
        transfer.signature = Buffer.concat([
          transfer.signature,
          chunk.subarray(0, PNG_SIGNATURE.length - transfer.signature.length),
        ]);
      }
      return true;
    } catch (error) {
      console.error('[electron] failed to append blob export', error);
      blobSaveTransfers.delete(transferId);
      await discardBlobSaveTransfer(transfer);
      return false;
    }
  });
  registerHandler('desktop:finish-blob-save', async transferId => {
    if (typeof transferId !== 'string') return { ok: false, cancelled: false };
    const transfer = blobSaveTransfers.get(transferId);
    if (!transfer) return { ok: false, cancelled: false };
    blobSaveTransfers.delete(transferId);
    try {
      if (transfer.bytesWritten !== transfer.expectedSize) throw new Error('blob_size_mismatch');
      if (transfer.mimeType === 'image/png' && !transfer.signature.equals(PNG_SIGNATURE)) {
        throw new Error('invalid_png_signature');
      }
      await transfer.handle.sync();
      await transfer.handle.close();
      await fs.rename(transfer.tempPath, transfer.targetPath);
      console.log(`[electron] blob export saved to: ${transfer.targetPath}`);
      return { ok: true, cancelled: false };
    } catch (error) {
      console.error('[electron] failed to finish blob export', error);
      await discardBlobSaveTransfer(transfer);
      return { ok: false, cancelled: false };
    }
  });
  registerHandler('desktop:abort-blob-save', async transferId => {
    if (typeof transferId !== 'string') return false;
    const transfer = blobSaveTransfers.get(transferId);
    if (!transfer) return false;
    blobSaveTransfers.delete(transferId);
    await discardBlobSaveTransfer(transfer);
    return true;
  });
  registerHandler('desktop:export-share-image', createShareImageExporter({
    BrowserWindow,
    getFrontendUrl: () => currentFrontendUrl,
    getCookies: url => mainWindow.webContents.session.cookies.get({ url }),
    getPreferredDownloadPath,
    showItemInFolder: file => shell.showItemInFolder(file),
    onProgress: progress => {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send('desktop:share-image-export-progress', progress);
      }
    },
  }));
  registerHandler('desktop:download-file', saveDownloadedFile);

  registerHandler('browser:navigate', async (url, sessionId) => {
    const entry = await ensureBrowserView(sessionId);
    if (!entry) return currentBrowserState({ sessionId: normalizeBrowserSessionId(sessionId) });
    await entry.view.webContents.loadURL(normalizeBrowserTarget(url));
    // 地址栏发起导航后把焦点交给页面，免去手动点击才能交互。
    if (entry.visible) entry.view.webContents.focus();
    return currentBrowserState(entry);
  });
  registerHandler('browser:go-back', sessionId => {
    const entry = browserViews.get(normalizeBrowserSessionId(sessionId));
    if (entry?.view) {
      webContentsGoBack(entry.view.webContents);
    }
    return currentBrowserState(entry);
  });
  registerHandler('browser:go-forward', sessionId => {
    const entry = browserViews.get(normalizeBrowserSessionId(sessionId));
    if (entry?.view) {
      webContentsGoForward(entry.view.webContents);
    }
    return currentBrowserState(entry);
  });
  registerHandler('browser:reload', sessionId => {
    const entry = browserViews.get(normalizeBrowserSessionId(sessionId));
    if (entry?.view) entry.view.webContents.reload();
    return currentBrowserState(entry);
  });
  registerHandler('browser:stop', sessionId => {
    const entry = browserViews.get(normalizeBrowserSessionId(sessionId));
    if (entry?.view) entry.view.webContents.stop();
    return currentBrowserState(entry);
  });
  registerHandler('browser:get-state', sessionId => {
    const entry = browserViews.get(normalizeBrowserSessionId(sessionId));
    return currentBrowserState(entry);
  });
  registerHandler('browser:list-panels', sessionId => {
    const sid = normalizeBrowserSessionId(sessionId);
    return allBrowserPanels().filter(entry => entry.sessionId === sid);
  });
  registerHandler('browser:set-visible', (visible, sessionId, focus) => {
    return setBrowserPaneVisible(sessionId, Boolean(visible), focus !== false);
  });
  registerHandler('browser:set-headless', setBrowserHeadless);
  registerHandler('browser:set-bounds', (bounds, sessionId) => {
    lastBrowserBounds = bounds;
    const entry = browserViews.get(normalizeBrowserSessionId(sessionId));
    return applyBrowserBounds(entry, bounds);
  });
  // Shared-browser-partition download tracking: will-download is bound to the
  // session (not a single view), so all browser panels share one history —
  // the data source of the Chrome-style download bubble.
  const browserDownloadService = createBrowserDownloadService({
    openPath: target => shell.openPath(target),
    getDownloadsPath: () => app.getPath('downloads'),
    // 系统文件类型图标（与资源管理器一致）：按扩展名解析后转 data URL 下发。
    getFileIcon: async filePath => {
      const icon = await app.getFileIcon(filePath, { size: 'large' });
      return icon.toDataURL();
    },
    showInFolder: filePath => shell.showItemInFolder(filePath),
    // 已完成下载的文件存在性检查（Chrome 式"已删除"标记）；文件被移动/删除后
    // 列表实时打标，打开与定位动作直接拒绝。
    pathExists: filePath => fsSync.existsSync(filePath),
    // 下载历史跨重启保留：启动时恢复，变更后防抖落盘，退出前冲刷。
    storage: { load: loadStoredDownloads, save: persistDownloadsRecords },
  });
  // Only the download bubble consumes the list (DownloadPanel subscribes via
  // onDownloadsChanged); the main window renderer has no subscriber, so it is
  // not pushed — the payload carries icon data URLs and streams at notify
  // cadence during active downloads.
  const pushDownloads = downloads => {
    const webContents = downloadBubble?.getWebContents();
    if (webContents && !webContents.isDestroyed()) {
      webContents.send('browser:downloads-changed', downloads);
    }
  };
  browserDownloadService.attach(session.fromPartition(SHARED_BROWSER_PARTITION), pushDownloads);
  const workbenchSession = session.fromPartition(WORKBENCH_PARTITION);
  workbenchViews.ensureSessionPersistence();
  browserDownloadService.attach(workbenchSession, pushDownloads);
  if (!workbenchSession.__genesisWorkbenchDownloadNotifierAttached) {
    workbenchSession.__genesisWorkbenchDownloadNotifierAttached = true;
    workbenchSession.on('will-download', (_event, item, contents) => {
      workbenchViews.recordDownload(contents, item);
      item.once('done', (_doneEvent, state) => {
        if (state !== 'completed') return;
        const savePath = typeof item.getSavePath === 'function' ? item.getSavePath() : '';
        if (!savePath) return;
        const payload = {
          filename: typeof item.getFilename === 'function' ? item.getFilename() : path.basename(savePath),
          path: savePath,
          url: typeof item.getURL === 'function' ? item.getURL() : '',
          totalBytes: typeof item.getTotalBytes === 'function' ? item.getTotalBytes() : 0,
          completedAt: Date.now(),
        };
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.webContents.send('workbench:download-completed', payload);
        }
      });
    });
  }
  registerHandler('browser:list-downloads', () => browserDownloadService.list({ freshPresence: true }));
  registerHandler('browser:download-action', (downloadId, requestedAction) =>
    browserDownloadService.action(downloadId, requestedAction));
  registerHandler('browser:open-download', downloadId => browserDownloadService.openDownload(downloadId));
  registerHandler('browser:show-download-in-folder', downloadId => browserDownloadService.revealInFolder(downloadId));
  registerHandler('browser:remove-download', downloadId => browserDownloadService.remove(downloadId));
  registerHandler('browser:open-downloads-folder', () => browserDownloadService.openFolder());
  // Chrome 式下载气泡：原生子视图悬浮在浏览器内容之上，浏览器页面无需隐藏。
  downloadBubble = createDownloadBubbleController({
    WebContentsView,
    preloadPath: path.join(__dirname, 'preload.cjs'),
    getWindow: () => mainWindow,
    getFrontendOrigin: () => currentFrontendUrl,
    getDesktopLockToken: () => (VITE_DEV_MODE ? '' : desktopLockToken),
    getZoomFactor: () => mainWindow?.webContents.getZoomFactor() ?? 1,
    getContentBounds: () => (mainWindow && !mainWindow.isDestroyed() ? mainWindow.getContentBounds() : { x: 0, y: 0, width: 0, height: 0 }),
    onVisibilityChanged: visible => {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send('browser:download-bubble-changed', visible);
      }
    },
  });
  registerHandler('browser:show-download-bubble', anchorRect => {
    downloadBubble.show(anchorRect);
    // The bubble view is reused across toggles (navigated only once), so its
    // panel does not remount on reopen. Push a fresh list so records changed
    // while hidden — e.g. a completed file deleted in Explorer showing Chrome's
    // "已删除" marker — appear immediately on reopen.
    pushDownloads(browserDownloadService.list({ freshPresence: true }));
  });
  registerHandler('browser:hide-download-bubble', () => {
    downloadBubble.hide();
    return true;
  });
}

async function createMainWindow() {
  const initialArea = process.platform === 'darwin' ? screen.getPrimaryDisplay().workAreaSize : { width: 1600, height: 1000 };
  mainWindow = new BrowserWindow({
    title: '启元AI WorkPal',
    width: Math.min(1600, initialArea.width),
    height: Math.min(1000, initialArea.height),
    enableLargerThanScreen: true,
    minWidth: 1100,
    minHeight: 720,
    backgroundColor: '#f7fafe',
    show: false,
    autoHideMenuBar: true,
    icon: resolveIconPath(),
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      backgroundThrottling: false,
    },
  });
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    try {
      const target = new URL(String(url || ''));
      if (['http:', 'https:'].includes(target.protocol)
          && target.hostname
          && !target.username
          && !target.password) {
        void shell.openExternal(target.href);
      }
    } catch {
      // Ignore malformed popup URLs from renderer.
    }
    return { action: 'deny' };
  });
  const startSilent = shouldStartSilentlyInTray();
  mainWindow.once('ready-to-show', () => {
    if (!quitRequested && !startSilent) mainWindow.show();
  });
  applicationPresentation = createApplicationPresentation({
    BrowserWindow, ipcMain, screen, getMainWindow: () => mainWindow,
    preload: path.join(__dirname, 'presentation_preload.cjs'),
  });
  mainWindow.webContents.on('did-start-navigation', (_event, _url, isInPlace, isMainFrame) => {
    if (isMainFrame && !isInPlace) applicationPresentation?.close('workspace_navigation');
  });
  mainWindow.webContents.on('render-process-gone', () => applicationPresentation?.close('workspace_renderer_gone'));
  registerMediaDevicePermissions({ window: mainWindow, app, dialog, getFrontendUrl: () => currentFrontendUrl });
  registerDisplayMediaHandler({
    session: mainWindow.webContents.session,
    desktopCapturer,
    BrowserWindow,
    getParentWindow: () => (mainWindow && !mainWindow.isDestroyed() ? mainWindow : null),
    getFrontendUrl: () => currentFrontendUrl,
  });
  mainWindow.on('close', event => {
    if (process.platform === 'darwin') {
      if (shuttingDown) return;
      event.preventDefault();
      mainWindow.hide();
      return;
    }
    if (process.platform === 'win32' && !quitRequested) {
      event.preventDefault();
      if (closePromptPromise === null) {
        closePromptPromise = handleMainWindowCloseRequest()
          .catch(error => console.error('[electron] close behavior failed', error))
          .finally(() => { closePromptPromise = null; });
      }
    }
  });
  mainWindow.webContents.on('zoom-changed', () => {
    setTimeout(emitLayoutInvalidated, 0);
  });
  mainWindow.on('closed', () => {
    applicationPresentation?.dispose();
    applicationPresentation = null;
    // 主窗口关闭即应用退出(单窗口):显式回收下载气泡视图,避免依赖退出兜底。
    downloadBubble?.destroy();
    mainWindow = null;
  });
  mainWindow.webContents.on('before-input-event', (event, input) => {
    if (input.key === 'F12' && input.type === 'keyDown' && (!app.isPackaged || isTestBuild)) {
      mainWindow?.webContents.toggleDevTools();
      event.preventDefault();
    }
    if (input.key === 'r' && (input.control || input.meta) && input.type === 'keyDown') {
      mainWindow?.webContents.reload();
      event.preventDefault();
    }
  });
  registerIpcHandlers();
  try {
    globalShortcut.unregister('Alt+Space');
    globalShortcut.register('Alt+Space', () => {
      if (!mainWindow || mainWindow.isDestroyed()) return;
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.show();
      mainWindow.focus();
      if (process.platform === 'darwin') app.focus({ steal: true });
      mainWindow.webContents.send('workbench:quick-launcher-toggle');
    });
  } catch (error) {
    console.warn('[electron] failed to register Alt+Space quick launcher shortcut:', error?.message || error);
  }

  // TEMP-MEASURE (remove after timing test)
  mainWindow.webContents.on('dom-ready', () => console.log('[electron][measure] dom-ready:', mainWindow.webContents.getURL()));
  mainWindow.webContents.on('did-finish-load', () => console.log('[electron][measure] did-finish-load:', mainWindow.webContents.getURL()));
  // END TEMP-MEASURE

  let navigated = false;
  const onWebReady = earlyUrl => {
    // Early navigation: the web static server answering is enough to show the
    // frontend skeleton; API/WS are reconnected by the frontend once the
    // gateway is up (same contract as the Python desktop on_web_ready).
    navigated = true;
    // currentFrontendUrl 是 download-file 的相对 URL 解析基址, 保持不含 token。
    currentFrontendUrl = new URL(earlyUrl).origin;
    console.log('[electron] early loading frontend:', currentFrontendUrl);
    void mainWindow
      .loadURL(earlyUrl)
      .then(() => {
        if (quitRequested || startSilent) return;
        mainWindow.show();
        mainWindow.focus();
        if (process.platform === 'darwin') app.focus({ steal: true });
      })
      .catch(error => console.error('[electron] early frontend load failed', error));
  };

  let webStartup = null;
  if (isFrontendOnly) {
    await mainWindow.loadURL(loadingHtml());
    console.log('[electron] loading screen shown');
  } else {
    // The loading page is transitional only: do not block on its first paint.
    // The frozen web service is the longest pole of first paint and does not
    // consume the CDP target env, so spawn it before the sideview bring-up —
    // its multi-second Python boot then overlaps renderer/CDP initialization.
    void mainWindow.loadURL(loadingHtml()).catch(error => {
      console.error('[electron] loading page load failed', error);
    });
    console.log('[electron] starting web service...');
    // 对齐 desktop_app.start_services: 任何子进程 spawn 前先做 per-workspace
    // Gateway 单例预检, 冲突时完全不占用端口组(两个 Gateway = 两套
    // CronScheduler = cron 重复执行)。
    await preflightGatewaySingleton();
    if (shuttingDown) return;
    webStartup = await startWebService(onWebReady);
  }

  await initializeBrowserCdp();
  if (shuttingDown) return;
  if (hasCdp) {
    console.log('[electron] starting browser target resolver...');
    browserTargetResolver = await startBrowserTargetResolver();
    console.log('[electron] browser target resolver ready', {
      endpoint: `http://${BACKEND_HOST}:${browserTargetResolver.port}`,
    });
    // 发布发现文件（dev / 完整包 / FrontendOnly 一致）：外部后端据此绑定壳内浏览器。
    startBrowserEndpointsPublisher();
  } else {
    console.log('[electron] CDP unavailable or unverified; browser sideview disabled');
  }

  if (isFrontendOnly) {
    console.log('[electron] FrontendOnly mode: loading local dist, connecting to local backend at 127.0.0.1:19000');
    const frontendUrl = frontendOnlyUrl();
    currentFrontendUrl = frontendUrl;
    console.log('[electron] loading frontend:', frontendUrl);
    await mainWindow.loadURL(frontendUrl);
    if (quitRequested || startSilent) return;
    mainWindow.show();
    mainWindow.focus();
    if (process.platform === 'darwin') app.focus({ steal: true });
    return;
  }

  console.log('[electron] starting backend services...');
  await startBackendServices(webStartup);
  if (shuttingDown) return;
  // 后端服务真正就绪后再执行启动健康核验，收敛 handed_off/checking_health/uncertain 尝试
  void workpalUpdatesInstance?.observeStartupHealth?.({
    servicesHealthy: true,
    migrationComplete: true,
    dataReadable: true,
  });
  const frontendBase = `http://${FRONTEND_HOST}:${webStartup.ports.frontend}`;
  currentFrontendUrl = frontendBase;
  if (!navigated) {
    const entryUrl = VITE_DEV_MODE ? frontendBase : desktopEntryUrl(frontendBase);
    console.log('[electron] loading frontend:', frontendBase);
    await mainWindow.loadURL(entryUrl);
    if (quitRequested || startSilent) return;
    mainWindow.show();
    mainWindow.focus();
    if (process.platform === 'darwin') app.focus({ steal: true });
  }
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (quitRequested) return;
    if (!mainWindow) return;
    if (applicationPresentation?.restore()) return;
    if (process.platform === 'win32') {
      showAndMaximizeMainWindow();
      return;
    }
    if (mainWindow.isMinimized()) mainWindow.restore();
    if (process.platform === 'darwin' || process.platform === 'linux') mainWindow.show();
    mainWindow.focus();
  });

  app.whenReady().then(async () => {
    // 共享浏览器 partition 的 permission handler 在 ensureBrowserView 内按需注册。
    // 先读回上次运行保存的会话页面 URL（重启还原），再进入启动流程。
    Menu.setApplicationMenu(null);
    try {
      autoLaunchManager.reconcileOnStartup();
    } catch (error) {
      console.error('[electron] failed to reconcile auto-launch on startup', error);
    }
    loadSessionLastUrls();
    if (VITE_DEV_MODE) {
      await session.defaultSession.clearCache();
      await session.defaultSession.clearStorageData({ storages: ['serviceworkers'] });
    }
    try {
      await createMainWindow();
    } catch (error) {
      if (shuttingDown) return;
      void workpalUpdatesInstance?.observeStartupHealth?.({
        servicesHealthy: false,
        migrationComplete: false,
        dataReadable: false,
      });
      await showStartupFailure(error);
    }
  });
}

for (const [signal, exitCode] of [
  ['SIGINT', 130],
  ['SIGTERM', 143],
]) {
  process.on(signal, () => requestShutdown(exitCode));
}
process.on('message', message => {
  if (message?.type === 'jiuwenswarm:shutdown') {
    requestShutdown(Number(message.exitCode) || 0);
  }
});

app.on('before-quit', event => {
  quitRequested = true;
  try {
    workpalUpdatesInstance?.stopBackgroundPolling?.();
  } catch {}
  try {
    applicationPresentation?.close('shutdown', false);
  } catch (error) {
    console.error('[electron] failed to close application presentation before shutdown', error);
  }
  if (shutdownComplete) return;
  event.preventDefault();
  if (finalShutdownPromise) return;
  // Hide before stopping services so intentional disconnects are never shown.
  try {
    if (mainWindow && !mainWindow.isDestroyed()) mainWindow.hide();
  } catch (error) {
    console.error('[electron] failed to hide main window before shutdown', error);
  }
  destroyTray();
  // 冲刷待写的会话页面 URL（取消防抖定时器），保证重启还原不丢最后一次导航。
  saveSessionLastUrls();
  // 冲刷下载历史，保证重启后下载记录完整。
  saveStoredDownloads();
  // Flush Workbench & shared browser cookie/storage stores before app.exit() terminates Chromium.
  const flushDesktopSessionStores = () => Promise.race([
    Promise.allSettled([
      workbenchViews.flushSessionPersistence(),
      (async () => {
        const sharedSession = session.fromPartition(SHARED_BROWSER_PARTITION);
        if (sharedSession?.cookies && typeof sharedSession.cookies.flushStore === 'function') {
          await sharedSession.cookies.flushStore();
        }
        if (sharedSession && typeof sharedSession.flushStorageData === 'function') {
          sharedSession.flushStorageData();
        }
      })(),
    ]),
    new Promise(resolve => setTimeout(resolve, 2000)),
  ]);
  finalShutdownPromise = recordShutdownOutcome(
    updateShutdownReceipt,
    async () => {
      // 顺序优先在停止子服务前交接已预约的「退出时安装」（限时 5s，不阻塞退出）
      if (workpalUpdatesInstance?.tryInstallOnQuit) {
        await workpalUpdatesInstance.tryInstallOnQuit({ timeoutMs: 5000 }).catch(() => ({ attempted: false, ok: false }));
      }
      await Promise.all([abortAllBlobSaves(), flushDesktopSessionStores(), stopServices()]);
    },
  )
    .catch(error => {
      requestedExitCode = Math.max(1, requestedExitCode);
      console.error('[electron] final shutdown incomplete; update is blocked', error);
    }).finally(() => {
      shutdownComplete = true;
      destroyTray();
      app.exit(requestedExitCode);
    });
});
app.on('activate', () => {
  if (quitRequested) return;
  if (!mainWindow || mainWindow.isDestroyed()) return;
  if (applicationPresentation?.restore()) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
});
app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit();
});
app.on('will-quit', () => {
  try { globalShortcut.unregisterAll(); } catch { /* ignore */ }
  stopBrowserEndpointsPublisher();
  destroyTray();
});
process.once('exit', forceStopServices);
