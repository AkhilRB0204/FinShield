import "./Band.css";

/** A section of a page, separated from the next by space. */
export default function Band({ children, as: Tag = "section", ...props }) {
  return (
    <Tag className="band" {...props}>
      {children}
    </Tag>
  );
}
