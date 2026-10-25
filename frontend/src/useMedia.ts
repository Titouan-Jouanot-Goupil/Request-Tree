import { useEffect, useState } from "react";

/** Whether a media query currently matches, kept live.
 *
 * Used for the few places where a phone needs different *behaviour* rather than
 * different styling: the two panes become one at a time, and the timeline's row
 * height changes, which the windowing maths has to know about because it
 * positions every row itself. */
export function useMedia(query: string): boolean {
  const [matches, setMatches] = useState(
    () => typeof window !== "undefined" && window.matchMedia(query).matches,
  );

  useEffect(() => {
    const list = window.matchMedia(query);
    const update = () => setMatches(list.matches);
    update();
    list.addEventListener("change", update);
    return () => list.removeEventListener("change", update);
  }, [query]);

  return matches;
}

/** The one breakpoint in the app. Keep it in step with styles.css. */
export const PHONE = "(max-width: 760px)";

export const useIsPhone = () => useMedia(PHONE);
