import { describe, expect, it } from "vitest";

import { buildExamples, milesBetween, parseActiveHours, TRANSACTION_EXAMPLES } from "./transactionExamples.js";

// Scoring each example against the real engine is backend/tests/test_analyze_examples.py.
// These check how examples follow the customer's profile.

const CITIES = [
  { city: "Atlanta", state: "GA", latitude: 33.749, longitude: -84.388 },
  { city: "Seattle", state: "WA", latitude: 47.6062, longitude: -122.3321 },
  { city: "Miami", state: "FL", latitude: 25.7617, longitude: -80.1918 },
];
const CATEGORIES = [
  { value: "retail", label: "Retail" },
  { value: "restaurants", label: "Restaurants" },
  { value: "electronics", label: "Electronics" },
  { value: "jewelry", label: "Jewelry" },
  { value: "gift_cards", label: "Gift cards" },
];
const USER = {
  user_id: "user_001", home_city: "Atlanta", home_state: "GA", average_amount: 38.92,
  typical_categories: ["Retail", "Restaurants"], active_hours: "06:00-20:59",
};
const RECENT = [
  { timestamp: "2026-12-21T09:21:38", city: "Atlanta", state: "GA", category: "Restaurants", merchant: "Starbucks" },
  { timestamp: "2026-12-21T08:48:23", city: "Atlanta", state: "GA", category: "Restaurants", merchant: "Local Bistro" },
  { timestamp: "2026-12-20T12:10:00", city: "Atlanta", state: "GA", category: "Retail", merchant: "Target" },
  { timestamp: "2026-12-20T11:55:00", city: "Atlanta", state: "GA", category: "Retail", merchant: "Corner Store" },
];
const NOW = new Date(Date.UTC(2026, 11, 23, 12, 0, 0));
const input = { user: USER, cities: CITIES, categories: CATEGORIES, recent: RECENT };
const byId = (examples) => Object.fromEntries(examples.map((e) => [e.id, e.built]));

describe("transaction examples", () => {
  it("builds all five for a customer with a home, usual categories and recent purchases", () => {
    expect(buildExamples(input, NOW).map((e) => e.id)).toEqual(TRANSACTION_EXAMPLES.map((e) => e.id));
  });

  it("scales amounts to the customer's average", () => {
    const b = byId(buildExamples(input, NOW));
    expect(b["several-signals"].form.amount).toBe("400.00"); // 10 x 38.92, up to whole hundreds
    expect(b["amount-capped"].form.amount).toBe("467.41"); // 12 x 38.92 + 0.37
    expect(b["ordinary"].form.amount).toBe("35.10"); // 0.9 x 38.92 + 0.07
  });

  it("goes 1,000+ miles from home at 3 a.m. and stays home in usual hours otherwise", () => {
    const b = byId(buildExamples(input, NOW));
    expect(b["several-signals"].form.city).toBe("Seattle, WA");
    expect(milesBetween(CITIES[0], CITIES[1])).toBeGreaterThan(1000);
    expect(b["several-signals"].form.timestamp).toBe("2026-12-23T03:00");
    expect(b["ordinary"].form.city).toBe("Atlanta, GA");
    expect(b["ordinary"].form.timestamp).toBe("2026-12-23T13:00"); // midway through 06:00-20:59
  });

  it("places the burst two minutes after their latest pair of purchases at most 25 minutes apart", () => {
    const burst = byId(buildExamples(input, NOW)).burst.form;
    // 08:48 and 09:21 are 33 minutes apart; 11:55 and 12:10 are 15.
    expect(burst.timestamp).toBe("2026-12-20T12:12");
    expect(burst).toMatchObject({ amount: "0.99", merchant: "Target", category: "retail" });
  });

  it("picks a category the customer does not usually buy, and leaves out what it cannot build", () => {
    expect(byId(buildExamples(input, NOW))["one-weak-signal"].form.category).toBe("jewelry");
    const noHome = buildExamples({ ...input, user: { ...USER, home_city: "Nowhere" }, recent: [] }, NOW);
    expect(noHome.map((e) => e.id)).toEqual([]);
  });

  it("describes each example in one readable line", () => {
    for (const { built } of buildExamples(input, NOW)) {
      expect(built.description).not.toMatch(/_|\n|fraud/i);
    }
    expect(parseActiveHours("09:00-17:59")).toEqual({ start: 9, end: 17 });
  });
});
