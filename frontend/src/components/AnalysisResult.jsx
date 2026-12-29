import { useEffect, useMemo, useState } from "react";

import { EvidencePanel, EvidenceSkeleton } from "./Assessment.jsx";
import ErrorNotice from "./ErrorNotice.jsx";
import { scoreSegments } from "./ScoreBuildUp.jsx";

/**
 * The result of scoring something, as an evidence panel: build-up, indicators
 * and explanation. It does not know what was scored. `analyze(input, options)`
 * is an API function answering in the `/analyze` shape (`analyzeTransaction`,
 * `analyzeMessage`); keep it a stable module-level function, since a new one
 * each render would re-run the request.
 *
 * Two requests: without the explanation, so the score and its build-up render
 * without waiting on the model, and with it. Scoring is deterministic, so both
 * carry the same assessment.
 */
export default function AnalysisResult({ analyze, input }) {
  const [scored, setScored] = useState({ status: "loading" });
  const [explained, setExplained] = useState({ status: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const settle = (set) => [
      (data) => set({ status: "ready", data }),
      (error) => error?.name !== "AbortError" && set({ status: "error", error }),
    ];
    setScored({ status: "loading" });
    setExplained({ status: "loading" });
    analyze(input, { explanation: false, signal }).then(...settle(setScored));
    analyze(input, { signal }).then(...settle(setExplained));
    return () => controller.abort();
  }, [analyze, input, attempt]);

  const retry = () => setAttempt((n) => n + 1);
  const response = scored.data ?? explained.data;
  const assessment = response?.assessment;
  const segments = useMemo(
    () => (assessment ? scoreSegments(assessment.indicators, assessment.breakdown) : []),
    [assessment],
  );

  if (!assessment) {
    if (scored.status === "error") {
      return <ErrorNotice error={scored.error} subject="The assessment" verb="completed" onRetry={retry} />;
    }
    return <EvidenceSkeleton />;
  }

  return (
    <EvidencePanel
      assessment={{
        score: assessment.risk_score,
        level: assessment.risk_level,
        flagged: assessment.flagged_for_review,
        breakdown: assessment.breakdown,
        notTriggered: assessment.indicators_not_triggered,
        baseline: { strength: response.baseline_strength, prior: response.prior_transactions },
      }}
      segments={segments}
      explanation={{ ...explained, retry }}
      headingLevel={3}
    />
  );
}
