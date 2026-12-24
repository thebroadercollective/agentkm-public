// Side-by-side revision diff (Wave-5 minimal UI). Renders the structured line diff
// from GET /pages/{id}/diff?from=&to= (difflib SequenceMatcher opcodes): each hunk
// carries a tag (equal/insert/delete/replace) plus the a-side (from) and b-side (to)
// lines. Presentational — the parent fetches the DiffView.
//
// Wave-6a (Task A3) polish: an all-"equal" hunk set (the two revisions are
// identical) gets an explicit EmptyState instead of a wall of unhighlighted lines.
import { EmptyState } from "../components/ui/EmptyState";
import styles from "./RevisionDiff.module.css";

export interface DiffHunk {
  tag: "equal" | "insert" | "delete" | "replace";
  a_start: number;
  b_start: number;
  a: string[];
  b: string[];
}

export interface DiffView {
  page_id: string;
  from_rev: number;
  to_rev: number;
  hunks: DiffHunk[];
}

export interface RevisionDiffProps {
  diff: DiffView;
}

function sideClass(tag: DiffHunk["tag"], side: "a" | "b"): string {
  if (tag === "equal") return styles.equal;
  if (tag === "insert") return side === "b" ? styles.add : styles.blank;
  if (tag === "delete") return side === "a" ? styles.del : styles.blank;
  // replace: left removed, right added.
  return side === "a" ? styles.del : styles.add;
}

export function RevisionDiff({ diff }: RevisionDiffProps) {
  const hasChanges = diff.hunks.some((h) => h.tag !== "equal");
  return (
    <div className={styles.diff} aria-label={`diff rev ${diff.from_rev} to ${diff.to_rev}`}>
      <div className={styles.cols}>
        <div className={styles.col}>
          <h3>rev {diff.from_rev}</h3>
        </div>
        <div className={styles.col}>
          <h3>rev {diff.to_rev}</h3>
        </div>
      </div>
      {!hasChanges && (
        <EmptyState
          title="No differences"
          description={`rev ${diff.from_rev} and rev ${diff.to_rev} have identical markdown.`}
        />
      )}
      {diff.hunks.map((h, i) => {
        const rows = Math.max(h.a.length, h.b.length);
        return (
          <div key={i} className={styles.cols}>
            <div className={styles.col}>
              {Array.from({ length: rows }, (_, j) => (
                <pre key={j} className={sideClass(h.tag, "a")}>
                  {h.a[j] ?? ""}
                </pre>
              ))}
            </div>
            <div className={styles.col}>
              {Array.from({ length: rows }, (_, j) => (
                <pre key={j} className={sideClass(h.tag, "b")}>
                  {h.b[j] ?? ""}
                </pre>
              ))}
            </div>
          </div>
        );
      })}
    </div>
  );
}
