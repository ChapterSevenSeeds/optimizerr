import { Alert } from "@mantine/core";

/** Shows why a request failed. Renders nothing when there is no error. */
export default function ErrorAlert({ error }: { error: unknown }) {
  if (!error) {
    return null;
  }
  return <Alert color="red">{getErrorMessage(error)}</Alert>;
}

function getErrorMessage(error: unknown): string {
  // The API client throws the response, with FastAPI's error body in `error`.
  const detail = (error as { error?: { detail?: unknown } }).error?.detail;
  if (typeof detail === "string") {
    return detail;
  }
  if (Array.isArray(detail)) {
    return detail.map((item: { loc: string[]; msg: string }) => `${item.loc.at(-1)}: ${item.msg}`).join("; ");
  }
  return error instanceof Error ? error.message : "The request failed";
}
