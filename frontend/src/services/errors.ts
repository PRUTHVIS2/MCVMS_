/** Sent when the server no longer accepts the login, for example after it was restarted with a new key. */
export const UNAUTHORIZED_EVENT = 'mcvms:unauthorized';

/** Error of a request; `status` is 0 when the server did not answer. */
export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

/** Turn an error answer into one plain sentence; `body` is the text of the answer. */
export function describeError(response: { status: number; statusText: string }, body: string): string {
  let detail: unknown;
  try {
    const json = JSON.parse(body);
    detail = json?.detail ?? json?.error;
  } catch {
    // not JSON, handled below
  }
  if (typeof detail === 'string' && detail) return detail;
  if (Array.isArray(detail)) {
    // Input checks answer with a list; the parts for programmers (loc, type) are left out.
    const texts = detail.map((d) => String(d?.msg ?? '').replace(/^Value error, /, '')).filter(Boolean);
    if (texts.length > 0) return texts.join('. ');
  }
  const message = (detail as { message?: unknown } | undefined)?.message;
  if (typeof message === 'string' && message) return message;
  if (response.status >= 500) {
    // The development server answers without any text when the backend is off; the backend itself always sends some.
    return body.trim()
      ? `The server had an internal error (${response.status}) and did not finish this. The backend window shows the cause.`
      : 'The server does not answer. Check that the backend is running.';
  }
  return `HTTP ${response.status}: ${response.statusText}`;
}
