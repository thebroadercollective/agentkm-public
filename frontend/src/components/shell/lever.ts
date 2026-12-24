// Lever discovery for conversational Ask (session 141, API-CONTRACT v1 §1): GET /ask/languages carries
// `conversations: true` only when `[conversation].enabled` (v1.3 §7: the key is ABSENT with the lever off). Only an
// explicit `true` turns the conversation UI on; absent, false or any failure renders TODAY's single-turn pages
// (DESIGN §2.6, §9). One request per page
// load, shared by every caller (the shell's rail, Ask, Saved).
import { useEffect, useState } from "react";

import { getAnswerLanguages } from "../../api/endpoints";
import type { AnswerLanguages } from "../../api/types";

let response: Promise<AnswerLanguages> | null = null;
let cached: Promise<boolean> | null = null;
let known: boolean | null = null;

/** The GET /ask/languages response the lever was read from, shared so a lever-on page does not fetch it a second
 * time (review U-6). Rejects like the endpoint; a failure is not remembered. */
export function answerLanguagesShared(): Promise<AnswerLanguages> {
  if (!response) {
    const p = getAnswerLanguages();
    response = p;
    p.catch(() => {
      if (response === p) response = null;
    });
  }
  return response;
}

/** The lever, fetched once per page load (a failed fetch is retried by the next caller). Never rejects. */
export function conversationsLever(): Promise<boolean> {
  if (!cached) {
    cached = answerLanguagesShared()
      .then((r) => {
        known = r?.conversations === true;
        return known;
      })
      .catch(() => {
        // A failure (signed out, server down) is not remembered: the next caller asks again.
        cached = null;
        return false;
      });
  }
  return cached;
}

/** Tests only: forget the fetched value. */
export function resetConversationsLever(): void {
  response = null;
  cached = null;
  known = null;
}

/** `true` / `false` once known, `null` while the first request is in flight (or when `enabled` is false, e.g.
 * before sign-in). Callers render today's page for anything but `true`. */
export function useConversationsLever(enabled = true): boolean | null {
  const [value, setValue] = useState<boolean | null>(enabled ? known : null);
  useEffect(() => {
    if (!enabled) {
      setValue(null);
      return;
    }
    let cancelled = false;
    void conversationsLever().then((v) => {
      if (!cancelled) setValue(v);
    });
    return () => {
      cancelled = true;
    };
  }, [enabled]);
  return value;
}
