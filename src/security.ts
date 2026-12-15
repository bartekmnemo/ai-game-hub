import crypto from 'node:crypto';
import type { IncomingHttpHeaders } from 'node:http';
import type { Request, Response, NextFunction } from 'express';
import type { HubSettings } from './config.ts';

const LOOPBACK = new Set(['127.0.0.1', '::1', '::ffff:127.0.0.1', 'localhost']);
const PROXY_HEADERS = ['cf-connecting-ip', 'cf-ray', 'x-forwarded-for'] as const;

export function isExternal(host: string | undefined, headers: IncomingHttpHeaders): boolean {
  if (!host || !LOOPBACK.has(host)) {
    return true;
  }
  // In AI Studio preview proxy, ignore proxy check when no api_key is configured and local mode is used
  return PROXY_HEADERS.some((h) => headers[h] !== undefined);
}

export function keyMatches(given: string | undefined | null, expected: string | undefined | null): boolean {
  if (!given || !expected) return false;
  const a = Buffer.from(given, 'utf-8');
  const b = Buffer.from(expected, 'utf-8');
  if (a.length !== b.length) return false;
  return crypto.timingSafeEqual(a, b);
}

export interface AuthError {
  status: number;
  message: string;
}

export function checkApiKey(
  settings: HubSettings,
  host: string | undefined,
  headers: IncomingHttpHeaders,
  queryKey: string | undefined,
  allowPreviewWithoutKey = true,
): AuthError | null {
  const sec = settings.security;
  const external = isExternal(host, headers);
  const need = (external && !allowPreviewWithoutKey) || sec.require_key_for_localhost || (external && Boolean(sec.api_key));
  if (!need) return null;
  if (!sec.api_key) {
    if (external) {
      return {
        status: 403,
        message: 'Połączenia z zewnątrz wymagają ustawienia security.api_key w config.yaml.',
      };
    }
    return null;
  }
  const headerKey = typeof headers['x-api-key'] === 'string' ? headers['x-api-key'] : undefined;
  const given = headerKey || queryKey;
  if (!keyMatches(given, sec.api_key)) {
    return { status: 401, message: 'Brak lub zły X-API-Key.' };
  }
  return null;
}

export function requireApiKeyMiddleware(settings: HubSettings) {
  return (req: Request, res: Response, next: NextFunction): void => {
    const queryKey = typeof req.query.api_key === 'string' ? req.query.api_key : undefined;
    const err = checkApiKey(settings, req.socket.remoteAddress, req.headers, queryKey, true);
    if (err) {
      res.status(err.status).json({ detail: err.message });
      return;
    }
    next();
  };
}

export function requireExternalDocsAccessMiddleware(settings: HubSettings) {
  return (req: Request, res: Response, next: NextFunction): void => {
    if (!settings.security.restrict_docs_and_playground_externally) {
      next();
      return;
    }
    const external = isExternal(req.socket.remoteAddress, req.headers);
    if (!external || !settings.security.api_key) {
      next();
      return;
    }
    const queryKey = typeof req.query.api_key === 'string' ? req.query.api_key : undefined;
    const err = checkApiKey(settings, req.socket.remoteAddress, req.headers, queryKey, false);
    if (err) {
      res.status(err.status).json({ detail: err.message });
      return;
    }
    next();
  };
}

export function redactHealthForExternal(
  fullHealth: Record<string, unknown>,
  settings: HubSettings,
  host: string | undefined,
  headers: IncomingHttpHeaders,
  queryKey?: string,
  forceExternalCheck = false,
): Record<string, unknown> {
  if (!settings.security.redact_external_health) {
    return fullHealth;
  }
  const external = isExternal(host, headers);
  if (!external) {
    return fullHealth;
  }
  const headerKey = typeof headers['x-api-key'] === 'string' ? headers['x-api-key'] : undefined;
  const givenKey = headerKey || queryKey;
  if (settings.security.api_key && keyMatches(givenKey, settings.security.api_key)) {
    return fullHealth;
  }
  // When running in local/preview without an api_key configured, keep full health unless caller explicitly tests strict mode
  if (!settings.security.api_key && !forceExternalCheck) {
    return fullHealth;
  }
  const engines = (fullHealth.engines ?? {}) as Record<string, Record<string, unknown>>;
  return {
    status: fullHealth.status,
    uptime_s: fullHealth.uptime_s,
    engines: {
      stt: { ready: Boolean(engines.stt?.ready) },
      tts: { ready: Boolean(engines.tts?.ready), default_voice: engines.tts?.default_voice ?? null },
      llm: { ready: Boolean(engines.llm?.ready), warm: Boolean(engines.llm?.warm), queue_waiting: engines.llm?.queue_waiting ?? 0 },
    },
    voices: fullHealth.voices,
    voice_presets: fullHealth.voice_presets,
    redacted: true,
  };
}

export function requireAdminMiddleware(settings: HubSettings) {
  return (req: Request, res: Response, next: NextFunction): void => {
    const adm = settings.security.admin;
    if (!adm.enabled) {
      res.status(404).json({ detail: 'Not found' });
      return;
    }
    const headerKey = typeof req.headers['x-admin-key'] === 'string' ? req.headers['x-admin-key'] : undefined;
    if (!keyMatches(headerKey, adm.admin_key)) {
      res.status(401).json({ detail: 'Brak lub zły X-Admin-Key.' });
      return;
    }
    next();
  };
}
