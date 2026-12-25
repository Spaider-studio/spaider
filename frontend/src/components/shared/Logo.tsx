/** The web, and the one knot in it that waits for a person. */
export default function Logo({ className }: { className?: string }) {
  return (
    <svg aria-hidden="true" viewBox="-1 -1 52 50" className={className} fill="none">
      <path
        d="M24 24V2M24 24 43.1 13M24 24 43.1 35M24 24V46M24 24 4.9 35M24 24 4.9 13M24 4Q30.5 12.7 41.3 14 37 24 41.3 34 30.5 35.3 24 44 17.5 35.3 6.7 34 11 24 6.7 14 17.5 12.7 24 4"
        stroke="currentColor"
        strokeWidth="2.4"
        strokeLinejoin="round"
        strokeLinecap="round"
      />
      <circle cx="41.3" cy="14" r="6.6" fill="var(--logo-dot)" />
    </svg>
  );
}
