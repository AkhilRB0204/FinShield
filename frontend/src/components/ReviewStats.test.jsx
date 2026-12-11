import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api.js", async (importOriginal) => ({
  ...(await importOriginal()),
  getReviewStats: vi.fn(),
}));

import { ApiError, getReviewStats } from "../api.js";
import ReviewStats from "./ReviewStats.jsx";

async function renderWith(stats) {
  getReviewStats.mockResolvedValue(stats);
  let view;
  await act(async () => {
    view = render(<ReviewStats />);
  });
  return view;
}

beforeEach(() => {
  getReviewStats.mockReset();
});
afterEach(cleanup);

describe("ReviewStats", () => {
  it("says when nothing has been reviewed, with no made-up precision", async () => {
    await renderWith({ reviewed: 0, confirmed: 0, false_positives: 0, precision: null, false_positives_by_indicators: [] });
    expect(screen.getByText("No flagged transactions have been reviewed yet.")).toBeTruthy();
    expect(screen.queryByText("Precision on reviewed flags")).toBeNull();
  });

  it("shows the counts, the API's precision and the false positives by indicators", async () => {
    await renderWith({
      reviewed: 3,
      confirmed: 1,
      false_positives: 2,
      precision: 1 / 3,
      false_positives_by_indicators: [
        { indicators: ["Velocity", "Geographic anomaly"], count: 1 },
        { indicators: ["Daily spend spike"], count: 1 },
      ],
    });
    expect(screen.getByText("Precision on reviewed flags")).toBeTruthy();
    expect(screen.getByText("33.33%", { exact: false })).toBeTruthy();
    expect(screen.getByText("(1 confirmed of 3 reviewed)")).toBeTruthy();

    const rows = within(screen.getByRole("table")).getAllByRole("row");
    expect(rows.map((row) => row.textContent)).toEqual([
      "Indicators that firedFalse positives",
      "Velocity and Geographic anomaly1",
      "Daily spend spike1",
    ]);
  });

  it("says when no reviewed flag was a false positive", async () => {
    await renderWith({ reviewed: 2, confirmed: 2, false_positives: 0, precision: 1, false_positives_by_indicators: [] });
    expect(screen.getByText("100.00%", { exact: false })).toBeTruthy();
    expect(screen.getByText("No reviewed flags have been marked as false positives.")).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("shows an error with a retry that asks again", async () => {
    const failed = new ApiError("http", "500", { status: 500, detail: "Internal Server Error" });
    getReviewStats.mockImplementationOnce(() => Promise.reject(failed));
    getReviewStats.mockResolvedValueOnce({
      reviewed: 1, confirmed: 1, false_positives: 0, precision: 1, false_positives_by_indicators: [],
    });
    await act(async () => {
      render(<ReviewStats />);
    });
    expect(screen.getByRole("alert").textContent).toContain("Review stats could not be loaded.");
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Try again" })));
    expect(getReviewStats).toHaveBeenCalledTimes(2);
    expect(screen.getByText("Reviewed")).toBeTruthy();
  });
});
