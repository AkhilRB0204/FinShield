import { useEffect, useId, useLayoutEffect, useRef } from "react";

import svgSource from "../../public/avatar.svg?raw";
import "./Avatar.css";

/**
 * The FinShield analyst's helmet, inlined so CSS can reach it. The SVG is a
 * committed asset (`public/avatar.svg`), parsed once and imported as a node:
 * no `innerHTML`. It has no `<style>`: the site's CSP allows no inline styles,
 * and even parsing one logs a violation, so its rules live in `Avatar.css`.
 *
 * `state` is idle, thinking, answering or unavailable. The visor animation is
 * the SVG's own, and it stops under reduced motion.
 */

const template = (() => {
  if (typeof DOMParser === "undefined") return null;
  const doc = new DOMParser().parseFromString(svgSource, "image/svg+xml");
  const root = doc.documentElement;
  if (root.nodeName !== "svg") return null;
  root.querySelectorAll("style, metadata").forEach((node) => node.remove());
  return root;
})();

export default function Avatar({ state = "idle", size = 32, decorative = true }) {
  const host = useRef(null);
  const svg = useRef(null);
  const titleId = useId();

  useLayoutEffect(() => {
    if (!template || !host.current) return undefined;
    const node = document.importNode(template, true);
    node.setAttribute("width", String(size));
    node.setAttribute("height", String(Math.round((size * 210) / 160)));
    node.setAttribute("focusable", "false");
    const title = node.querySelector("title");
    if (decorative) {
      node.setAttribute("aria-hidden", "true");
      node.removeAttribute("role");
      node.removeAttribute("aria-labelledby");
      title?.remove();
    } else if (title) {
      title.id = titleId;
      node.setAttribute("aria-labelledby", titleId);
    }
    host.current.replaceChildren(node);
    svg.current = node;
    return () => {
      svg.current = null;
    };
  }, [size, decorative, titleId]);

  useEffect(() => {
    svg.current?.setAttribute("data-state", state);
  }, [state, size, decorative]);

  return (
    <span
      ref={host}
      className="avatar"
      data-state={state}
      style={{ width: size, height: Math.round((size * 210) / 160) }}
      {...(decorative ? { "aria-hidden": true } : {})}
    />
  );
}
