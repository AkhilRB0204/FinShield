import { useId, useState } from "react";

/**
 * A toggle that expands a section with a 180ms height transition (see Motion
 * in DESIGN.md). Closed content stays in the DOM but is `inert`, so it is
 * neither focusable nor read out until opened. With `headingLevel`, the toggle
 * sits inside a heading of that level, so the section stays in the outline.
 */
export default function Disclosure({ summary, children, defaultOpen = false, className = "", headingLevel }) {
  const [open, setOpen] = useState(defaultOpen);
  const id = useId();
  const H = headingLevel ? `h${headingLevel}` : null;
  const toggle = (
    <button
      type="button"
      className="disclosure"
      aria-expanded={open}
      aria-controls={id}
      onClick={() => setOpen((value) => !value)}
    >
      {summary}
    </button>
  );
  return (
    <div className={className}>
      {H ? <H className="disclosure-heading">{toggle}</H> : toggle}
      <div className="expand" data-open={open}>
        <div id={id} inert={!open || undefined}>
          {children}
        </div>
      </div>
    </div>
  );
}
