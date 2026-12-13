import { ApiError } from "@/lib/api";

/** What went wrong with a call from a client component, in a sentence. */
export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    return err.detail;
  }
  if (err instanceof Error && err.message) return err.message;
  return "Something went wrong. Try again.";
}

/** A failed call (or a form's own problem), announced to screen readers. */
export function FormAlert({ error }: { error: unknown }) {
  if (!error) return null;
  return (
    <p role="alert" className="mb-3 rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm">
      {errorMessage(error)}
    </p>
  );
}
