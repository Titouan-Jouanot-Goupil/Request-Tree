import type { ReactNode } from "react";

/** Wrap every occurrence of any needle in <mark>.
 *
 * Matching is case-insensitive to line up with the server's search, and the
 * original casing of the text is preserved in the output. */
export function highlight(text: string, needles: string[]): ReactNode {
  const terms = needles.filter((n) => n.length > 0);
  if (terms.length === 0 || !text) return text;

  const haystack = text.toLowerCase();
  const parts: ReactNode[] = [];
  let cursor = 0;
  let key = 0;

  while (cursor < text.length) {
    let at = -1;
    let hit = "";
    for (const term of terms) {
      const found = haystack.indexOf(term.toLowerCase(), cursor);
      if (found !== -1 && (at === -1 || found < at)) {
        at = found;
        hit = term;
      }
    }
    if (at === -1) {
      parts.push(text.slice(cursor));
      break;
    }
    if (at > cursor) parts.push(text.slice(cursor, at));
    parts.push(
      <mark key={key++} className="hit">
        {text.slice(at, at + hit.length)}
      </mark>,
    );
    cursor = at + hit.length;
  }
  return parts;
}

interface Props {
  text: string;
  needles: string[];
}

export default function Highlight({ text, needles }: Props) {
  return <>{highlight(text, needles)}</>;
}
