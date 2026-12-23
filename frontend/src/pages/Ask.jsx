import { useSearchParams } from "react-router";

import Band from "../components/Band.jsx";
import AskChat from "./AskChat.jsx";
import "../components/Assessment.css";
import "./Ask.css";

/**
 * The FinShield analyst. "?about=txn_…" or "?about=case-…" (from "Ask about
 * this" on a transaction or case page) opens the chat with that item as context.
 */
export default function Ask() {
  const [params] = useSearchParams();
  const about = params.get("about");
  return (
    <Band>
      <AskChat key={about ?? ""} about={about} />
    </Band>
  );
}
