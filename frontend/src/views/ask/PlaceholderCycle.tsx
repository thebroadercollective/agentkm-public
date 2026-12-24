// OI-788: the composer's placeholder — a constant "Ask the corpus… / " and a translation of it that cycles
// through the supported languages every 4 s with a quick fade. A native `placeholder` cannot animate part of
// its text, so this is an overlay the composer shows only while the field is empty. Static under
// prefers-reduced-motion; pauses while the tab is hidden; aria-hidden (the textarea keeps one stable
// aria-label, so screen readers never re-announce it).
import { useEffect, useState } from "react";

import styles from "./PlaceholderCycle.module.css";

/** "Ask the corpus…" per language (endonym-side wording; reviewed against each language's usual UI register). */
export const ASK_TRANSLATIONS: Record<string, string> = {
  ru: "Задайте вопрос корпусу…",
  zh: "向语料库提问…",
  es: "Pregunte al corpus…",
  de: "Den Korpus befragen…",
  fr: "Interroger le corpus…",
  // NEEDS NATIVE CHECK (Farsi DESIGN §2.10 item 6): not yet signed off by a native reader.
  fa: "از مجموعه اسناد بپرسید…",
};

export const DEFAULT_CYCLE = ["ru", "zh", "es"];
export const CYCLE_MS = 4000;
const FADE_MS = 220;

/** The translations to cycle: the supported answer languages (GET /ask/languages) we have a phrase for,
 * English excluded (it is the constant part). Falls back to ru/zh/es before the list loads. */
export function cycleLanguages(codes: string[] | null): string[] {
  const list = (codes ?? DEFAULT_CYCLE).filter((c) => c !== "en" && ASK_TRANSLATIONS[c]);
  return list.length > 0 ? list : DEFAULT_CYCLE;
}

function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

export interface PlaceholderCycleProps {
  languages: string[];
  /** The overlay is shown (field empty). The cycle pauses while hidden. */
  visible: boolean;
}

export function PlaceholderCycle({ languages, visible }: PlaceholderCycleProps) {
  const [index, setIndex] = useState(0);
  const [fading, setFading] = useState(false);
  const reduced = prefersReducedMotion();
  const count = languages.length;

  useEffect(() => {
    if (!visible || reduced || count < 2) return;
    let fadeTimer: number | undefined;
    const tick = window.setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      setFading(true);
      fadeTimer = window.setTimeout(() => {
        setIndex((i) => (i + 1) % count);
        setFading(false);
      }, FADE_MS);
    }, CYCLE_MS);
    return () => {
      window.clearInterval(tick);
      if (fadeTimer !== undefined) window.clearTimeout(fadeTimer);
    };
  }, [visible, reduced, count]);

  if (!visible) return null;
  const code = languages[index % Math.max(1, count)] ?? "ru";
  return (
    <span className={styles.overlay} aria-hidden="true" data-testid="ask-placeholder">
      <span className={styles.constant}>Ask the corpus… / </span>
      <span
        className={[styles.cycle, fading ? styles.out : ""].filter(Boolean).join(" ")}
        lang={code}
        dir="auto"
        data-lang={code}
      >
        {ASK_TRANSLATIONS[code]}
      </span>
    </span>
  );
}
