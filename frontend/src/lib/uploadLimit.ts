const configuredLimit = Number(import.meta.env.VITE_MAX_UPLOAD_MB)

/** Must match MAX_UPLOAD_MB for the environment serving this frontend. */
export const MAX_UPLOAD_MB = Number.isFinite(configuredLimit) && configuredLimit > 0
  ? configuredLimit
  : 500
