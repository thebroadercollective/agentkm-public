import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ReviewPreview as PreviewData } from "../api/types";
import type { QueueItem } from "./ReviewQueue";
import type { DiffView } from "../pages/RevisionDiff";
import { ReviewPreview } from "./ReviewPreview";

afterEach(cleanup);

function noop() {
  /* no-op */
}

describe("ReviewPreview — entity_provisional", () => {
  const item: QueueItem = {
    item_id: "i1",
    kind: "entity_provisional",
    ref: { surface: "widget", language: "en" },
    impact: 3.1,
    status: "open",
  };
  const preview: PreviewData = {
    item_id: "i1",
    kind: "entity_provisional",
    ref: item.ref,
    entity: { entity_id: "e1", canonical_name: "Widget", claim_count: 4, aliases: ["thing"] },
    sample_claims: [{ claim_id: "c1", quote: "the widget is red", value_raw: "red" }],
  };

  it("renders the entity brief and sample claims", () => {
    render(
      <ReviewPreview
        item={item}
        preview={preview}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByText("Widget")).toBeTruthy();
    expect(screen.getByText(/4 claim/)).toBeTruthy();
    expect(screen.getByText(/thing/)).toBeTruthy();
    expect(screen.getByText(/the widget is red/)).toBeTruthy();
  });

  it("shows a spinner while the preview is still loading", () => {
    render(
      <ReviewPreview
        item={item}
        preview={null}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByRole("status", { name: /Loading preview/ })).toBeTruthy();
  });

  it("Accept/Reject/Defer call onDecide with the right action", () => {
    const onDecide = vi.fn();
    render(
      <ReviewPreview
        item={item}
        preview={preview}
        busy={false}
        onDecide={onDecide}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    fireEvent.click(screen.getByRole("button", { name: "Defer" }));
    expect(onDecide).toHaveBeenNthCalledWith(1, "accept");
    expect(onDecide).toHaveBeenNthCalledWith(2, "reject");
    expect(onDecide).toHaveBeenNthCalledWith(3, "defer");
  });

  it("busy disables the action buttons", () => {
    render(
      <ReviewPreview
        item={item}
        preview={preview}
        busy={true}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect((screen.getByRole("button", { name: "Accept" }) as HTMLButtonElement).disabled).toBe(
      true,
    );
  });

  it("surfaces an actionError as an alert", () => {
    render(
      <ReviewPreview
        item={item}
        preview={preview}
        busy={false}
        actionError="review item already decided"
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByRole("alert").textContent).toMatch(/already decided/);
  });
});

describe("ReviewPreview — entity_merge", () => {
  it("renders left and right entity briefs", () => {
    const item: QueueItem = {
      item_id: "i2",
      kind: "entity_merge",
      ref: { left_entity_id: "e-left", right_entity_id: "e-right", score: 0.91 },
      impact: 5.0,
      status: "open",
    };
    const preview: PreviewData = {
      item_id: "i2",
      kind: "entity_merge",
      ref: item.ref,
      left: { entity_id: "e-left", canonical_name: "Left Co", claim_count: 10, aliases: [] },
      right: { entity_id: "e-right", canonical_name: "Right Co", claim_count: 2, aliases: [] },
    };
    render(
      <ReviewPreview
        item={item}
        preview={preview}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByText("Left Co")).toBeTruthy();
    expect(screen.getByText("Right Co")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Accept" })).toBeTruthy();
  });
});

describe("ReviewPreview — entity_merge survivor status (OI-559)", () => {
  const baseItem: QueueItem = {
    item_id: "i3",
    kind: "entity_merge",
    ref: { left_entity_id: "e-left", right_entity_id: "e-surv" },
    impact: 5.0,
    status: "open",
  };
  function renderWith(preview: PreviewData, item: QueueItem = baseItem) {
    render(
      <ReviewPreview
        item={item}
        preview={preview}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
  }

  it("shows each side's current status", () => {
    renderWith({
      item_id: "i3",
      kind: "entity_merge",
      ref: baseItem.ref,
      left: {
        entity_id: "e-left",
        canonical_name: "Left Co",
        claim_count: 3,
        aliases: [],
        status: "active",
      },
      right: {
        entity_id: "e-surv",
        canonical_name: "Survivor Co",
        claim_count: 1,
        aliases: [],
        status: "provisional",
      },
      repointed: null,
    });
    expect(screen.getByText(/3 claim\(s\) · active/)).toBeTruthy();
    expect(screen.getByText(/1 claim\(s\) · provisional/)).toBeTruthy();
    expect(screen.queryByText(/re-pointed by cross-language coalesce/)).toBeNull();
  });

  it("flags a re-pointed item with the survivor's status at filing", () => {
    renderWith({
      item_id: "i3",
      kind: "entity_merge",
      ref: baseItem.ref,
      left: {
        entity_id: "e-left",
        canonical_name: "Left Co",
        claim_count: 3,
        aliases: [],
        status: "active",
      },
      right: {
        entity_id: "e-surv",
        canonical_name: "Survivor Co",
        claim_count: 1,
        aliases: [],
        status: "active",
      },
      repointed: {
        label: "re-pointed by cross-language coalesce",
        repointed_from: "e-abandoned",
        right_status_at_filing: "provisional",
      },
    });
    const flag = screen.getByTestId("repointed-flag");
    expect(flag.textContent).toMatch(/re-pointed by cross-language coalesce/);
    expect(flag.textContent).toMatch(/provisional at filing/);
    expect(flag.textContent).toMatch(/active now/);
  });

  it("renders a brief from an older API without a status field", () => {
    renderWith({
      item_id: "i3",
      kind: "entity_merge",
      ref: baseItem.ref,
      left: { entity_id: "e-left", canonical_name: "Left Co", claim_count: 3, aliases: [] },
      right: { entity_id: "e-surv", canonical_name: "Survivor Co", claim_count: 1, aliases: [] },
    });
    expect(screen.getByText("3 claim(s)")).toBeTruthy();
  });
});

describe("ReviewPreview — attribute_merge (OI-130)", () => {
  const item: QueueItem = {
    item_id: "am1",
    kind: "attribute_merge",
    ref: {
      winner_name: "potency vs VX",
      loser_name: "potency_vs_VX",
      arm: "trigram",
      direction: "arbitrary_id_order",
      similarity: 1,
      shared_entities: 2,
      tier: "REVIEW-CAREFULLY",
      review_flags: ["qualifier_tokens"],
    },
    impact: 1,
    status: "open",
  };
  const preview: PreviewData = {
    item_id: "am1",
    kind: "attribute_merge",
    ref: item.ref,
    winner_attribute: {
      attribute_id: "a-win",
      canonical_name: "potency vs VX",
      value_type: "quantity",
      canonical_unit: "mg",
      tolerance: {},
      status: "canonical",
    },
    loser_attribute: {
      attribute_id: "a-lose",
      canonical_name: "potency_vs_VX",
      value_type: "quantity",
      canonical_unit: "mg",
      tolerance: {},
      status: "proposed",
    },
    winner_value_samples: ["10 mg"],
    loser_value_samples: ["20 mg"],
    merge_impact: { claims_moved: 7, entities_affected: 2 },
  };

  it("renders both registry rows side by side with their observed values", () => {
    render(
      <ReviewPreview
        item={item}
        preview={preview}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByText("Keep (winner)")).toBeTruthy();
    expect(screen.getByText("Absorbed (loser)")).toBeTruthy();
    expect(screen.getByText(/10 mg/)).toBeTruthy();
    expect(screen.getByText(/20 mg/)).toBeTruthy();
  });

  it("surfaces the OI-172 screen verdict and the blast radius, not just the score", () => {
    render(
      <ReviewPreview
        item={item}
        preview={preview}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByText(/REVIEW-CAREFULLY/)).toBeTruthy();
    expect(screen.getByText(/arbitrary_id_order/)).toBeTruthy();
    expect(screen.getByText(/qualifier_tokens/)).toBeTruthy();
    expect(screen.getByText(/7 claim\(s\) across 2 entity\(ies\)/)).toBeTruthy();
  });

  it("shows the merge hint line (m accepts) and no batch-select hint", () => {
    render(
      <ReviewPreview
        item={item}
        preview={preview}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    const hint = screen.getByText(/a \/ enter accept/);
    expect(hint.textContent).toMatch(/m merge/);
    expect(hint.textContent).not.toMatch(/x select/);
  });

  it("Accept passes the swap_winner choice through onDecide (default false)", () => {
    const onDecide = vi.fn();
    render(
      <ReviewPreview
        item={item}
        preview={preview}
        busy={false}
        onDecide={onDecide}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    expect(onDecide).toHaveBeenCalledWith("accept", { swapWinner: false });

    fireEvent.click(screen.getByLabelText(/swap winner/));
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    expect(onDecide).toHaveBeenLastCalledWith("accept", { swapWinner: true });
  });

  it("reports every toggle change upward so the view's keyboard accept can honour it", () => {
    const onSwapWinnerChange = vi.fn();
    render(
      <ReviewPreview
        item={item}
        preview={preview}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
        onSwapWinnerChange={onSwapWinnerChange}
      />,
    );
    fireEvent.click(screen.getByLabelText(/swap winner/));
    expect(onSwapWinnerChange).toHaveBeenLastCalledWith(true);
    fireEvent.click(screen.getByLabelText(/swap winner/));
    expect(onSwapWinnerChange).toHaveBeenLastCalledWith(false);
  });

  it("a translation-arm item renders its direction, warns, and offers NO swap toggle", () => {
    const enItem: QueueItem = {
      ...item,
      item_id: "am2",
      ref: { ...item.ref, arm: "translation", direction: "language_policy_en_winner" },
    };
    render(
      <ReviewPreview
        item={enItem}
        preview={{ ...preview, ref: enItem.ref }}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByText(/language_policy_en_winner/)).toBeTruthy();
    expect(screen.getByText(/English row by language policy/)).toBeTruthy();
    expect(screen.queryByLabelText(/swap winner/)).toBeNull();
  });
});

describe("ReviewPreview — attribute_proposal", () => {
  it("renders the attribute brief and observed values", () => {
    const item: QueueItem = {
      item_id: "i3",
      kind: "attribute_proposal",
      ref: { surface: "pressure", value_type_guess: "quantity" },
      impact: 1.0,
      status: "open",
    };
    const preview: PreviewData = {
      item_id: "i3",
      kind: "attribute_proposal",
      ref: item.ref,
      attribute: {
        attribute_id: "a1",
        canonical_name: "pressure_rating",
        value_type: "quantity",
        canonical_unit: "MPa",
        tolerance: {},
        status: "provisional",
      },
      value_samples: ["5 MPa", "7 MPa"],
    };
    render(
      <ReviewPreview
        item={item}
        preview={preview}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByText("pressure_rating")).toBeTruthy();
    expect(screen.getByText("5 MPa")).toBeTruthy();
    expect(screen.getByText("7 MPa")).toBeTruthy();
  });
});

describe("ReviewPreview — supersession", () => {
  it("renders the pole claims", () => {
    const item: QueueItem = {
      item_id: "i4",
      kind: "supersession",
      ref: { basis: "doc_version" },
      impact: 2.0,
      status: "open",
    };
    const preview: PreviewData = {
      item_id: "i4",
      kind: "supersession",
      ref: item.ref,
      poles: [
        {
          claim_id: "c1",
          quote: "rated to 5 MPa",
          value_raw: "5 MPa",
          modality: "assertion",
          polarity: "positive",
          doc_id: "d1",
          doc_title: "Spec v1",
          authority_tier: 1,
          advisory: false,
        },
      ],
    };
    render(
      <ReviewPreview
        item={item}
        preview={preview}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByText(/rated to 5 MPa/)).toBeTruthy();
    expect(screen.getByText(/Spec v1/)).toBeTruthy();
    expect(screen.getByText(/tier 1/)).toBeTruthy();
  });

  it("N2: a negating pole and a negating sample claim show their display values", () => {
    // s147-n2: value_raw is the stored (R1-stripped) value; value_display is what a person must read
    const item: QueueItem = {
      item_id: "i5",
      kind: "supersession",
      ref: { basis: "doc_version" },
      impact: 2.0,
      status: "open",
    };
    const preview: PreviewData = {
      item_id: "i5",
      kind: "supersession",
      ref: item.ref,
      poles: [
        {
          claim_id: "c9",
          quote: "the pump is not certified",
          value_raw: "certified",
          value_display: "not certified",
          modality: "assertion",
          polarity: "negates",
          doc_id: "d1",
          doc_title: "Spec v2",
          authority_tier: 1,
          advisory: false,
        },
      ],
    };
    render(
      <ReviewPreview
        item={item}
        preview={preview}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByText("not certified")).toBeTruthy();
    expect(screen.queryByText("certified")).toBeNull(); // known-worse: the bare stored value
  });

  it("N2: a sample claim shows value_display when the API sends it", () => {
    const item: QueueItem = {
      item_id: "i6",
      kind: "entity_provisional",
      ref: { surface: "pump", language: "en" },
      impact: 1.0,
      status: "open",
    };
    const preview: PreviewData = {
      item_id: "i6",
      kind: "entity_provisional",
      ref: item.ref,
      entity: { entity_id: "e9", canonical_name: "Pump", claim_count: 1, aliases: [] },
      sample_claims: [
        {
          claim_id: "c1",
          quote: "the pump does not exceed 5 bar",
          value_raw: "5 bar",
          polarity: "negates",
          value_display: "not 5 bar",
        },
      ],
    };
    render(
      <ReviewPreview
        item={item}
        preview={preview}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByText("not 5 bar")).toBeTruthy();
    expect(screen.queryByText("5 bar")).toBeNull();
  });
});

describe("ReviewPreview — page_diff", () => {
  const diffGateItem: QueueItem = {
    item_id: "i5",
    kind: "page_diff",
    ref: { basis: "diff_gate", page_id: "p1", claim_set_hash: "h1", topic_slug: null },
    impact: 4.0,
    status: "open",
  };

  it("uses the a/enter publish, s keep hint (not the generic keymap)", () => {
    render(
      <ReviewPreview
        item={diffGateItem}
        preview={null}
        diffArtifact={{ status: "loading" }}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByText(/publish new revision/)).toBeTruthy();
    expect(screen.getByText(/keep prior/)).toBeTruthy();
    expect(screen.queryByText(/m merge/)).toBeNull();
  });

  it("renders a spinner while the diff artefact is loading", () => {
    render(
      <ReviewPreview
        item={diffGateItem}
        preview={null}
        diffArtifact={{ status: "loading" }}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByRole("status", { name: /Loading revision diff/ })).toBeTruthy();
    // Publish is disabled until the artefact resolves to "ready".
    expect(
      (screen.getByRole("button", { name: "Publish new revision" }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it("renders the side-by-side diff when the artefact is ready", () => {
    const diff: DiffView = {
      page_id: "p1",
      from_rev: 3,
      to_rev: 4,
      hunks: [
        { tag: "equal", a_start: 0, b_start: 0, a: ["same line"], b: ["same line"] },
        {
          tag: "replace",
          a_start: 1,
          b_start: 1,
          a: ["old value: 5 MPa"],
          b: ["new value: 7 MPa"],
        },
      ],
    };
    render(
      <ReviewPreview
        item={diffGateItem}
        preview={null}
        diffArtifact={{ status: "ready", diff }}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByText("rev 3")).toBeTruthy();
    expect(screen.getByText("rev 4")).toBeTruthy();
    expect(screen.getByText("old value: 5 MPa")).toBeTruthy();
    expect(screen.getByText("new value: 7 MPa")).toBeTruthy();
    expect(
      (screen.getByRole("button", { name: "Publish new revision" }) as HTMLButtonElement).disabled,
    ).toBe(false);
  });

  it("a lint-basis item shows the 422 remedy message, not a diff", () => {
    const lintItem: QueueItem = {
      ...diffGateItem,
      item_id: "i6",
      ref: { basis: "lint", page_id: "p2", claim_set_hash: "h2", topic_slug: "seals" },
    };
    render(
      <ReviewPreview
        item={lintItem}
        preview={null}
        diffArtifact={{
          status: "unavailable",
          reason:
            "Citation-lint failure: no revision was committed — publishing would return 422. Use keep-prior.",
        }}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByText(/422/)).toBeTruthy();
    expect(screen.getByText(/keep-prior/)).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
  });

  // OI-94: PageDiffBody rendered every non-lint basis as "Diff-gate flag".
  it("an overview_degraded item is labelled as an overflow, not a diff-gate flag", () => {
    const overflowItem: QueueItem = {
      ...diffGateItem,
      item_id: "i7",
      ref: {
        basis: "overview_degraded",
        page_id: "p3",
        claim_set_hash: "h3",
        topic_slug: "pumps",
      },
    };
    render(
      <ReviewPreview
        item={overflowItem}
        preview={null}
        diffArtifact={{ status: "unavailable", reason: "Overview degraded (OI-92): …" }}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByText(/Overview degraded \(regen overflow\)/)).toBeTruthy();
    expect(screen.queryByText(/Diff-gate flag/)).toBeNull();
    // Nothing to publish: the action must stay disabled.
    expect(
      (screen.getByRole("button", { name: "Publish new revision" }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it("surfaces a stale-revision 409 via actionError", () => {
    render(
      <ReviewPreview
        item={diffGateItem}
        preview={null}
        diffArtifact={{
          status: "ready",
          diff: { page_id: "p1", from_rev: 3, to_rev: 4, hunks: [] },
        }}
        busy={false}
        actionError="stale page_diff: flagged revision 4 is older than the page's current published revision 5"
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByRole("alert").textContent).toMatch(/stale page_diff/);
  });

  it("Publish and Keep prior invoke their callbacks", () => {
    const onPublish = vi.fn();
    const onKeep = vi.fn();
    render(
      <ReviewPreview
        item={diffGateItem}
        preview={null}
        diffArtifact={{
          status: "ready",
          diff: { page_id: "p1", from_rev: 3, to_rev: 4, hunks: [] },
        }}
        busy={false}
        onDecide={noop}
        onPublish={onPublish}
        onKeep={onKeep}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Publish new revision" }));
    fireEvent.click(screen.getByRole("button", { name: "Keep prior" }));
    expect(onPublish).toHaveBeenCalledTimes(1);
    expect(onKeep).toHaveBeenCalledTimes(1);
  });
});

describe("ReviewPreview entity names (Farsi DESIGN §2.10 item 3)", () => {
  it("the entity name is dir=auto", () => {
    const item: QueueItem = {
      item_id: "i1",
      kind: "entity_provisional",
      ref: { surface: "تهران", language: "fa" },
      impact: 1,
      status: "open",
    };
    render(
      <ReviewPreview
        item={item}
        preview={{
          item_id: "i1",
          kind: "entity_provisional",
          ref: item.ref,
          entity: { entity_id: "e1", canonical_name: "تهران", claim_count: 1, aliases: [] },
          sample_claims: [],
        }}
        busy={false}
        onDecide={noop}
        onPublish={noop}
        onKeep={noop}
      />,
    );
    expect(screen.getByText("تهران").getAttribute("dir")).toBe("auto");
  });
});
