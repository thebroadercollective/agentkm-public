// Inspector empty state: what the page is for, plus the caller's recent questions
// (GET /traces?mine=1, B2). A server without the route (404) or any error shows a quiet note.
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { listRecentTraces } from "../../api/endpoints";
import type { RecentTrace } from "../../api/types";
import { Spinner } from "../ui";
import styles from "./RecentTraces.module.css";

function fmtWhen(ts: string): string {
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString("en-GB", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function RecentTraces() {
  const [items, setItems] = useState<RecentTrace[] | null>(null);
  const [unavailable, setUnavailable] = useState(false);

  useEffect(() => {
    let cancelled = false;
    listRecentTraces(20)
      .then((rows) => {
        if (cancelled) return;
        setItems(Array.isArray(rows) ? rows : []);
      })
      .catch(() => {
        if (cancelled) return;
        setUnavailable(true);
        setItems([]);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <div className={styles.wrap}>
      <div className={styles.intro}>
        <h2 className={styles.h2}>Why did the system answer that way?</h2>
        <p>
          Every answer leaves a trace. Open one to see the question and the delivered answer, then
          the retrieval behind it step by step: how the question was routed, what each search arm
          found, how the reranker scored the passages against the relevance floor, what reached the
          composer, and how its checks went.
        </p>
        <p className={styles.muted}>
          Open a trace from an answer&apos;s Inspect action, paste a trace ID above, or pick one of
          your recent questions.
        </p>
      </div>
      <section className={styles.recent} aria-labelledby="recent-traces-heading">
        <h3 id="recent-traces-heading" className={styles.h3}>
          Your recent questions
        </h3>
        {items === null && <Spinner label="Loading recent questions" />}
        {items !== null && items.length === 0 && (
          <p className={styles.muted}>
            {unavailable
              ? "Recent questions are not available from this server."
              : "No questions yet. Ask one and its trace will appear here."}
          </p>
        )}
        {items !== null && items.length > 0 && (
          <ul className={styles.list}>
            {items.map((t) => (
              <li key={t.trace_id}>
                <Link
                  className={t.has_answer === false ? styles.itemNoAnswer : styles.item}
                  to={`/inspector/${encodeURIComponent(t.trace_id)}`}
                >
                  <span className={styles.query}>{t.query}</span>
                  <span className={styles.when}>
                    {fmtWhen(t.ts)}
                    {t.has_answer === false ? " · no answer" : ""}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
