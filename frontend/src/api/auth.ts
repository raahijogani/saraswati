import { ApiTransportError, type ApiTransport, type ApiRequestOptions } from './transport';
import type { paths } from './generated/v1';

type HealthPath = '/health' & keyof paths;
type BootstrapPath = '/api/v1/auth/bootstrap' & keyof paths;
type LoginPath = '/api/v1/auth/login' & keyof paths;
type MePath = '/api/v1/auth/me' & keyof paths;
type LogoutPath = '/api/v1/auth/logout' & keyof paths;

const PATH_HEALTH: HealthPath = '/health';
const PATH_BOOTSTRAP: BootstrapPath = '/api/v1/auth/bootstrap';
const PATH_LOGIN: LoginPath = '/api/v1/auth/login';
const PATH_ME: MePath = '/api/v1/auth/me';
const PATH_LOGOUT: LogoutPath = '/api/v1/auth/logout';

type HealthMethod = 'get' & keyof paths[HealthPath];
type BootstrapGetMethod = 'get' & keyof paths[BootstrapPath];
type BootstrapPostMethod = 'post' & keyof paths[BootstrapPath];
type LoginPostMethod = 'post' & keyof paths[LoginPath];
type MeGetMethod = 'get' & keyof paths[MePath];
type LogoutPostMethod = 'post' & keyof paths[LogoutPath];

type HealthResponse = paths[HealthPath][HealthMethod]['responses'][200]['content']['application/json'];
type BootstrapStatusResponse = paths[BootstrapPath][BootstrapGetMethod]['responses'][200]['content']['application/json'];

type BootstrapResponse201 = paths[BootstrapPath][BootstrapPostMethod]['responses'][201]['content']['application/json'];
type LogoutResponse204 = paths[LogoutPath][LogoutPostMethod]['responses'][204];
type LogoutResult = LogoutResponse204 extends { content?: never } ? void : never;

export type AuthLoginInput = paths[LoginPath][LoginPostMethod]['requestBody']['content']['application/json'];
export type AuthBootstrapInput = paths[BootstrapPath][BootstrapPostMethod]['requestBody']['content']['application/json'];
export type AuthSession = paths[LoginPath][LoginPostMethod]['responses'][200]['content']['application/json'] & BootstrapResponse201;
export type AuthPrincipal = paths[MePath][MeGetMethod]['responses'][200]['content']['application/json'];

const UUID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const USERNAME_REGEX = /^[a-z0-9][a-z0-9_.-]{2,63}$/;
const TOKEN_REGEX = /^[A-Za-z0-9_-]{43,128}$/;
const EXPIRES_AT_REGEX = /^([0-9]{4})-([0-9]{2})-([0-9]{2})T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})$/;

function isValidExpiry(value: unknown): value is string {
  if (typeof value !== 'string' || value.length > 40) return false;
  const parts = EXPIRES_AT_REGEX.exec(value);
  if (!parts) return false;
  const year = Number(parts[1]);
  const month = Number(parts[2]);
  const day = Number(parts[3]);
  if (year === 0 || month < 1 || month > 12 || day < 1) return false;
  // Date.parse normalizes some invalid days instead of rejecting them.
  const leapYear = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  const daysInMonth = [31, leapYear ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  return day <= daysInMonth[month - 1] && Number.isFinite(Date.parse(value));
}

function extractOwnDataRecord(
  raw: unknown,
  expectedKeys: readonly string[],
): Record<string, unknown> {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
    throw new ApiTransportError('protocol');
  }
  const proto = Object.getPrototypeOf(raw);
  if (proto !== Object.prototype && proto !== null) {
    throw new ApiTransportError('protocol');
  }

  let ownKeys: (string | symbol)[];
  try {
    ownKeys = Reflect.ownKeys(raw);
  } catch {
    throw new ApiTransportError('protocol');
  }

  if (ownKeys.length !== expectedKeys.length) {
    throw new ApiTransportError('protocol');
  }

  const expectedSet = new Set<string | symbol>(expectedKeys);
  for (const key of ownKeys) {
    if (typeof key !== 'string' || !expectedSet.has(key)) {
      throw new ApiTransportError('protocol');
    }
  }

  const result: Record<string, unknown> = {};
  for (const key of expectedKeys) {
    let desc: PropertyDescriptor | undefined;
    try {
      desc = Object.getOwnPropertyDescriptor(raw, key);
    } catch {
      throw new ApiTransportError('protocol');
    }
    if (!desc || desc.get !== undefined || desc.set !== undefined || !('value' in desc)) {
      throw new ApiTransportError('protocol');
    }
    result[key] = desc.value;
  }

  return result;
}

function validateHealth(raw: unknown): HealthResponse {
  try {
    const record = extractOwnDataRecord(raw, ['status']);
    const status = record['status'];
    if (status !== 'ok') {
      throw new ApiTransportError('protocol');
    }
    return { status: 'ok' };
  } catch {
    throw new ApiTransportError('protocol');
  }
}

function validateBootstrapStatus(raw: unknown): BootstrapStatusResponse {
  try {
    const record = extractOwnDataRecord(raw, ['available']);
    const available = record['available'];
    if (typeof available !== 'boolean') {
      throw new ApiTransportError('protocol');
    }
    return { available };
  } catch {
    throw new ApiTransportError('protocol');
  }
}

function validatePrincipal(raw: unknown): AuthPrincipal {
  try {
    const record = extractOwnDataRecord(raw, ['user_id', 'username']);
    const userId = record['user_id'];
    const username = record['username'];
    if (typeof userId !== 'string' || !UUID_REGEX.test(userId)) {
      throw new ApiTransportError('protocol');
    }
    if (typeof username !== 'string' || !USERNAME_REGEX.test(username)) {
      throw new ApiTransportError('protocol');
    }
    return {
      user_id: userId,
      username,
    };
  } catch {
    throw new ApiTransportError('protocol');
  }
}

function validateSession(raw: unknown): AuthSession {
  try {
    const record = extractOwnDataRecord(raw, ['access_token', 'expires_at', 'token_type', 'user']);
    const accessToken = record['access_token'];
    const expiresAt = record['expires_at'];
    const tokenType = record['token_type'];
    const userRaw = record['user'];

    if (typeof accessToken !== 'string' || !TOKEN_REGEX.test(accessToken)) {
      throw new ApiTransportError('protocol');
    }
    if (tokenType !== 'bearer') {
      throw new ApiTransportError('protocol');
    }
    if (!isValidExpiry(expiresAt)) {
      throw new ApiTransportError('protocol');
    }
    const user = validatePrincipal(userRaw);
    return {
      access_token: accessToken,
      expires_at: expiresAt,
      token_type: 'bearer',
      user,
    };
  } catch {
    throw new ApiTransportError('protocol');
  }
}

function extractRequestStringProperty(input: object, prop: string): string {
  let desc: PropertyDescriptor | undefined;
  try {
    desc = Object.getOwnPropertyDescriptor(input, prop);
  } catch {
    throw new ApiTransportError('configuration');
  }
  if (!desc || desc.get !== undefined || desc.set !== undefined || !('value' in desc)) {
    throw new ApiTransportError('configuration');
  }
  if (typeof desc.value !== 'string') {
    throw new ApiTransportError('configuration');
  }
  return desc.value;
}

function projectLoginInput(input: AuthLoginInput): { username: string; password: string } {
  try {
    if (typeof input !== 'object' || input === null || Array.isArray(input)) {
      throw new ApiTransportError('configuration');
    }
    const proto = Object.getPrototypeOf(input);
    if (proto !== Object.prototype && proto !== null) {
      throw new ApiTransportError('configuration');
    }
    const username = extractRequestStringProperty(input, 'username');
    const password = extractRequestStringProperty(input, 'password');
    return { username, password };
  } catch {
    throw new ApiTransportError('configuration');
  }
}

function projectBootstrapInput(input: AuthBootstrapInput): { username: string; password: string; bootstrap_token: string } {
  try {
    if (typeof input !== 'object' || input === null || Array.isArray(input)) {
      throw new ApiTransportError('configuration');
    }
    const proto = Object.getPrototypeOf(input);
    if (proto !== Object.prototype && proto !== null) {
      throw new ApiTransportError('configuration');
    }
    const username = extractRequestStringProperty(input, 'username');
    const password = extractRequestStringProperty(input, 'password');
    const bootstrapToken = extractRequestStringProperty(input, 'bootstrap_token');
    return { username, password, bootstrap_token: bootstrapToken };
  } catch {
    throw new ApiTransportError('configuration');
  }
}

export interface AuthApi {
  health(signal?: AbortSignal): Promise<HealthResponse>;
  bootstrapStatus(signal?: AbortSignal): Promise<BootstrapStatusResponse>;
  bootstrap(input: AuthBootstrapInput, signal?: AbortSignal): Promise<AuthSession>;
  login(input: AuthLoginInput, signal?: AbortSignal): Promise<AuthSession>;
  me(signal?: AbortSignal): Promise<AuthPrincipal>;
  logout(signal?: AbortSignal): Promise<LogoutResult>;
}

export function createAuthApi(transport: ApiTransport): AuthApi {
  let request: ApiTransport['request'];
  try {
    if (transport === null || typeof transport !== 'object') {
      throw new ApiTransportError('configuration');
    }
    const method = transport.request;
    if (typeof method !== 'function') throw new ApiTransportError('configuration');
    request = method.bind(transport);
  } catch {
    throw new ApiTransportError('configuration');
  }

  return {
    async health(signal?: AbortSignal): Promise<HealthResponse> {
      const options: ApiRequestOptions = {
        method: 'GET',
        auth: 'none',
      };
      if (signal !== undefined) {
        options.signal = signal;
      }
      const raw = await request(PATH_HEALTH, options);
      return validateHealth(raw);
    },

    async bootstrapStatus(signal?: AbortSignal): Promise<BootstrapStatusResponse> {
      const options: ApiRequestOptions = {
        method: 'GET',
        auth: 'none',
      };
      if (signal !== undefined) {
        options.signal = signal;
      }
      const raw = await request(PATH_BOOTSTRAP, options);
      return validateBootstrapStatus(raw);
    },

    async bootstrap(input: AuthBootstrapInput, signal?: AbortSignal): Promise<AuthSession> {
      const body = projectBootstrapInput(input);
      const options: ApiRequestOptions = {
        method: 'POST',
        auth: 'none',
        body,
      };
      if (signal !== undefined) {
        options.signal = signal;
      }
      const raw = await request(PATH_BOOTSTRAP, options);
      return validateSession(raw);
    },

    async login(input: AuthLoginInput, signal?: AbortSignal): Promise<AuthSession> {
      const body = projectLoginInput(input);
      const options: ApiRequestOptions = {
        method: 'POST',
        auth: 'none',
        body,
      };
      if (signal !== undefined) {
        options.signal = signal;
      }
      const raw = await request(PATH_LOGIN, options);
      return validateSession(raw);
    },

    async me(signal?: AbortSignal): Promise<AuthPrincipal> {
      const options: ApiRequestOptions = {
        method: 'GET',
        auth: 'required',
      };
      if (signal !== undefined) {
        options.signal = signal;
      }
      const raw = await request(PATH_ME, options);
      return validatePrincipal(raw);
    },

    async logout(signal?: AbortSignal): Promise<LogoutResult> {
      const options: ApiRequestOptions = {
        method: 'POST',
        auth: 'required',
      };
      if (signal !== undefined) {
        options.signal = signal;
      }
      const raw = await request(PATH_LOGOUT, options);
      if (raw !== null) {
        throw new ApiTransportError('protocol');
      }
      return undefined;
    },
  };
}
