// The Ask composer (session 138 lane L-A): question field + answer-language drop-down (OI-780) + Ask.
// Two placements: "hero" (centred empty state) and "docked" (the bottom of the thread after the first ask —
// the chat convention, OI-789-ready: more turns simply stack above it).
import { type FormEvent, type KeyboardEvent, forwardRef, useEffect, useId, useRef } from "react";

import type { AnswerLanguage } from "../../api/types";
import { Spinner } from "../../components/ui";
import styles from "./Composer.module.css";
import { PlaceholderCycle, cycleLanguages } from "./PlaceholderCycle";

export interface ComposerProps {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  language: string;
  onLanguageChange: (code: string) => void;
  /** Supported answer languages (null while loading / unavailable: only Auto is offered). */
  languages: AnswerLanguage[] | null;
  busy: boolean;
  placement: "hero" | "docked";
  /** Session 141 (conversations): the drop-down's label — "This answer in" when it overrides the conversation's
   * language for one turn (DESIGN §4.5). Default: today's "Answer in". */
  languageLabel?: string;
}

/** The stable accessible name of the question field (OI-788: never the cycling text). */
export const COMPOSER_LABEL = "Ask the corpus";

export const Composer = forwardRef<HTMLTextAreaElement, ComposerProps>(function Composer(
  {
    value,
    onChange,
    onSubmit,
    language,
    onLanguageChange,
    languages,
    busy,
    placement,
    languageLabel = "Answer in",
  },
  ref,
) {
  const langId = useId();
  const hintId = useId();
  const innerRef = useRef<HTMLTextAreaElement | null>(null);

  // Auto-grow up to a cap (CSS max-height scrolls beyond it).
  useEffect(() => {
    const el = innerRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${el.scrollHeight}px`;
  }, [value]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!busy && value.trim()) onSubmit();
  };
  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      e.currentTarget.form?.requestSubmit();
    }
  };

  const cycle = cycleLanguages(languages ? languages.map((l) => l.code) : null);
  return (
    <form
      className={[styles.composer, placement === "hero" ? styles.hero : styles.docked].join(" ")}
      onSubmit={submit}
      aria-label="Ask a question"
    >
      <div className={styles.field}>
        <textarea
          ref={(el) => {
            innerRef.current = el;
            if (typeof ref === "function") ref(el);
            else if (ref) ref.current = el;
          }}
          className={styles.input}
          value={value}
          rows={placement === "hero" ? 3 : 1}
          aria-label={COMPOSER_LABEL}
          dir="auto"
          aria-describedby={hintId}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={onKeyDown}
        />
        <PlaceholderCycle languages={cycle} visible={value.length === 0} />
      </div>
      <div className={styles.bar}>
        <label className={styles.lang} htmlFor={langId}>
          <span className={styles.langLabel}>{languageLabel}</span>
          <select
            id={langId}
            className={styles.select}
            value={language}
            onChange={(e) => onLanguageChange(e.target.value)}
          >
            <option value="auto">Auto (question's language)</option>
            {(languages ?? []).map((l) => (
              <option key={l.code} value={l.code}>
                {l.native === l.name ? l.name : `${l.name} · ${l.native}`}
              </option>
            ))}
          </select>
        </label>
        {/* Review m14: the hint describes the field for assistive tech and stays visible on a phone. */}
        <span id={hintId} className={styles.hint}>
          Enter to ask · Shift+Enter for a new line
        </span>
        <button className={styles.submit} type="submit" disabled={busy || !value.trim()}>
          {busy && <Spinner size="sm" label="Answering" />}
          <span>{busy ? "Answering…" : "Ask"}</span>
        </button>
      </div>
    </form>
  );
});
