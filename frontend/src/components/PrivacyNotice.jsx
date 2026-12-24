import "./PrivacyNotice.css";

/** Where the README explains what reaches the model, what is redacted and what is never stored. */
export const PRIVACY_URL = "https://github.com/AkhilRB0204/FinShield#privacy";

/** Shown when the server redacted personal details before a model call. */
export const HIDDEN_NOTE = "Personal details were hidden from the AI";

/** One plain line above every form whose text can reach the language model. */
export default function PrivacyNotice() {
  return (
    <p className="privacy-notice">
      Demo only. Don't enter real financial or personal information. Explanations and questions are sent to{" "}
      <a href={PRIVACY_URL} target="_blank" rel="noreferrer">
        Google Gemini
      </a>
      .
    </p>
  );
}

export function HiddenNote() {
  return <p className="privacy-hidden">{HIDDEN_NOTE}</p>;
}
