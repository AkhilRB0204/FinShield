import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import PrivacyNotice, { HIDDEN_NOTE, HiddenNote, PRIVACY_URL } from "./PrivacyNotice.jsx";

describe("PrivacyNotice", () => {
  it("says the demo is for synthetic data and links Google Gemini to the README's Privacy section", () => {
    render(<PrivacyNotice />);
    expect(screen.getByText(/Demo only\. Don't enter real financial or personal information\./)).toBeTruthy();
    const link = screen.getByRole("link", { name: "Google Gemini" });
    expect(link.getAttribute("href")).toBe(PRIVACY_URL);
    expect(PRIVACY_URL.endsWith("#privacy")).toBe(true);
  });

  it("shows the hidden note in plain words", () => {
    render(<HiddenNote />);
    expect(screen.getByText(HIDDEN_NOTE)).toBeTruthy();
    expect(HIDDEN_NOTE).toBe("Personal details were hidden from the AI");
  });
});
