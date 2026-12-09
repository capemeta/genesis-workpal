import type {
  BindChannelProjectResponse,
  ChannelSessionsListResponse,
  ChannelSessionStatusResponse,
} from './types';

const API_BASE = '/api/genesis/channels';

export class ChannelSessionsApiError extends Error {
  readonly code: string;
  readonly status: number;

  constructor(message: string, code: string, status: number) {
    super(message);
    this.name = 'ChannelSessionsApiError';
    this.code = code;
    this.status = status;
  }
}

async function parseResponse<T>(response: Response): Promise<T> {
  let payload: Record<string, unknown> = {};
  try {
    const parsed = await response.json();
    if (parsed && typeof parsed === 'object') {
      payload = parsed as Record<string, unknown>;
    }
  } catch {
    payload = {};
  }
  if (!response.ok) {
    const code = typeof payload.code === 'string' ? payload.code : 'HTTP_ERROR';
    const message = typeof payload.error === 'string' && payload.error.trim()
      ? payload.error.trim()
      : `Request failed (${response.status})`;
    throw new ChannelSessionsApiError(message, code, response.status);
  }
  return payload as T;
}

export async function fetchChannelSessions(params: {
  channel?: string;
  projectId?: string;
  includePinned?: boolean;
  limit?: number;
  offset?: number;
} = {}): Promise<ChannelSessionsListResponse> {
  const query = new URLSearchParams();
  if (params.channel && params.channel !== 'all') {
    query.set('channel', params.channel);
  }
  if (params.projectId) {
    query.set('project_id', params.projectId);
  }
  if (params.includePinned) {
    query.set('include_pinned', 'true');
  }
  if (typeof params.limit === 'number') {
    query.set('limit', String(params.limit));
  }
  if (typeof params.offset === 'number') {
    query.set('offset', String(params.offset));
  }
  const qs = query.toString();
  const response = await fetch(`${API_BASE}/sessions${qs ? `?${qs}` : ''}`, {
    method: 'GET',
    credentials: 'same-origin',
    headers: { Accept: 'application/json' },
  });
  return parseResponse<ChannelSessionsListResponse>(response);
}

export async function fetchChannelSessionStatus(
  sessionId: string,
): Promise<ChannelSessionStatusResponse | null> {
  const encodedId = encodeURIComponent(sessionId);
  const response = await fetch(`${API_BASE}/sessions/${encodedId}`, {
    method: 'GET',
    credentials: 'same-origin',
    headers: { Accept: 'application/json' },
  });
  if (response.ok) {
    return parseResponse<ChannelSessionStatusResponse>(response);
  }
  // Fallback when running against an older backend process that only serves /sessions.
  if (response.status === 404) {
    let code = '';
    let error = '';
    try {
      const body = (await response.json()) as Record<string, unknown>;
      code = typeof body.code === 'string' ? body.code : '';
      error = typeof body.error === 'string' ? body.error : '';
    } catch {
      code = '';
      error = '';
    }
    if (code === 'NOT_FOUND' && error === 'not_found') {
      const listed = await fetchChannelSessions({ includePinned: true, limit: 200 });
      const matched = listed.sessions.find((item) => item.session_id === sessionId);
      return matched ? { session: matched, history_size: null } : null;
    }
    return null;
  }
  return parseResponse<ChannelSessionStatusResponse>(response);
}

export async function bindChannelSessionProjectApi(
  sessionId: string,
  projectId: string | null,
): Promise<BindChannelProjectResponse> {
  const encodedId = encodeURIComponent(sessionId);
  const response = await fetch(`${API_BASE}/sessions/${encodedId}/project`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify({ project_id: projectId || 'default' }),
  });
  return parseResponse<BindChannelProjectResponse>(response);
}
