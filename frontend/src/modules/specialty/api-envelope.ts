/**
 * The specialty API answers `SuccessResponse`, i.e. `{ "data": <payload> }`.
 * The hooks used to hand that envelope to the pages, which then read fields
 * off the wrapper (`book.title` was always undefined). `unwrapData` returns
 * the payload when the body is exactly an envelope (a plain object whose only
 * key is `data`) and leaves anything else -- blobs, bare payloads -- as is.
 */
export function unwrapData<T>(body: T | { data: T }): T {
  if (
    body !== null &&
    typeof body === "object" &&
    Object.getPrototypeOf(body) === Object.prototype &&
    Object.keys(body).length === 1 &&
    "data" in body
  ) {
    return (body as { data: T }).data;
  }
  return body as T;
}
