import { spawn, type ChildProcess } from 'node:child_process';
import http from 'node:http';
import type { Plugin } from 'vite';

const DEV_AUTH_PORT = Number(process.env.GENESIS_AUTH_DEV_PORT || '19199');
const AUTH_PREFIX = '/api/genesis/auth';
const BRIDGED_PREFIXES = [
  '/api/genesis/auth',
  '/api/genesis/governance',
  '/api/genesis/models',
  '/api/genesis/model-proxy',
  '/api/genesis/skills',
  '/api/genesis/workbench',
  '/api/genesis/automation',
  '/api/genesis/channels',
  '/api/genesis/office',
];

function waitForPort(port: number, timeoutMs = 8000): Promise<boolean> {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve) => {
    const attempt = () => {
      const req = http.get({ host: '127.0.0.1', port, path: `${AUTH_PREFIX}/status` }, (res) => {
        res.resume();
        resolve(true);
      });
      req.on('error', () => {
        if (Date.now() >= deadline) {
          resolve(false);
          return;
        }
        setTimeout(attempt, 200);
      });
    };
    attempt();
  });
}

export function genesisAuthDevPlugin(repoRoot: string): Plugin {
  let child: ChildProcess | null = null;
  let readyPromise: Promise<boolean> | null = null;

  const ensureServer = (): Promise<boolean> => {
    if (readyPromise) return readyPromise;
    readyPromise = (async () => {
      const alreadyUp = await waitForPort(DEV_AUTH_PORT, 400);
      if (alreadyUp) return true;

      if (!child || child.killed) {
        child = spawn(
          'uv',
          ['run', 'python', '-m', 'jiuwenswarm.genesis_auth.dev_server', '--port', String(DEV_AUTH_PORT)],
          {
            cwd: repoRoot,
            env: { ...process.env, PYTHONUNBUFFERED: '1' },
            stdio: 'ignore',
          },
        );
        child.on('exit', () => {
          child = null;
          readyPromise = null;
        });
      }
      const ready = await waitForPort(DEV_AUTH_PORT, 25000);
      if (!ready) {
        // Never cache a failed readiness check forever: the child may finish booting right after timeout.
        readyPromise = null;
      }
      return ready;
    })();
    return readyPromise;
  };

  return {
    name: 'genesis-auth-dev-bridge',
    configureServer(server) {
      void ensureServer();
      server.httpServer?.once('close', () => {
        if (child && !child.killed) {
          child.kill();
          child = null;
        }
      });

      server.middlewares.use((req, res, next) => {
        const rawUrl = req.url || '';
        if (!BRIDGED_PREFIXES.some((prefix) => rawUrl.startsWith(prefix))) {
          next();
          return;
        }
        const workbenchRuntime = rawUrl.startsWith('/api/genesis/workbench/runtime/');
        if (workbenchRuntime && !['127.0.0.1', '::1', '::ffff:127.0.0.1'].includes(req.socket.remoteAddress ?? '')) {
          res.statusCode = 403;
          res.setHeader('content-type', 'application/json; charset=utf-8');
          res.end(JSON.stringify({ detail: 'WORKBENCH_LOCAL_ONLY' }));
          return;
        }

        void ensureServer().then((ok) => {
          if (!ok) {
            res.statusCode = 503;
            res.setHeader('content-type', 'application/json; charset=utf-8');
            res.end(
              JSON.stringify({
                error: {
                  code: 'AUTH_BRIDGE_UNAVAILABLE',
                  message: '本地启元认证桥接服务未就绪',
                  hint: '请稍后重试，或确认 Python 运行环境（uv）可用。',
                  recoverable: true,
                },
              }),
            );
            return;
          }

          const forwardedHost = req.headers.host || '127.0.0.1:5173';
          const proxyHeaders: http.OutgoingHttpHeaders = {
            ...req.headers,
            connection: 'close',
            host: workbenchRuntime ? forwardedHost : `127.0.0.1:${DEV_AUTH_PORT}`,
            'x-forwarded-host': forwardedHost,
            'x-forwarded-proto': 'http',
          };
          const proxyReq = http.request(
            {
              host: '127.0.0.1',
              port: DEV_AUTH_PORT,
              agent: false,
              method: req.method,
              path: rawUrl,
              headers: proxyHeaders,
            },
            (proxyRes) => {
              res.statusCode = proxyRes.statusCode || 502;
              for (const [k, v] of Object.entries(proxyRes.headers)) {
                if (v !== undefined) res.setHeader(k, v);
              }
              proxyRes.pipe(res);
            },
          );
          const automationRefine = rawUrl.startsWith('/api/genesis/automation/');
          if (automationRefine) {
            proxyReq.setTimeout(360_000);
          }
          // Always abort the upstream local bridge request when the browser cancels or times out
          // so aborted requests never linger and tie up backend threads.
          let clientAborted = false;
          res.once('close', () => {
            if (!res.writableEnded) {
              clientAborted = true;
              proxyReq.destroy();
            }
          });

          proxyReq.on('error', (err) => {
            if (clientAborted) return;
            readyPromise = null;
            if (!res.headersSent) {
              res.statusCode = 502;
              res.setHeader('content-type', 'application/json; charset=utf-8');
              res.end(
                JSON.stringify({
                  error: {
                    code: 'AUTH_PROXY_ERROR',
                    message: '无法连接本地启元认证桥接服务',
                    hint: '请重启开发服务后重试。',
                    detail: err.message,
                    recoverable: true,
                  },
                }),
              );
            }
          });

          const methodUpper = (req.method || 'GET').toUpperCase();
          const hasRequestBody = Boolean(
            req.headers['content-length'] && req.headers['content-length'] !== '0',
          ) || Boolean(req.headers['transfer-encoding']);
          if (!hasRequestBody && (methodUpper === 'GET' || methodUpper === 'HEAD' || methodUpper === 'DELETE')) {
            proxyReq.end();
          } else {
            req.pipe(proxyReq);
          }
        });
      });
    },
  };
}
