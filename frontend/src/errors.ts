export function getErrorMessage(error: unknown): string {
  if (error && typeof error === "object") {
    const candidate = error as {
      detail?: unknown;
      message?: string;
      error?: { detail?: unknown };
    };
    const detail = candidate.detail ?? candidate.error?.detail;
    if (typeof detail === "string") {
      return detail;
    }
    if (Array.isArray(detail)) {
      const messages = detail
        .map((item) => {
          if (item && typeof item === "object" && "msg" in item) {
            return String((item as { msg: unknown }).msg);
          }
          return String(item);
        })
        .join("; ");
      if (messages) {
        return messages;
      }
    }
    if (typeof candidate.message === "string" && candidate.message.length > 0) {
      return candidate.message;
    }
  }
  return String(error);
}
