interface Props {
  size?: number;
  title?: string;
}

/** The mark: a dependency tree with one path highlighted.
 *
 * It is the picture the app draws — a root request at the top, the chain
 * running down to the request you selected, and a dependency branching off to
 * the side. Colours come from the same tokens the tree uses, so the logo and
 * the graph always agree. */
export default function Logo({ size = 22, title = "request-tree" }: Props) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      role="img"
      aria-label={title}
      className="logo"
    >
      {/* the dependency that branches off and does not lead to the target */}
      <path
        d="M16 6 L24 15.5 M24 16 L24 25.5"
        stroke="var(--text-faint)"
        strokeWidth="1.8"
        strokeLinecap="round"
        fill="none"
      />
      {/* the chain: root -> ... -> the selected request */}
      <path
        d="M16 6 L8 15.5 M8 16 L8 25.5"
        stroke="var(--spine)"
        strokeWidth="2.7"
        strokeLinecap="round"
        fill="none"
      />
      <circle cx="24" cy="16" r="2.7" fill="var(--text-faint)" />
      <circle cx="24" cy="26" r="2.7" fill="var(--text-faint)" />
      <circle cx="16" cy="5.8" r="3.3" fill="var(--spine)" />
      <circle cx="8" cy="16" r="3.3" fill="var(--spine)" />
      {/* the request you selected */}
      <circle cx="8" cy="26" r="4.2" fill="var(--accent)" />
    </svg>
  );
}
