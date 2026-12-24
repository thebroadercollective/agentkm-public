import { describe, expect, it } from "vitest";

import {
  COVERAGE_HEADS,
  EMPTY_ANSWER_NOTE,
  FLAG_NOTE,
  citeIdSet,
  displayAnswer,
  isNoEvidence,
  markedCiteIds,
  splitCoverage,
  stripSourcing,
  toCopyMarkdown,
  toCopyText,
} from "./answerText";

// Synthetic answers (no corpus text) in each first-class language. Each body cites a knowledge PAGE ([1], the
// synthesis path numbers pages first) and document CHUNKS ([2], [3]); the coverage lines are rendered from the
// real coverage.py COVERAGE_TEMPLATES shapes ("> ℹ " + template).
const PC = { coverage: { used: [] } } as Record<string, unknown>;

const FIXTURES = {
  en: {
    body: "## Overview\n\nThe pump is rated at 16 bar [1]. It was revised in 2019 [2][3].\n\n- Seals are replaced yearly [3].",
    coverage:
      "> ℹ Coverage: 2 documents used; 1 more represented in the fact table; 0 more matched above the relevance floor and were not read. The search examined 40 passages from 9 documents.",
    copyMd:
      "## Overview\n\nThe pump is rated at 16 bar. It was revised in 2019.\n\n- Seals are replaced yearly.",
    copyText:
      "Overview\n\nThe pump is rated at 16 bar. It was revised in 2019.\n\n• Seals are replaced yearly.",
  },
  ru: {
    body: "Насос рассчитан на 16 бар [1]. Его пересмотрели в 2019 году [2], а затем снова [3].",
    coverage:
      "> ℹ Охват: использовано документов: 2; ещё 0 прошли порог релевантности, но не были прочитаны. Поиск просмотрел фрагментов: 12 из документов: 3.",
    copyMd: "Насос рассчитан на 16 бар. Его пересмотрели в 2019 году, а затем снова.",
    copyText: "Насос рассчитан на 16 бар. Его пересмотрели в 2019 году, а затем снова.",
  },
  zh: {
    body: "该泵的额定压力为 16 巴[1]。它于 2019 年修订[2][3]。",
    coverage:
      "> ℹ 覆盖范围：使用了 2 份文档；另有 0 份超过相关性阈值但未被阅读。检索共查看了来自 3 份文档的 12 个段落。",
    copyMd: "该泵的额定压力为 16 巴。它于 2019 年修订。",
    copyText: "该泵的额定压力为 16 巴。它于 2019 年修订。",
  },
  es: {
    body: "La bomba está **clasificada** a 16 bar [1]. Se revisó en 2019 [2] y en 2021 [3].",
    coverage:
      "> ℹ Cobertura: 2 documentos utilizados; 0 más superaron el umbral de relevancia y no se leyeron. La búsqueda examinó 12 pasajes de 3 documentos.",
    copyMd: "La bomba está **clasificada** a 16 bar. Se revisó en 2019 y en 2021.",
    copyText: "La bomba está clasificada a 16 bar. Se revisó en 2019 y en 2021.",
  },
} as const;

describe("splitCoverage mirrors coverage.split_coverage_line", () => {
  for (const [lang, f] of Object.entries(FIXTURES)) {
    it(`splits the ${lang} coverage line off the body`, () => {
      const md = `${f.body}\n\n${f.coverage}`;
      const out = splitCoverage(md, PC);
      expect(out.body).toBe(f.body);
      expect(out.coverage).toBe(f.coverage.slice("> ℹ ".length));
    });
  }

  it("splits the German template too", () => {
    const line =
      "> ℹ Abdeckung: 1 Dokumente verwendet; 0 weitere lagen über der Relevanzschwelle und wurden nicht gelesen. Die Suche hat 3 Passagen aus 1 Dokumenten geprüft.";
    expect(splitCoverage(`A [1].\n\n${line}`, PC).body).toBe("A [1].");
  });

  it("a line alone is all coverage", () => {
    expect(splitCoverage(FIXTURES.en.coverage, PC)).toEqual({
      body: "",
      coverage: FIXTURES.en.coverage.slice(4),
    });
  });

  it("does not split without a coverage record (stored answer, lever off)", () => {
    const md = `${FIXTURES.en.body}\n\n${FIXTURES.en.coverage}`;
    expect(splitCoverage(md, {}).coverage).toBeNull();
    expect(splitCoverage(md, null).coverage).toBeNull();
  });

  it("splits by shape when the post_check is unknown (live final event)", () => {
    const md = `${FIXTURES.en.body}\n\n${FIXTURES.en.coverage}`;
    expect(splitCoverage(md).body).toBe(FIXTURES.en.body);
  });

  it("does not split a line joined without a blank line, or a non-last line", () => {
    expect(splitCoverage(`${FIXTURES.en.body}\n${FIXTURES.en.coverage}`, PC).coverage).toBeNull();
    expect(splitCoverage(`${FIXTURES.en.coverage}\n\nTail.`, PC).coverage).toBeNull();
  });

  it("does not split a lookalike with an unknown head", () => {
    expect(splitCoverage("Body.\n\n> ℹ Note: something", PC).coverage).toBeNull();
  });
});

describe("displayAnswer (OI-778)", () => {
  it("drops the flag notice but keeps the rest of a flagged answer", () => {
    const md = `Kept sentence [1].\n\n${FLAG_NOTE}\n\n${FIXTURES.en.coverage}`;
    const out = displayAnswer(md, PC);
    expect(out.body).toBe("Kept sentence [1].");
    expect(out.coverage).not.toBeNull();
  });

  it("keeps the empty-answer note (it is the answer, not a draft-failure notice)", () => {
    const md = "> ⚠ The generated answer contained no verifiable statement.";
    expect(displayAnswer(md, {}).body).toBe(md);
  });
});

describe("copy formats (OI-786)", () => {
  for (const [lang, f] of Object.entries(FIXTURES)) {
    it(`Copy Markdown strips [n], the coverage line and nothing else (${lang})`, () => {
      const md = `${f.body}\n\n${f.coverage}`;
      const out = toCopyMarkdown(md, PC);
      expect(out).toBe(f.copyMd);
      expect(out).not.toMatch(/\[\d+\]/);
      expect(out).not.toContain("ℹ");
    });
    it(`Copy text is plain text without sourcing (${lang})`, () => {
      const md = `${f.body}\n\n${f.coverage}`;
      expect(toCopyText(md, PC)).toBe(f.copyText);
    });
  }

  it("strips tension-callout source markers and keeps the callout text", () => {
    const md =
      "Values differ [2].\n\n> ⚖ **Conflicting sources:** rated pressure\n> - **16 bar** — Manual, authority tier 1 [[claim:abc]]\n> - [[claim:def]]";
    const out = toCopyMarkdown(md, {});
    expect(out).not.toContain("[[claim:");
    expect(out).toContain("> ⚖ **Conflicting sources:** rated pressure");
    expect(out).toContain("> - **16 bar** — Manual, authority tier 1");
    expect(toCopyText(md, {})).toContain("⚖ Conflicting sources: rated pressure");
  });

  it("never copies the flag notice", () => {
    expect(toCopyMarkdown(`A [1].\n\n${FLAG_NOTE}`, {})).toBe("A.");
  });

  it("strips multi-digit marks and leaves code untouched", () => {
    expect(stripSourcing("Array `a[1]` and x [12].")).toBe("Array `a[1]` and x.");
    expect(stripSourcing("```\nb[2]\n```\nText [2].")).toBe("```\nb[2]\n```\nText.");
  });

  it("turns a table into tab-separated rows", () => {
    const md = "| Size | Count |\n| --- | ---: |\n| 7 nm | 3 [2] |";
    expect(toCopyText(md, {})).toBe("Size\tCount\n7 nm\t3");
  });
});

// Session 138 lane L-FIX (frontend review m7 / M4 / M2).
describe("delivered-cite-aware copy (review m7)", () => {
  it("strips only delivered cite marks when the list is known", () => {
    expect(stripSourcing("In [2024] it rose [1].", new Set([1]))).toBe("In [2024] it rose.");
    expect(toCopyText("Built [2024], rated [1][3].", {}, new Set([1, 3]))).toBe(
      "Built [2024], rated.",
    );
  });

  it("strips every [n] when the list is unknown (older answer: every [n] renders as a mark)", () => {
    expect(stripSourcing("In [2024] it rose [1].", null)).toBe("In it rose.");
    expect(stripSourcing("In [2024] it rose [1].")).toBe("In it rose.");
  });

  it("citeIdSet: null for an unknown list", () => {
    expect(citeIdSet(null)).toBeNull();
    expect([...(citeIdSet([{ cite_id: 2 }, { cite_id: 5 }]) ?? [])]).toEqual([2, 5]);
  });
});

describe("markedCiteIds (review M4)", () => {
  it("collects the [n] the prose marks, never inside code", () => {
    const md =
      "A [1] and [3][4].\n\n`x [9]`\n\n```\ny [8]\n```\n\n| a | b [5] |\n|---|---|\n| c | d |";
    expect([...markedCiteIds(md)].sort((a, b) => a - b)).toEqual([1, 3, 4, 5]);
  });
});

describe("isNoEvidence (review M2)", () => {
  it("is true for an empty selection, the zero-assertion note, or zero citations", () => {
    expect(isNoEvidence("anything", [{}], { empty_selection: true })).toBe(true);
    expect(
      isNoEvidence("The corpus does not contain information that answers this question.", null),
    ).toBe(true);
    // Strings review F5 (session 142 lane fa-ui, D-22): the fa sentence of ask.py EMPTY_SELECTION_ANSWER, decided by
    // the text match alone (no stored flag, citations null). NEEDS NATIVE CHECK.
    expect(isNoEvidence("در مجموعه اسناد، اطلاعاتی برای پاسخ به این پرسش وجود ندارد.", null)).toBe(
      true,
    );
    // Known-worse: the same sentence one code point off is not the template.
    expect(isNoEvidence("در مجموعه اسناد اطلاعاتی برای پاسخ به این پرسش وجود ندارد.", null)).toBe(
      false,
    );
    expect(isNoEvidence(`Some text.\n\n${EMPTY_ANSWER_NOTE}`, [{}])).toBe(true);
    expect(isNoEvidence("Rated 16 bar [1].", [])).toBe(true);
    // NEW-1: a tension-only answer with zero delivered citations is evidence, not "no answer".
    expect(
      isNoEvidence(
        "> ⚖ **Conflicting sources:** rated pressure\n> - [[claim:c-1]]\n> - [[claim:c-2]]",
        [],
      ),
    ).toBe(false);
  });

  it("is false for an ordinary cited answer (incl. a flagged one) and an older one with null citations", () => {
    expect(isNoEvidence("Rated 16 bar [1].", [{}], { ok: false })).toBe(false);
    expect(isNoEvidence("Rated 16 bar [1].", null, undefined)).toBe(false);
  });
});

describe("Persian / Arabic-Indic digit marks (Farsi DESIGN §2.10 item 4)", () => {
  it("markedCiteIds reads [۱] and [١٢] as cite ids 1 and 12", () => {
    expect(Array.from(markedCiteIds("الف [۱] ب [١٢] `[۳]`")).sort((a, b) => a - b)).toEqual([
      1, 12,
    ]);
  });

  it("the copy formats strip delivered Persian-digit marks and keep undelivered ones", () => {
    expect(toCopyMarkdown("جمله [۱] و [۲۰۲۴].", undefined, new Set([1]))).toBe("جمله و [۲۰۲۴].");
    expect(toCopyText("جمله [۲].", undefined, null)).toBe("جمله.");
  });
});

// Session 141 integration I3: a consolidated turn ends with Consolidate's conversation-coverage line
// (coverage.py CONVERSATION_COVERAGE_TEMPLATES, rendered with cited=2, total=4). Its post_check carries
// `consolidated: true` and no `coverage` record (km.conversation.turn._consolidate).
const CONV_LINES = {
  en: "> ℹ Conversation coverage: this consolidation cites 2 of the 4 sources cited in the conversation.",
  ru: "> ℹ Охват беседы: в этом сводном ответе процитировано источников: 2 из 4, процитированных в беседе.",
  zh: "> ℹ 对话覆盖：本汇总引用了对话中引用的 4 个来源中的 2 个。",
  de: "> ℹ Gesprächsabdeckung: Diese Zusammenfassung zitiert 2 der 4 im Gespräch zitierten Quellen.",
  es: "> ℹ Cobertura de la conversación: esta consolidación cita 2 de las 4 fuentes citadas en la conversación.",
  // Session 142 lane fa-ui (OI-860). NEEDS NATIVE CHECK. \u200c is the half-space; the line is the rendered
  // coverage.py template (pinned against it by tests/unit/retrieval/test_coverage_heads_frontend_pin.py).
  fa: "> ℹ پوشش گفت\u200cوگو: این جمع\u200cبندی به 2 منبع از 4 منبع ذکرشده در گفت\u200cوگو استناد می\u200cکند.",
} as const;

describe("a consolidated turn's conversation-coverage line", () => {
  const PC_CONS = { consolidated: true, ok: true } as Record<string, unknown>;
  for (const [lang, line] of Object.entries(CONV_LINES)) {
    it(`is split off a stored and a live ${lang} consolidation and never copied`, () => {
      const md = `## A\n\nRated 16 bar [1].\n\n${line}`;
      for (const pc of [PC_CONS, undefined]) {
        const out = splitCoverage(md, pc);
        expect(out.body).toBe("## A\n\nRated 16 bar [1].");
        expect(out.coverage).toBe(line.slice("> ℹ ".length));
      }
      expect(toCopyMarkdown(md, PC_CONS, new Set([1]))).toBe("## A\n\nRated 16 bar.");
    });
  }

  it("is not split without a record that code appended it", () => {
    const md = `Rated 16 bar [1].\n\n${CONV_LINES.en}`;
    for (const pc of [null, {}, { consolidated: false }]) {
      expect(splitCoverage(md, pc as Record<string, unknown> | null).coverage).toBeNull();
    }
  });
});

// Session 142 lane fa-ui (OI-860): the heading pin. The fa conversation head joins the list; every earlier head
// keeps its bytes and its place (the Python pins compare the list with coverage.py; this one freezes the order,
// which rtl.test.tsx relies on: the first Arabic-script entry is the fa ANSWER head).
describe("COVERAGE_HEADS", () => {
  const BEFORE_FA_CONVERSATION = [
    "Coverage:",
    "Охват:",
    "覆盖范围：",
    "Abdeckung:",
    "Cobertura:",
    "پوشش:",
    "Conversation coverage:",
    "Охват беседы:",
    "对话覆盖：",
    "Gesprächsabdeckung:",
    "Cobertura de la conversación:",
  ];
  const FA_CONVERSATION = "پوشش گفت\u200cوگو:";

  it("keeps the eleven earlier heads byte for byte and in order, and ends with the fa conversation head", () => {
    expect([...COVERAGE_HEADS]).toEqual([...BEFORE_FA_CONVERSATION, FA_CONVERSATION]);
    expect(new Set(COVERAGE_HEADS).size).toBe(COVERAGE_HEADS.length);
  });

  it("the fa conversation head carries its half-space and is not the fa answer head", () => {
    expect(FA_CONVERSATION.includes("\u200c")).toBe(true);
    expect(FA_CONVERSATION.length).toBe("پوشش گفتوگو:".length + 1);
    expect(FA_CONVERSATION.startsWith("پوشش:")).toBe(false);
    expect("پوشش:".startsWith(FA_CONVERSATION)).toBe(false);
  });

  it("a fa conversation line WITHOUT the half-space is not taken for the code-written line", () => {
    // Known-worse: the same sentence with U+200C dropped from the head is not what coverage.py writes.
    const worse = CONV_LINES.fa.replace("گفت\u200cوگو:", "گفتوگو:");
    expect(worse).not.toBe(CONV_LINES.fa);
    const md = `پاسخ [1].\n\n${worse}`;
    expect(splitCoverage(md, { consolidated: true })).toEqual({ body: md, coverage: null });
    expect(splitCoverage(md, undefined)).toEqual({ body: md, coverage: null });
  });

  it("the fa answer line and the fa conversation line each split by their own head", () => {
    const answer = "> ℹ پوشش: 2 سند به کار رفت.";
    expect(splitCoverage(`پاسخ [1].\n\n${answer}`, { coverage: {} }).coverage).toBe(
      answer.slice("> ℹ ".length),
    );
    expect(splitCoverage(`پاسخ [1].\n\n${CONV_LINES.fa}`, { consolidated: true }).coverage).toBe(
      CONV_LINES.fa.slice("> ℹ ".length),
    );
  });
});
