import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../api.js", () => ({ listTransactions: vi.fn() }));

import { listTransactions } from "../api.js";
import { MIN_GAP, ORBIT, activeArc, angleFor, mostUnusual, orbitPoints, radiusFor } from "./orbit.js";
import OrbitView from "./OrbitView.jsx";

afterEach(cleanup);

// The worked example in DESIGN.md: txn_003360, $500.00 at 15:16, score 100.0.
const TXN_003360 = {
  transaction_id: "txn_003360", user_id: "user_017", amount: 500, merchant: "Prepaid Card Kiosk",
  category: "Gift cards", timestamp: "2026-11-16T15:16:28", city: "Los Angeles", state: "CA",
  risk_score: 100, risk_level: "critical", flagged_for_review: true, indicator_count: 5,
};
const normal = (n, hour, score = 0, level = "low") => ({
  ...TXN_003360, transaction_id: `txn_00${4000 + n}`, amount: 40 + n,
  timestamp: `2026-12-0${(n % 9) + 1}T${String(hour).padStart(2, "0")}:30:00`, risk_score: score,
  risk_level: level, flagged_for_review: score >= 30,
});

describe("the orbit mapping", () => {
  it("places txn_003360 at 229 degrees on the outer edge", () => {
    expect(angleFor(TXN_003360.timestamp)).toBeCloseTo((15 + 16 / 60) * 15, 6); // 229.0
    expect(radiusFor(100)).toBe(ORBIT.edge);
    expect(radiusFor(0)).toBe(ORBIT.ring);
    expect(radiusFor(30)).toBeCloseTo(ORBIT.ring + 0.3 * (ORBIT.edge - ORBIT.ring), 9);
  });

  it("reads the clock time as written, with no time-zone shift", () => {
    expect(angleFor("2026-01-01T00:00:00")).toBe(0);
    expect(angleFor("2026-01-01T06:00:00Z")).toBe(90);
    expect(angleFor("2026-01-01T18:00:00+05:00")).toBe(270);
  });

  it("turns the customer's usual hours into an arc on the ring", () => {
    expect(activeArc("08:00-23:59")).toEqual([120, 360]);
    expect(activeArc("06:00–20:59")).toEqual([90, 315]);
    expect(activeArc("unknown")).toBeNull();
  });

  it("draws unusual and focal points over normal ones, and ranks by score", () => {
    const points = orbitPoints([TXN_003360, normal(1, 9), normal(2, 3, 22), normal(3, 22, 61, "high")], new Set(["txn_003360"]));
    expect(points.map((p) => p.id)).toEqual(["txn_004001", "txn_004002", "txn_004003", "txn_003360"]);
    expect(mostUnusual(points).map((p) => p.id)).toEqual(["txn_003360", "txn_004003", "txn_004002"]);
  });
});

async function renderOrbit(transactions) {
  listTransactions.mockResolvedValue(transactions);
  await act(async () => {
    render(
      <MemoryRouter>
        <Routes>
          <Route path="/" element={<OrbitView userId="user_017" focal={["txn_003360"]} />} />
          <Route path="/txn/:id" element={<p>Opened the transaction</p>} />
        </Routes>
      </MemoryRouter>,
    );
  });
}

describe("OrbitView", () => {
  const recent = [TXN_003360, normal(1, 9), normal(2, 3, 22), normal(3, 22, 61, "high"), normal(4, 14)];

  it("asks for the customer's 100 most recent transactions", async () => {
    await renderOrbit(recent);
    expect(listTransactions.mock.calls.at(-1)[0]).toMatchObject({ userId: "user_017", limit: 100 });
    expect(screen.getByRole("heading", { name: "Customer 017’s orbit" })).toBeTruthy();
  });

  it("makes only unusual or focal points keyboard stops, named for screen readers", async () => {
    await renderOrbit(recent);
    const stops = screen.getAllByRole("link", { name: /^Transaction \d+, \$/ });
    expect(stops.map((s) => s.getAttribute("aria-label"))).toEqual([
      "Transaction 004002, $42.00, score 22.0, Low risk",
      "Transaction 004003, $43.00, score 61.0, High risk",
      "Transaction 003360, $500.00, score 100.0, Critical risk",
    ]);
  });

  it("shows id, amount and score on focus or hover, and opens the transaction on Enter", async () => {
    await renderOrbit(recent);
    const point = screen.getByRole("link", { name: /^Transaction 003360, \$/ });
    fireEvent.focus(point);
    const readout = document.querySelector(".orbit-readout");
    expect(readout.textContent).toContain("Transaction 003360");
    expect(readout.textContent).toContain("$500.00");
    expect(readout.textContent).toContain("Score 100.0, Critical");
    fireEvent.blur(point);
    expect(document.querySelector(".orbit-readout")).toBeNull();
    fireEvent.keyDown(point, { key: "Enter" });
    expect(screen.getByText("Opened the transaction")).toBeTruthy();
  });

  it("colours points by risk level and leaves normal ones grey", async () => {
    await renderOrbit(recent);
    const fills = [...document.querySelectorAll(".orbit-point")].map((g) => g.querySelector(".orbit-dot").style.fill);
    expect(fills.filter((f) => f === "").length).toBe(2); // the two at score 0
    expect(fills).toContain("var(--risk-critical-on-navy)");
  });

  it("lists the points furthest from usual, as links with 44px rows", async () => {
    await renderOrbit(recent);
    const list = document.querySelector(".orbit-ranked ol");
    const rows = within(list).getAllByRole("link").map((a) => a.textContent);
    expect(rows).toEqual(["Transaction 003360", "Transaction 004003", "Transaction 004002"]);
  });
});


describe("overlapping points", () => {
  // Two transactions at the same minute with the same score would draw on top of each other.
  const twin = { ...TXN_003360, transaction_id: "txn_003364" };

  it("spreads them along the circle so both are visible, keeping each score's radius exact", () => {
    const points = orbitPoints([TXN_003360, twin]);
    const [a, b] = points;
    expect(Math.hypot(a.x - b.x, a.y - b.y)).toBeGreaterThanOrEqual(MIN_GAP - 1e-9);
    expect(a.radius).toBe(radiusFor(100));
    expect(b.radius).toBe(radiusFor(100));
    // The true time of day is kept for both; only the drawn angle of one moves, slightly.
    expect(points.every((p) => p.trueAngle === angleFor(TXN_003360.timestamp))).toBe(true);
    expect(points.filter((p) => p.nudged)).toHaveLength(1);
    expect(Math.abs(a.angle - b.angle)).toBeLessThan(10);
  });

  it("is deterministic: the higher-ranked point stays put", () => {
    const first = orbitPoints([twin, TXN_003360]).find((p) => !p.nudged).id;
    const again = orbitPoints([TXN_003360, twin]).find((p) => !p.nudged).id;
    expect(first).toBe("txn_003360");
    expect(again).toBe("txn_003360");
  });

  it("leaves points that do not overlap where they are", () => {
    const apart = { ...twin, timestamp: "2026-11-16T03:00:00" };
    expect(orbitPoints([TXN_003360, apart]).some((p) => p.nudged)).toBe(false);
  });

  it("gives both their own focusable, clickable point", async () => {
    await renderOrbit([TXN_003360, twin]);
    const stops = screen.getAllByRole("link", { name: /^Transaction 00336[04], \$/ });
    expect(stops).toHaveLength(2);
    const transforms = stops.map((g) => g.style.getPropertyValue("--a"));
    expect(new Set(transforms).size).toBe(2);
    fireEvent.focus(stops[1]);
    expect(document.querySelector(".orbit-readout").textContent).toContain("Transaction 00336");
  });
});
