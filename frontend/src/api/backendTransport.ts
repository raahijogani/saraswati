import { isTauri, invoke } from '@tauri-apps/api/core';
import {
  createApiTransport,
  ApiTransportError,
  type ApiTransport,
  type CreateApiTransportOptions,
} from './transport';
import { createNativeApiTransport } from './nativeTransport';

export function createBackendTransport(
  options: CreateApiTransportOptions
): ApiTransport {
  if (isTauri()) {
    if (!options || typeof options !== 'object') {
      throw new ApiTransportError('configuration');
    }

    let baseUrl: string;
    let getAccessToken: (() => Promise<string | null>) | undefined;
    let fetchOverride: unknown;
    let timeoutOverride: unknown;

    try {
      baseUrl = options.baseUrl;
      getAccessToken = options.getAccessToken;
      fetchOverride = options.fetch;
      timeoutOverride = options.timeoutMs;
    } catch {
      throw new ApiTransportError('configuration');
    }

    if (fetchOverride !== undefined || timeoutOverride !== undefined) {
      throw new ApiTransportError('configuration');
    }

    return createNativeApiTransport({
      baseUrl,
      getAccessToken,
      invoke: (_command, { origin, operation, auth }) =>
        invoke('backend_request', { origin, operation, auth }),
    });
  }

  return createApiTransport(options);
}
