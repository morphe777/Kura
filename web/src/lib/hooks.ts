import { useQuery } from '@tanstack/react-query';
import { get } from './api.ts';

export interface Meta {
  version: string;
  commit: string | null;
  tz: string | null;
  help: Record<string, string>;
  levels: { level: number; label: string; tone: string }[];
  level_label: Record<string, string>;
  level_tone: Record<string, string>;
  rights: string[];
  right_label: Record<string, string>;
  right_short: Record<string, string>;
  cap_label: Record<string, string>;
  unclassified: string;
  description_max: number;
  weekdays: string[];
  tones: Record<string, string>;
  alert_tones: Record<string, string>;
  page_sizes: number[];
  audit_statuses: string[];
  audit_kinds: string[];
  token_actions: Record<string, { label: string; detail: string }>;
  periods: { key: string; label: string }[];
}

export interface SessionState {
  authenticated: boolean;
  stage: 'none' | 'totp' | 'ok';
  csrf?: string;
  login_csrf: string;
  no_password: boolean;
}

/** Pied de page (E78) : version et commit servis maintenant, état du scan de l'index. */
export interface Status {
  version: string;
  commit: string | null;
  /** Pastilles de la navigation (E101). */
  nav: { unclassified: number; conflicts: number };
  index: {
    state: 'ok' | 'ko' | 'pending';
    notes: number;
    last_scan: string | null;
    interval_s: number;
    missing: number;
    late: boolean;
  };
}

export interface Category {
  name: string;
  label: string;
  description: string;
  level: number;
  replaced_by: string | null;
  ai_hidden: boolean;
}

export interface Role {
  id: number;
  name: string;
  description: string;
  caps: string[];
  grants: [string, string][];
  tokens: string[];
}

/** Référentiel du serveur (textes d'aide, libellés, version) : chargé une fois par session. */
export const useMeta = () =>
  useQuery({ queryKey: ['meta'], queryFn: () => get<Meta>('/meta'), staleTime: Infinity });

/** Relu au changement de page et au retour sur l'onglet, jamais en boucle : une info, pas un moniteur. */
export const useStatus = () =>
  useQuery({
    queryKey: ['status'],
    queryFn: () => get<Status>('/status'),
    staleTime: 0,
    refetchOnWindowFocus: 'always',
  });

export const useCategories = () =>
  useQuery({
    queryKey: ['categories'],
    queryFn: () =>
      get<{ categories: Category[]; usage: Record<string, Record<string, number>> }>('/categories'),
  });

export const useRoles = () =>
  useQuery({ queryKey: ['roles'], queryFn: () => get<{ roles: Role[] }>('/roles') });

/** Droits d'un rôle sur une catégorie (clé en minuscules ou _unclassified), dans l'ordre des droits. */
export function rightsOf(role: Role, key: string, rights: string[]): string[] {
  return rights.filter((r) => role.grants.some(([k, x]) => k === key && x === r));
}
