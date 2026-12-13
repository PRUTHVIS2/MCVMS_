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
