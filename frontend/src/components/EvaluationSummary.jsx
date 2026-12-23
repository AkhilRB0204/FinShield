// Headline numbers read at build time from the committed evaluation outputs in
// backend/evaluation/, never typed in here. Re-running the harness and
// committing its output changes this section on the next build. Named imports
// keep the rest of each file (every red-team variant) out of the bundle.
import {
  episode_recall as episodeRecall,
  episodes,
  episodes_caught as episodesCaught,
  false_positives as falsePositives,
  legitimate,
  seeds,
} from "../../../backend/evaluation/baseline.json";
import { summary as messageRedTeam } from "../../../backend/evaluation/redteam_messages_offline.json";
import { summary as transactionRedTeam } from "../../../backend/evaluation/redteam_transactions_offline.json";
import { formatCount } from "../format.js";
import "./EvaluationSummary.css";

// Percentages to one decimal place, as the files give them to four.
const percent = (rate) => `${(rate * 100).toFixed(1)}%`;

/**
 * How well the detectors do on synthetic test data: one figure and one plain
 * line each. Labelled as synthetic, because it is.
 */
export default function EvaluationSummary({ headingLevel = 2, id = "evaluation" }) {
  const H = `h${headingLevel}`;
  const rows = [
    {
      figure: `${formatCount(episodesCaught)} of ${formatCount(episodes)}`,
      line: `Planted suspicious episodes caught across ${seeds.length} seeded datasets (${percent(episodeRecall)}).`,
    },
    {
      figure: `${formatCount(falsePositives)} of ${formatCount(legitimate)}`,
      line: "Ordinary transactions flagged for review by mistake in the same datasets.",
    },
    {
      figure: percent(transactionRedTeam.rate),
      line:
        `Disguised transaction patterns that slipped under the review threshold ` +
        `(${formatCount(transactionRedTeam.evaded)} of ${formatCount(transactionRedTeam.tried)} variants tried).`,
    },
    {
      figure: percent(messageRedTeam.rate),
      line:
        `Rewritten scam messages that slipped under the review threshold ` +
        `(${formatCount(messageRedTeam.evaded)} of ${formatCount(messageRedTeam.tried)} variants tried).`,
    },
  ];

  return (
    <section className="evaluation" aria-labelledby={id}>
      <H id={id}>How well it works</H>
      <p className="lede">
        Measured on synthetic test data with the same rules the app runs. The red-team rows are deliberate attempts
        to get past the rules, so lower is better there.
      </p>
      <dl className="evaluation-list surface">
        {rows.map((row) => (
          <div key={row.line} className="evaluation-row">
            <dt className="evaluation-figure">{row.figure}</dt>
            <dd className="evaluation-line">{row.line}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
