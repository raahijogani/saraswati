import { describe, it, expect, vi, beforeEach, assert } from 'vitest';
import {
  createAuthApi,
  type AuthApi,
  type AuthLoginInput,
  type AuthBootstrapInput,
  type AuthSession,
  type AuthPrincipal,
} from './auth';
import {
  createApiTransport,
  ApiTransportError,
  type ApiTransport,
  ERROR_MESSAGES,
} from './transport';

describe('AuthApi', () => {
  const VALID_UUID = '123e4567-e89b-12d3-a456-426614174000';
  const VALID_USERNAME = 'valid_user-1';
  const VALID_TOKEN = 'valid_test_access_token_with_length_greater_than_43_chars';
  const VALID_EXPIRES_AT = '2026-11-20T18:20:49Z';

  function validPrincipal(): AuthPrincipal {
    return {
      user_id: VALID_UUID,
      username: VALID_USERNAME,
    };
  }

  function validSession(): AuthSession {
    return {
      access_token: VALID_TOKEN,
      token_type: 'bearer',
      expires_at: VALID_EXPIRES_AT,
      user: validPrincipal(),
    };
  }

  let mockTransport: ApiTransport;
  let requestMock: ReturnType<typeof vi.fn<ApiTransport['request']>>;
  let api: AuthApi;

  beforeEach(() => {
    vi.restoreAllMocks();
    requestMock = vi.fn<ApiTransport['request']>();
    mockTransport = {
      request: requestMock,
    };
    api = createAuthApi(mockTransport);
  });

  // ---------------------------------------------------------------------------
  // 1. Mock Transport Call Contracts (all 6 methods)
  // ---------------------------------------------------------------------------
  describe('Mock Transport Call Contracts', () => {
    it('health calls GET /health with auth none and preserves signal identity', async () => {
      requestMock.mockResolvedValueOnce({ status: 'ok' });
      const signal = new AbortController().signal;

      const res = await api.health(signal);
      expect(res).toEqual({ status: 'ok' });
      expect(requestMock).toHaveBeenCalledTimes(1);
      expect(requestMock).toHaveBeenCalledWith('/health', {
        method: 'GET',
        auth: 'none',
        signal,
      });
      const options = requestMock.mock.calls[0][1]!;
      expect(options.signal).toBe(signal);
    });

    it('health works without signal and passes no body', async () => {
      requestMock.mockResolvedValueOnce({ status: 'ok' });

      const res = await api.health();
      expect(res).toEqual({ status: 'ok' });
      expect(requestMock).toHaveBeenCalledTimes(1);
      expect(requestMock).toHaveBeenCalledWith('/health', {
        method: 'GET',
        auth: 'none',
      });
      const options = requestMock.mock.calls[0][1]!;
      expect(options.signal).toBeUndefined();
      expect('body' in options).toBe(false);
    });

    it('bootstrapStatus calls GET /api/v1/auth/bootstrap with auth none and preserves signal identity', async () => {
      requestMock.mockResolvedValueOnce({ available: true });
      const signal = new AbortController().signal;

      const res = await api.bootstrapStatus(signal);
      expect(res).toEqual({ available: true });
      expect(requestMock).toHaveBeenCalledTimes(1);
      expect(requestMock).toHaveBeenCalledWith('/api/v1/auth/bootstrap', {
        method: 'GET',
        auth: 'none',
        signal,
      });
      const options = requestMock.mock.calls[0][1]!;
      expect(options.signal).toBe(signal);
      expect('body' in options).toBe(false);
    });

    it('bootstrap calls POST /api/v1/auth/bootstrap with auth none, explicit body, and preserves signal identity', async () => {
      requestMock.mockResolvedValueOnce(validSession());
      const signal = new AbortController().signal;
      const input: AuthBootstrapInput = {
        username: 'admin_user',
        password: 'securepassword123',
        bootstrap_token: 'secret_token_123',
      };

      const res = await api.bootstrap(input, signal);
      expect(res).toEqual(validSession());
      expect(requestMock).toHaveBeenCalledTimes(1);
      expect(requestMock).toHaveBeenCalledWith('/api/v1/auth/bootstrap', {
        method: 'POST',
        auth: 'none',
        body: {
          username: 'admin_user',
          password: 'securepassword123',
          bootstrap_token: 'secret_token_123',
        },
        signal,
      });
      const options = requestMock.mock.calls[0][1]!;
      expect(options.signal).toBe(signal);
    });

    it('login calls POST /api/v1/auth/login with auth none, explicit body, and preserves signal identity', async () => {
      requestMock.mockResolvedValueOnce(validSession());
      const signal = new AbortController().signal;
      const input: AuthLoginInput = {
        username: 'alice_01',
        password: 'securepassword123',
      };

      const res = await api.login(input, signal);
      expect(res).toEqual(validSession());
      expect(requestMock).toHaveBeenCalledTimes(1);
      expect(requestMock).toHaveBeenCalledWith('/api/v1/auth/login', {
        method: 'POST',
        auth: 'none',
        body: {
          username: 'alice_01',
          password: 'securepassword123',
        },
        signal,
      });
      const options = requestMock.mock.calls[0][1]!;
      expect(options.signal).toBe(signal);
    });

    it('me calls GET /api/v1/auth/me with auth required and preserves signal identity', async () => {
      requestMock.mockResolvedValueOnce(validPrincipal());
      const signal = new AbortController().signal;

      const res = await api.me(signal);
      expect(res).toEqual(validPrincipal());
      expect(requestMock).toHaveBeenCalledTimes(1);
      expect(requestMock).toHaveBeenCalledWith('/api/v1/auth/me', {
        method: 'GET',
        auth: 'required',
        signal,
      });
      const options = requestMock.mock.calls[0][1]!;
      expect(options.signal).toBe(signal);
      expect('body' in options).toBe(false);
    });

    it('logout calls POST /api/v1/auth/logout with auth required, no body, requires null, returns undefined', async () => {
      requestMock.mockResolvedValueOnce(null);
      const signal = new AbortController().signal;

      const res = await api.logout(signal);
      expect(res).toBeUndefined();
      expect(requestMock).toHaveBeenCalledTimes(1);
      expect(requestMock).toHaveBeenCalledWith('/api/v1/auth/logout', {
        method: 'POST',
        auth: 'required',
        signal,
      });
      const options = requestMock.mock.calls[0][1]!;
      expect(options.signal).toBe(signal);
      expect('body' in options).toBe(false);
    });

    it('proves public operations specify auth none without protected get', async () => {
      requestMock.mockResolvedValue({ status: 'ok' });
      await api.health();
      expect(requestMock.mock.calls[0][1]!.auth).toBe('none');

      requestMock.mockResolvedValue({ available: false });
      await api.bootstrapStatus();
      expect(requestMock.mock.calls[1][1]!.auth).toBe('none');

      requestMock.mockResolvedValue(validSession());
      await api.bootstrap({ username: 'u', password: 'p', bootstrap_token: 'b' });
      expect(requestMock.mock.calls[2][1]!.auth).toBe('none');

      requestMock.mockResolvedValue(validSession());
      await api.login({ username: 'u', password: 'p' });
      expect(requestMock.mock.calls[3][1]!.auth).toBe('none');
    });
  });

  // ---------------------------------------------------------------------------
  // 2. Outbound Request Projection and Canary Omission
  // ---------------------------------------------------------------------------
  describe('Outbound Request Projection and Canary Omission', () => {
    it('login projects explicit body with extra canary and unknown fields omitted', async () => {
      requestMock.mockResolvedValueOnce(validSession());
      const input = {
        username: 'alice_canary',
        password: 'password_plain_123',
        canary: 'sensitive_token_leak',
        extra_info: { nested: true },
        count: 100,
      } as unknown as AuthLoginInput;

      await api.login(input);
      expect(requestMock).toHaveBeenCalledTimes(1);
      const body = requestMock.mock.calls[0][1]!.body;
      expect(body).toEqual({
        username: 'alice_canary',
        password: 'password_plain_123',
      });
      assert(typeof body === 'object' && body !== null);
      expect('canary' in body).toBe(false);
      expect('extra_info' in body).toBe(false);
      expect('count' in body).toBe(false);
      expect(Object.keys(body).sort()).toEqual(['password', 'username']);
    });

    it('bootstrap projects explicit body with extra canary omitted', async () => {
      requestMock.mockResolvedValueOnce(validSession());
      const input = {
        username: 'admin_canary',
        password: 'password_plain_123',
        bootstrap_token: 'bootstrap_secret_123',
        canary: 'sensitive_token_leak',
      } as unknown as AuthBootstrapInput;

      await api.bootstrap(input);
      expect(requestMock).toHaveBeenCalledTimes(1);
      const body = requestMock.mock.calls[0][1]!.body;
      expect(body).toEqual({
        username: 'admin_canary',
        password: 'password_plain_123',
        bootstrap_token: 'bootstrap_secret_123',
      });
      assert(typeof body === 'object' && body !== null);
      expect('canary' in body).toBe(false);
      expect(Object.keys(body).sort()).toEqual(['bootstrap_token', 'password', 'username']);
    });

    it('safely ignores extra property with throwing getter on input object', async () => {
      requestMock.mockResolvedValueOnce(validSession());
      const input = {
        username: 'alice_01',
        password: 'secretpassword',
      };
      Object.defineProperty(input, 'canary', {
        get() {
          throw new Error('Canary accessor triggered');
        },
        enumerable: true,
      });

      await expect(api.login(input as AuthLoginInput)).resolves.toBeDefined();
      expect(requestMock).toHaveBeenCalledTimes(1);
    });
  });

  // ---------------------------------------------------------------------------
  // 3. Malformed Request Before Mock Transport
  // ---------------------------------------------------------------------------
  describe('Malformed Request Rejection Before Mock Transport', () => {
    it('rejects null, undefined, primitive, and array input before transport', async () => {
      await expect(api.login(null as any)).rejects.toThrow(ApiTransportError);
      await expect(api.login(undefined as any)).rejects.toThrow(ApiTransportError);
      await expect(api.login('string' as any)).rejects.toThrow(ApiTransportError);
      await expect(api.login(123 as any)).rejects.toThrow(ApiTransportError);
      await expect(api.login([] as any)).rejects.toThrow(ApiTransportError);
      expect(requestMock).not.toHaveBeenCalled();

      await expect(api.bootstrap(null as any)).rejects.toThrow(ApiTransportError);
      await expect(api.bootstrap([] as any)).rejects.toThrow(ApiTransportError);
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('rejects missing or non-string properties with ApiTransportError configuration and no cause', async () => {
      const cases: any[] = [
        { username: 'alice' }, // missing password
        { password: 'secretpassword' }, // missing username
        { username: 123, password: 'secretpassword' }, // number username
        { username: 'alice', password: null }, // null password
        { username: 'alice', password: ['secret'] }, // array password
        { username: 'alice', password: { secret: true } }, // object password
      ];

      for (const bad of cases) {
        let caught: unknown = null;
        try {
          await api.login(bad);
        } catch (err) {
          caught = err;
        }
        expect(caught).toBeInstanceOf(ApiTransportError);
        const transportErr = caught as ApiTransportError;
        expect(transportErr.code).toBe('configuration');
        expect(transportErr.message).toBe(ERROR_MESSAGES.configuration);
        expect((transportErr as any).cause).toBeUndefined();
      }
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('rejects bootstrap with missing or non-string bootstrap_token', async () => {
      await expect(
        api.bootstrap({ username: 'alice', password: 'pw' } as any)
      ).rejects.toThrow(ApiTransportError);
      await expect(
        api.bootstrap({ username: 'alice', password: 'pw', bootstrap_token: 123 } as any)
      ).rejects.toThrow(ApiTransportError);
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('rejects class instances as input', async () => {
      class LoginPayload {
        username = 'alice';
        password = 'secretpassword';
      }
      await expect(api.login(new LoginPayload() as any)).rejects.toThrow(ApiTransportError);
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('sanitizes input accessors and proxy traps without leaking diagnostic message', async () => {
      const inputWithGetter = {
        password: 'secretpassword',
      };
      Object.defineProperty(inputWithGetter, 'username', {
        get() {
          throw new Error('Sensitive SQL Query failed in input getter');
        },
        enumerable: true,
      });

      let caught: unknown = null;
      try {
        await api.login(inputWithGetter as any);
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(ApiTransportError);
      const transportErr = caught as ApiTransportError;
      expect(transportErr.code).toBe('configuration');
      expect(transportErr.message).toBe(ERROR_MESSAGES.configuration);
      expect(String(caught)).not.toContain('Sensitive SQL Query');
      expect((transportErr as any).cause).toBeUndefined();
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('sanitizes proxy traps that throw during property descriptor reflection', async () => {
      const sensitiveProxy = new Proxy(
        { username: 'alice', password: 'secretpassword' },
        {
          getOwnPropertyDescriptor() {
            throw new Error('Sensitive memory leak in descriptor trap');
          },
        }
      );

      let caught: unknown = null;
      try {
        await api.login(sensitiveProxy as any);
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(ApiTransportError);
      const transportErr = caught as ApiTransportError;
      expect(transportErr.code).toBe('configuration');
      expect(String(caught)).not.toContain('Sensitive memory leak');
      expect((transportErr as any).cause).toBeUndefined();
      expect(requestMock).not.toHaveBeenCalled();
    });

    it.each(['login', 'bootstrap'] as const)('sanitizes a foreign typed error during %s input reflection', async (method) => {
      const foreign = new ApiTransportError('rate_limited', 429, 17);
      const input = new Proxy({ username: 'alice', password: 'secretpassword', bootstrap_token: 'secret' }, {
        getPrototypeOf() { throw foreign; },
      });
      const caught = await api[method](input).catch((err: unknown) => err);
      expect(caught).not.toBe(foreign);
      expect(caught).toMatchObject({ code: 'configuration', status: null, retryAfterSeconds: null });
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('sanitizes a throw while reading the transport request method', () => {
      const transport: ApiTransport = {
        get request(): ApiTransport['request'] { throw new Error('PRIVATE_AUTH_TRANSPORT_CANARY'); },
      };
      expect(() => createAuthApi(transport)).toThrow(ERROR_MESSAGES.configuration);
    });

    it('createAuthApi rejects malformed transport with configuration error', () => {
      expect(() => createAuthApi(null as any)).toThrow(ApiTransportError);
      expect(() => createAuthApi(undefined as any)).toThrow(ApiTransportError);
      expect(() => createAuthApi({} as any)).toThrow(ApiTransportError);
      expect(() => createAuthApi({ request: 'not-a-function' } as any)).toThrow(ApiTransportError);
    });
  });

  // ---------------------------------------------------------------------------
  // 4. Integration with createApiTransport and fake fetch
  // ---------------------------------------------------------------------------
  describe('Integration with createApiTransport and fake fetch', () => {
    it('proves public login never reads token getter, protected me sends Bearer header only', async () => {
      const encoder = new TextEncoder();
      const getAccessToken = vi.fn().mockResolvedValue(VALID_TOKEN);
      const fakeFetch = vi.fn();

      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken,
        fetch: fakeFetch,
      });
      const authApi = createAuthApi(transport);

      // 1. Call public login
      const sessionData = validSession();
      fakeFetch.mockResolvedValueOnce(
        new Response(encoder.encode(JSON.stringify(sessionData)), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      );

      const session = await authApi.login({
        username: 'alice_01',
        password: 'securepassword123',
      });
      expect(session).toEqual(sessionData);

      // Verify token getter was never invoked for public login
      expect(getAccessToken).not.toHaveBeenCalled();

      // Verify outgoing HTTP fetch headers do NOT contain Authorization
      expect(fakeFetch).toHaveBeenCalledTimes(1);
      const loginCall = fakeFetch.mock.calls[0];
      expect(loginCall[0]).toBe('http://localhost:8000/api/v1/auth/login');
      const loginHeaders = loginCall[1].headers;
      expect(loginHeaders['Authorization']).toBeUndefined();
      expect(loginHeaders['Content-Type']).toBe('application/json');

      // 2. Call protected me
      const principalData = validPrincipal();
      fakeFetch.mockResolvedValueOnce(
        new Response(encoder.encode(JSON.stringify(principalData)), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      );

      const principal = await authApi.me();
      expect(principal).toEqual(principalData);

      // Verify token getter WAS called exactly once for protected me
      expect(getAccessToken).toHaveBeenCalledTimes(1);

      // Verify outgoing HTTP fetch headers DO contain Bearer header only
      expect(fakeFetch).toHaveBeenCalledTimes(2);
      const meCall = fakeFetch.mock.calls[1];
      expect(meCall[0]).toBe('http://localhost:8000/api/v1/auth/me');
      const meHeaders = meCall[1].headers;
      expect(meHeaders['Authorization']).toBe(`Bearer ${VALID_TOKEN}`);
      expect(meCall[1].body).toBeUndefined();
    });
  });

  // ---------------------------------------------------------------------------
  // 5. Happy Shapes
  // ---------------------------------------------------------------------------
  describe('Happy Shapes', () => {
    it('accepts exact health { status: "ok" }', async () => {
      requestMock.mockResolvedValueOnce({ status: 'ok' });
      const res = await api.health();
      expect(res).toEqual({ status: 'ok' });
    });

    it('accepts bootstrapStatus { available: true } and { available: false }', async () => {
      requestMock.mockResolvedValueOnce({ available: true });
      let res = await api.bootstrapStatus();
      expect(res).toEqual({ available: true });

      requestMock.mockResolvedValueOnce({ available: false });
      res = await api.bootstrapStatus();
      expect(res).toEqual({ available: false });
    });

    it('accepts valid principal with canonical UUID and canonical username', async () => {
      requestMock.mockResolvedValueOnce({
        user_id: 'a0000000-0000-0000-0000-000000000001',
        username: 'alice.smith-99',
      });
      const res = await api.me();
      expect(res).toEqual({
        user_id: 'a0000000-0000-0000-0000-000000000001',
        username: 'alice.smith-99',
      });
    });

    it('accepts valid session with fractional ISO date-time and numeric timezone offsets', async () => {
      const variations = [
        '2026-11-20T18:20:49Z',
        '2026-11-20T18:20:49.1Z',
        '2026-11-20T18:20:49.123456Z',
        '2026-11-20T18:20:49+05:00',
        '2026-11-20T18:20:49-08:30',
        '2026-11-20T18:20:49.999999+00:00',
      ];

      for (const expiresAt of variations) {
        requestMock.mockResolvedValueOnce({
          access_token: VALID_TOKEN,
          token_type: 'bearer',
          expires_at: expiresAt,
          user: validPrincipal(),
        });
        const res = await api.login({ username: 'alice', password: 'password' });
        expect(res.expires_at).toBe(expiresAt); // Preserves original string exactly
      }
    });

    it('accepts null prototype objects for wire records', async () => {
      const nullProtoSession = Object.assign(Object.create(null), {
        access_token: VALID_TOKEN,
        token_type: 'bearer',
        expires_at: VALID_EXPIRES_AT,
        user: Object.assign(Object.create(null), {
          user_id: VALID_UUID,
          username: VALID_USERNAME,
        }),
      });

      requestMock.mockResolvedValueOnce(nullProtoSession);
      const res = await api.login({ username: 'alice', password: 'password' });
      expect(res).toEqual(validSession());
    });

    it('accepts null response for logout and returns undefined', async () => {
      requestMock.mockResolvedValueOnce(null);
      const res = await api.logout();
      expect(res).toBeUndefined();
    });
  });

  // ---------------------------------------------------------------------------
  // 6. Response Validation: Invalid Shapes, Malformed Data, Accessors, Sanitization
  // ---------------------------------------------------------------------------
  describe('Response Validation: Malformed Wire Records & Sanitization', () => {
    it('rejects non-null response for logout', async () => {
      const badResponses = [{}, 'ok', 204, undefined, true, []];
      for (const bad of badResponses) {
        requestMock.mockResolvedValueOnce(bad);
        await expect(api.logout()).rejects.toThrow(ApiTransportError);
      }
    });

    it('rejects health with non-ok status or extra fields', async () => {
      const bad = [
        { status: 'bad' },
        { status: 'OK' },
        { status: 'ok', extra: 'canary' },
        {},
        null,
        [],
        'ok',
      ];
      for (const payload of bad) {
        requestMock.mockResolvedValueOnce(payload);
        let caught: unknown = null;
        try {
          await api.health();
        } catch (err) {
          caught = err;
        }
        expect(caught).toBeInstanceOf(ApiTransportError);
        expect((caught as ApiTransportError).code).toBe('protocol');
      }
    });

    it('rejects bootstrapStatus with non-boolean available or extra fields', async () => {
      const bad = [
        { available: 'true' },
        { available: 1 },
        { available: null },
        { available: true, extra: 1 },
        {},
        null,
      ];
      for (const payload of bad) {
        requestMock.mockResolvedValueOnce(payload);
        let caught: unknown = null;
        try {
          await api.bootstrapStatus();
        } catch (err) {
          caught = err;
        }
        expect(caught).toBeInstanceOf(ApiTransportError);
        expect((caught as ApiTransportError).code).toBe('protocol');
      }
    });

    it('rejects principal with malformed UUID', async () => {
      const badUuids = [
        'not-a-uuid',
        '123E4567-E89B-12D3-A456-426614174000', // uppercase hex
        '123e4567e89b12d3a456426614174000', // missing hyphens
        '123e4567-e89b-12d3-a456-42661417400', // 35 chars (too short)
        '123e4567-e89b-12d3-a456-4266141740000', // 37 chars (too long)
        '123e4567-e89b-12d3-a456-42661417400g', // non-hex
        '123e4567-e89b-12d3-a456-426614174000\n', // trailing newline
        12345,
      ];

      for (const uuid of badUuids) {
        requestMock.mockResolvedValueOnce({
          user_id: uuid,
          username: VALID_USERNAME,
        });
        await expect(api.me()).rejects.toThrow(ApiTransportError);
      }
    });

    it('rejects principal with malformed username', async () => {
      const badUsernames = [
        'ab', // length 2 (min 3)
        'a'.repeat(65), // length 65 (max 64)
        '-alice', // leading hyphen
        '_alice', // leading underscore
        '.alice', // leading dot
        'Alice', // uppercase
        'alice\n', // trailing newline
        'alice@saraswati', // forbidden char
        'alice smith', // space
        null,
      ];

      for (const username of badUsernames) {
        requestMock.mockResolvedValueOnce({
          user_id: VALID_UUID,
          username,
        });
        await expect(api.me()).rejects.toThrow(ApiTransportError);
      }
    });

    it('rejects principal with extra fields or symbol keys', async () => {
      requestMock.mockResolvedValueOnce({
        user_id: VALID_UUID,
        username: VALID_USERNAME,
        extra: 'canary',
      });
      await expect(api.me()).rejects.toThrow(ApiTransportError);

      const withSymbol = {
        user_id: VALID_UUID,
        username: VALID_USERNAME,
        [Symbol('sym')]: 'canary',
      };
      requestMock.mockResolvedValueOnce(withSymbol);
      await expect(api.me()).rejects.toThrow(ApiTransportError);
    });

    it('rejects session with malformed access_token', async () => {
      const badTokens = [
        'a'.repeat(42), // 42 chars (min 43)
        'a'.repeat(129), // 129 chars (max 128)
        'a'.repeat(43) + '\n', // newline
        'a'.repeat(42) + '+', // non-base64url +
        'a'.repeat(42) + '/', // non-base64url /
        'a'.repeat(42) + '=', // padding
        null,
      ];

      for (const token of badTokens) {
        const payload = validSession();
        (payload as any).access_token = token;
        requestMock.mockResolvedValueOnce(payload);
        await expect(api.login({ username: 'u', password: 'p' })).rejects.toThrow(
          ApiTransportError
        );
      }
    });

    it('rejects session with malformed token_type', async () => {
      const badTypes = ['Bearer', 'BEARER', 'basic', '', null, 123];
      for (const tokenType of badTypes) {
        const payload = validSession();
        (payload as any).token_type = tokenType;
        requestMock.mockResolvedValueOnce(payload);
        await expect(api.login({ username: 'u', password: 'p' })).rejects.toThrow(
          ApiTransportError
        );
      }
    });

    it('rejects session with malformed expires_at', async () => {
      const badDates = [
        '2026-11-20T18:20:49', // missing timezone
        '2026-11-20 18:20:49Z', // space instead of T
        '2026-11-20t18:20:49z', // lowercase t/z
        '2026-11-20T18:20:49.1234567Z', // 7 fractional digits (max 6)
        '2026-99-99T99:99:99Z', // invalid date Date.parse NaN
        '2025-02-29T18:20:49Z', // non-leap year, normalized by Date.parse
        '2026-04-31T18:20:49Z', // April has 30 days
        '2026-11-20T24:00:00Z', // not a Python datetime hour
        '2026-11-20T18:20:49Z\n', // newline
        '2026-11-20T18:20:49+0500', // missing colon in timezone
        '2026-11-20T18:20:49.123456789012345678901234567890Z', // length > 40
        null,
      ];

      for (const expiresAt of badDates) {
        const payload = validSession();
        (payload as any).expires_at = expiresAt;
        requestMock.mockResolvedValueOnce(payload);
        await expect(api.login({ username: 'u', password: 'p' })).rejects.toThrow(
          ApiTransportError
        );
      }
    });

    it('rejects session with malformed nested user or extra fields in session or user', async () => {
      // 1. user is null
      let payload = validSession();
      (payload as any).user = null;
      requestMock.mockResolvedValueOnce(payload);
      await expect(api.login({ username: 'u', password: 'p' })).rejects.toThrow(
        ApiTransportError
      );

      // 2. user has malformed uuid
      payload = validSession();
      (payload.user as any).user_id = 'bad-uuid';
      requestMock.mockResolvedValueOnce(payload);
      await expect(api.login({ username: 'u', password: 'p' })).rejects.toThrow(
        ApiTransportError
      );

      // 3. user has extra field
      payload = validSession();
      (payload.user as any).canary = 'leak';
      requestMock.mockResolvedValueOnce(payload);
      await expect(api.login({ username: 'u', password: 'p' })).rejects.toThrow(
        ApiTransportError
      );

      // 4. session has extra field
      payload = validSession();
      (payload as any).extra_field = 'canary';
      requestMock.mockResolvedValueOnce(payload);
      await expect(api.login({ username: 'u', password: 'p' })).rejects.toThrow(
        ApiTransportError
      );
    });

    it('sanitizes response accessors and proxy failures without leaking error details', async () => {
      // Object with getter that throws sensitive database credentials
      const getterObj = {};
      Object.defineProperty(getterObj, 'status', {
        get() {
          throw new Error('Sensitive DB Connection String postgresql://user:pass@localhost:5432/db');
        },
        enumerable: true,
      });

      requestMock.mockResolvedValueOnce(getterObj);

      let caught: unknown = null;
      try {
        await api.health();
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(ApiTransportError);
      const transportErr = caught as ApiTransportError;
      expect(transportErr.code).toBe('protocol');
      expect(transportErr.message).toBe(ERROR_MESSAGES.protocol);
      expect((transportErr as any).cause).toBeUndefined();
      expect(String(caught)).not.toContain('postgresql');
      expect(String(caught)).not.toContain('Connection String');

      // Proxy whose ownKeys trap throws sensitive info
      const proxyObj = new Proxy(
        {},
        {
          ownKeys() {
            throw new Error('Sensitive memory leak in ownKeys');
          },
        }
      );

      requestMock.mockResolvedValueOnce(proxyObj);
      caught = null;
      try {
        await api.health();
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(ApiTransportError);
      expect((caught as ApiTransportError).code).toBe('protocol');
      expect(String(caught)).not.toContain('Sensitive memory leak');
    });

    it('rejects class instances returned by transport', async () => {
      class WirePrincipal {
        user_id = VALID_UUID;
        username = VALID_USERNAME;
      }

      requestMock.mockResolvedValueOnce(new WirePrincipal());
      await expect(api.me()).rejects.toThrow(ApiTransportError);
    });
  });

  // ---------------------------------------------------------------------------
  // 7. Preserving Trusted ApiTransportError Identity
  // ---------------------------------------------------------------------------
  describe('Preserving Trusted ApiTransportError Identity and Retry Metadata', () => {
    it('propagates rate_limited error unchanged with status and retry metadata', async () => {
      const rateLimitedError = new ApiTransportError('rate_limited', 429, 30);
      requestMock.mockRejectedValueOnce(rateLimitedError);

      let caught: unknown = null;
      try {
        await api.login({ username: 'alice', password: 'password' });
      } catch (err) {
        caught = err;
      }

      expect(caught).toBe(rateLimitedError); // Exact instance identity
      const transportErr = caught as ApiTransportError;
      expect(transportErr.code).toBe('rate_limited');
      expect(transportErr.status).toBe(429);
      expect(transportErr.retryAfterSeconds).toBe(30);
      expect(transportErr.message).toBe(ERROR_MESSAGES.rate_limited);
    });

    it('propagates unauthorized error unchanged with exact identity', async () => {
      const unauthorizedError = new ApiTransportError('unauthorized', 401);
      requestMock.mockRejectedValueOnce(unauthorizedError);

      let caught: unknown = null;
      try {
        await api.me();
      } catch (err) {
        caught = err;
      }

      expect(caught).toBe(unauthorizedError);
      const transportErr = caught as ApiTransportError;
      expect(transportErr.code).toBe('unauthorized');
      expect(transportErr.status).toBe(401);
    });

    it('propagates timeout and network errors unchanged', async () => {
      const timeoutError = new ApiTransportError('timeout');
      requestMock.mockRejectedValueOnce(timeoutError);

      await expect(api.health()).rejects.toBe(timeoutError);

      const networkError = new ApiTransportError('network');
      requestMock.mockRejectedValueOnce(networkError);

      await expect(api.logout()).rejects.toBe(networkError);
    });
  });
});
