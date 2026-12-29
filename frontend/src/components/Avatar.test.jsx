import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import svgSource from "../../public/avatar.svg?raw";
import Avatar from "./Avatar.jsx";

afterEach(cleanup);

const svgOf = (container) => container.querySelector("svg");

describe("Avatar", () => {
  it("ships no inline style, which the CSP reports even when DOMParser only parses it", () => {
    expect(svgSource).not.toMatch(/<style|style=/i);
  });

  it("inlines the helmet so CSS can reach it, without its inline style", () => {
    const { container } = render(<Avatar />);
    const svg = svgOf(container);
    expect(svg).toBeTruthy();
    expect(svg.querySelectorAll(".seg")).toHaveLength(4);
    expect(svg.querySelector("style")).toBeNull();
    expect(svg.querySelector("metadata")).toBeNull();
  });

  it("sets data-state on the svg root and follows changes", () => {
    const { container, rerender } = render(<Avatar state="idle" />);
    expect(svgOf(container).getAttribute("data-state")).toBe("idle");
    for (const state of ["thinking", "answering", "unavailable", "idle"]) {
      rerender(<Avatar state={state} />);
      expect(svgOf(container).getAttribute("data-state")).toBe(state);
    }
  });

  it("is hidden from assistive technology beside messages and named in the header", () => {
    const small = render(<Avatar size={32} />);
    expect(small.container.firstChild.getAttribute("aria-hidden")).toBe("true");
    expect(svgOf(small.container).querySelector("title")).toBeNull();
    cleanup();
    const header = render(<Avatar size={48} decorative={false} />);
    expect(header.getByRole("img", { name: "FinShield analyst" })).toBeTruthy();
  });

  it("gives each named instance its own title id", () => {
    const { container } = render(
      <>
        <Avatar decorative={false} />
        <Avatar decorative={false} />
      </>,
    );
    const ids = [...container.querySelectorAll("svg title")].map((t) => t.id);
    expect(ids).toHaveLength(2);
    expect(new Set(ids).size).toBe(2);
  });
});
