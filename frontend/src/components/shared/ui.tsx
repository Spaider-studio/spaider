"use client";

export function Button(props: React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      {...props}
      className={`rounded-md border border-edge px-3 py-1.5 text-xs font-medium hover:bg-ink/5 disabled:opacity-40 ${props.className ?? ""}`}
    />
  );
}

/** For the one thing that a page is about. */
export const PRIMARY = "!border-main !bg-main !text-on hover:!border-main-strong hover:!bg-main-strong";

/** For a button that is chosen out of several. */
export const CHOSEN = "!border-main !bg-main/10 text-main";

export function ErrorNote({ message }: { message: string }) {
  return message ? (
    <p role="alert" className="mb-3 text-sm text-no">
      {message}
    </p>
  ) : null;
}

export function Empty({ children }: { children: React.ReactNode }) {
  return <p className="text-sm text-quiet">{children}</p>;
}

export function reason(error: unknown): string {
  return error instanceof Error ? error.message : "Something went wrong.";
}
