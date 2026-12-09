// Bridge discovery and session reporting for the opencode plugin.
//
// Defaults: URL http://127.0.0.1:4173, token from
// %LOCALAPPDATA%\RebindMe\bridge.token. Both can be overridden with the
// REBIND_ME_URL / REBIND_ME_TOKEN environment variables. Every failure is
// silent so a missing or stopped bridge never disturbs opencode.

import { readFile } from "node:fs/promises";
import { join } from "node:path";

export const DEFAULT_PORT = 4173;
export const DEFAULT_URL = "http://127.0.0.1:4173";
export const RUNTIME_DIRNAME = "RebindMe";
export const TOKEN_FILENAME = "bridge.token";
export const SETTINGS_FILENAME = "settings.json";

/** Runtime directory holding settings and the token. */
export function runtimeDir(env = process.env) {
  const base = env.LOCALAPPDATA || "";
  return base ? join(base, RUNTIME_DIRNAME) : "";
}

/** Base URL of the bridge, without a trailing slash. */
export function baseUrl(env = process.env) {
  return (env.REBIND_ME_URL || DEFAULT_URL).replace(/\/+$/, "");
}

/** Read the bridge token, preferring the environment override. */
export async function readToken({ env = process.env, read = readFile } = {}) {
  if (env.REBIND_ME_TOKEN) return env.REBIND_ME_TOKEN;
  const dir = runtimeDir(env);
  if (!dir) return "";
  try {
    return (await read(join(dir, TOKEN_FILENAME), "utf8")).trim();
  } catch {
    return "";
  }
}

/** Read the bridge port, preferring the environment override. Falls back to
 *  the persisted settings.json (written by the bridge, including when it had
 *  to move off the default because the port was occupied) and finally to the
 *  default. */
export async function readPort({ env = process.env, read = readFile } = {}) {
  if (env.REBIND_ME_PORT) {
    const parsed = Number(env.REBIND_ME_PORT);
    if (Number.isInteger(parsed) && parsed >= 1 && parsed <= 65535) return parsed;
  }
  const dir = runtimeDir(env);
  if (dir) {
    try {
      const document = JSON.parse(await read(join(dir, SETTINGS_FILENAME), "utf8"));
      const parsed = Number(document?.port);
      if (Number.isInteger(parsed) && parsed >= 1 && parsed <= 65535) return parsed;
    } catch {
      // settings missing or unreadable: fall through to default
    }
  }
  return DEFAULT_PORT;
}

/** Resolve the bridge base URL, honouring REBIND_ME_URL and otherwise reading
 *  the persisted port from settings.json. */
export async function resolveBaseUrl({ env = process.env, read = readFile } = {}) {
  const envUrl = env.REBIND_ME_URL;
  if (envUrl) return envUrl.replace(/\/+$/, "");
  const port = await readPort({ env, read });
  return `http://127.0.0.1:${port}`;
}

/**
 * POST one session report to `/api/sessions`. Resolves `true` on an ok
 * response and `false` on any missing token, network or HTTP error.
 */
export async function reportSession(
  session,
  { env = process.env, fetchImpl = fetch, read = readFile, timeoutMs = 1500 } = {},
) {
  const token = await readToken({ env, read });
  if (!token) return false;

  const url = await resolveBaseUrl({ env, read });
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetchImpl(`${url}/api/sessions`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Bridge-Token": token,
      },
      body: JSON.stringify(session),
      signal: controller.signal,
    });
    return Boolean(response?.ok);
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}
