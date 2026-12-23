import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { EvidencePanel } from "./Assessment.jsx";
import { scoreSegments } from "./ScoreBuildUp.jsx";

afterEach(cleanup);

// The shape of txn_003360: five indicators in the API's order, then a 20.1 bonus.
const INDICATORS = [
  { indicator: "Amount anomaly", points: 24.7, detail: "The amount is 7.40 standard deviations above average." },
  { indicator: "Category mismatch", points: 17.0, detail: "Gift cards is not a usual category." },
  { indicator: "Daily spend spike", points: 16.9, detail: "$1,152.93 was spent in 24 hours." },
  { indicator: "New category burst", points: 15.0, detail: "2 transactions in new categories within 6 hours." },
  { indicator: "Round amount", points: 10.0, detail: "The amount is an exact multiple of $500.00." },
];
const BREAKDOWN = {
  indicator_points: 83.6,
  compound_multiplier: 1.24,
  compound_bonus: 20.064,
  uncapped_score: 103.664,
  cap: 100,
  capped: true,
  cap_reason: null,
  max_score: 100,
  review_threshold: 30,
};
const ORDER = ["24.7", "20.1", "17.0", "16.9", "15.0", "10.0"];

function renderPanel(explanation = { status: "ready", data: EXPLAINED }) {
  const segments = scoreSegments(INDICATORS, BREAKDOWN);
  return render(
    <EvidencePanel
      assessment={{ score: 100, level: "critical", flagged: true, breakdown: BREAKDOWN, notTriggered: ["Velocity"] }}
      segments={segments}
      explanation={explanation}
    />,
  );
}

const EXPLAINED = {
  explanation: "The written explanation, from the detector output.",
  action: "Hold this transaction and contact the cardholder.",
  explanation_source: "template",
  explanation_parts: null,
};

const points = (text) => text.match(/(\d+\.\d) points?$/)[1];

describe("score build-up ordering", () => {
  it("orders every segment, the compound bonus included, by points, largest first", () => {
    const segments = scoreSegments(INDICATORS, BREAKDOWN);
    expect(segments.map((s) => s.points.toFixed(1))).toEqual(ORDER);
    expect(segments[1].label).toBe("Compound bonus");
    // Laid end to end in that order.
    for (let i = 1; i < segments.length; i++) {
      expect(segments[i].start).toBeCloseTo(segments[i - 1].start + segments[i - 1].width, 12);
    }
  });

  it("keeps the API's order for equal points", () => {
    const tied = scoreSegments(
      [
        { indicator: "First", points: 10, detail: "" },
        { indicator: "Second", points: 10, detail: "" },
      ],
      { ...BREAKDOWN, compound_bonus: 0, capped: false },
    );
    expect(tied.map((s) => s.label)).toEqual(["First", "Second"]);
  });

  it("uses the same order in the bar, the ranked list and the explanation", () => {
    renderPanel();
    const bar = screen.getAllByRole("button", { name: /points$/ }).map((b) => points(b.getAttribute("aria-label")));
    const list = within(screen.getByRole("list", { name: "Triggered indicators by points" }))
      .getAllByRole("listitem")
      .map((li) => li.querySelector(".ranked-value").textContent.replace(" points", ""));
    const lines = within(screen.getByRole("list", { name: "Points by indicator, largest first" }))
      .getAllByRole("listitem")
      .map((li) => points(li.textContent));
    expect(bar).toEqual(ORDER);
    expect(list).toEqual(ORDER);
    expect(lines).toEqual(ORDER);
  });
});

describe("score build-up labels", () => {
  it("shows a narrow segment's label only on hover or focus", () => {
    // jsdom has no layout, so no label fits: every label is hover or focus only.
    const { container } = renderPanel();
    const labels = () => container.querySelectorAll(".build-labels .build-label");
    expect(labels()).toHaveLength(0);
    const target = screen.getByRole("button", { name: "Round amount: 10.0 points" });
    fireEvent.mouseEnter(target);
    expect([...labels()].map((l) => l.textContent)).toEqual(["Round amount 10.0"]);
    fireEvent.mouseLeave(target);
    expect(labels()).toHaveLength(0);
    fireEvent.focus(target);
    expect([...labels()].map((l) => l.textContent)).toEqual(["Round amount 10.0"]);
    fireEvent.blur(target);
    expect(labels()).toHaveLength(0);
  });

  it("puts every label on one row", () => {
    const { container } = renderPanel();
    expect(container.querySelectorAll(".build-labels")).toHaveLength(1);
    expect(container.querySelector(".bar-leader")).toBeNull();
  });
});

describe("explanation", () => {
  it("opens with one summary sentence: score, level, how many indicators", () => {
    renderPanel();
    expect(screen.getByText("Scored 100.0, critical risk, from 5 indicators and a compound bonus.")).toBeTruthy();
    expect(screen.getByText("Amount anomaly adds 24.7 points")).toBeTruthy();
  });

  it("keeps the action visible and the full text behind Show details", () => {
    renderPanel();
    expect(screen.getByText(EXPLAINED.action).closest("[inert]")).toBeNull();
    const toggle = screen.getByRole("button", { name: "Show details" });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    for (const text of [EXPLAINED.explanation, INDICATORS[0].detail]) {
      expect(screen.getByText(text).closest("[inert]")).toBeTruthy();
    }
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText(EXPLAINED.explanation).closest("[inert]")).toBeNull();
    expect(screen.getByText(INDICATORS[0].detail).closest("[inert]")).toBeNull();
  });

  it("still offers the detector text when the written explanation fails", () => {
    renderPanel({ status: "error", error: { kind: "network", baseUrl: "x" }, retry: () => {} });
    fireEvent.click(screen.getByRole("button", { name: "Show details" }));
    expect(screen.getByText(INDICATORS[4].detail)).toBeTruthy();
  });

  it("says plainly when nothing was triggered", () => {
    render(
      <EvidencePanel
        assessment={{
          score: 0,
          level: "low",
          flagged: false,
          breakdown: { ...BREAKDOWN, indicator_points: 0, compound_bonus: 0, uncapped_score: 0, capped: false },
          notTriggered: [],
        }}
        segments={[]}
        explanation={{ status: "ready", data: EXPLAINED }}
      />,
    );
    expect(screen.getByText("Scored 0.0, low risk: no indicators were triggered.")).toBeTruthy();
  });
});
