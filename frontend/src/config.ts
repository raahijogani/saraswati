/**
 * Saraswati Application Configuration
 *
 * The backend URL is a configuration placeholder for future integration
 * with the Dockerized / remote backend service, not an active connection.
 */
export const CONFIG = {
  backendUrl: import.meta.env.VITE_BACKEND_URL || "http://localhost:8000",
} as const;
