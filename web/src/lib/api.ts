// Client HTTP mince (E77) : le front n'a aucune règle métier, il appelle /admin/api/v1 et affiche ce
// qu'elle renvoie. Écritures : JSON + en-tête X-CSRF-Token (jeton de la session).
export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: unknown,
  ) {
    super(message);
  }
}

export const API = '/admin/api/v1';
let csrf = '';
export const setCsrf = (value: string) => {
  csrf = value;
};

export async function api<T = unknown>(
  path: string,
  init: { method?: string; body?: unknown; csrf?: string } = {},
): Promise<T> {
  const method = init.method ?? 'GET';
  const write = method !== 'GET';
  const res = await fetch(API + path, {
    method,
    credentials: 'same-origin',
    headers: write ? { 'content-type': 'application/json', 'x-csrf-token': init.csrf ?? csrf } : undefined,
    body: write ? JSON.stringify(init.body ?? {}) : undefined,
  });
  if (res.status === 401 && !path.startsWith('/auth/')) {
    window.dispatchEvent(new Event('kura:unauthenticated'));
  }
  const text = await res.text();
  let data: any = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  if (!res.ok) {
    throw new ApiError(
      res.status,
      data?.code ?? 'ERROR',
      data?.message ?? (text || res.statusText),
      data?.details,
    );
  }
  return data as T;
}

export const get = <T>(path: string) => api<T>(path);
export const post = <T>(path: string, body?: unknown) => api<T>(path, { method: 'POST', body });
export const put = <T>(path: string, body: unknown) => api<T>(path, { method: 'PUT', body });
export const patch = <T>(path: string, body: unknown) => api<T>(path, { method: 'PATCH', body });
export const del = <T>(path: string) => api<T>(path, { method: 'DELETE' });

/** Paramètres de requête sans les valeurs vides. */
export function qs(params: Record<string, string | number | undefined | null>): string {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params))
    if (v !== undefined && v !== null && v !== '') u.set(k, String(v));
  const s = u.toString();
  return s ? `?${s}` : '';
}
