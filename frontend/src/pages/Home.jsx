import { Link } from "react-router";

import { listCases, listTransactions } from "../api.js";
import Band from "../components/Band.jsx";
import CaseStrip, { CaseStripSkeleton } from "../components/CaseStrip.jsx";
import OrbitView from "../components/OrbitView.jsx";
import ErrorNotice from "../components/ErrorNotice.jsx";
import EvaluationSummary from "../components/EvaluationSummary.jsx";
import Skeleton from "../components/Skeleton.jsx";
import { customerLabel } from "../format.js";
import { useApi } from "../useApi.js";
import { useOptionalUser } from "../UserContext.jsx";
import { DetailSkeleton, TransactionAssessment } from "./TransactionDetail.jsx";
import "./Home.css";

// Enough flagged transactions to find three with different top indicators.
const CANDIDATES = 100;
const MORE_CASES = 3;

/**
 * A one-line statement, three guided paths, the demonstration (the highest
 * scoring transaction in full, then a few more flagged ones) and how well the
 * detectors do on synthetic test data.
 */
export default function Home() {
  const flagged = useApi(
    (signal) => listTransactions({ flaggedOnly: true, order: "risk", limit: CANDIDATES, signal }),
    [],
  );

  const cases = useApi((signal) => listCases({ signal }), []);
  const hero = flagged.status === "ready" ? flagged.data[0] : null;
  const firstCase = cases.status === "ready" ? cases.data[0] : null;

  return (
    <>
      <Band as="header">
        <h1 className="home-statement">Risk scores you can check, built from named evidence.</h1>
        <p className="lede">
          FinShield scores each transaction against the customer's own habits and screens messages for the
          patterns scams share. Every point in a score comes from an indicator you can read.
        </p>
      </Band>
      <StartHere hero={hero} firstCase={firstCase} />
      <Demonstration flagged={flagged} />
      <Band>
        <EvaluationSummary />
      </Band>
    </>
  );
}

/**
 * Three guided paths. Each link works before its data arrives: it falls back to
 * the list it would have picked from.
 */
function StartHere({ hero, firstCase }) {
  const paths = [
    {
      to: hero ? `/txn/${encodeURIComponent(hero.transaction_id)}` : "/transactions?flagged=1",
      title: "See a high-risk transaction flagged",
      line: "Watch its score build from the indicators it triggered, then read why and what to do.",
    },
    {
      to: "/screen?example=suspension",
      title: "Check a suspicious message",
      line: "Screen an account-suspension notice and see which warning signs it shares with scams.",
    },
    {
      to: firstCase ? `/transactions?case=${encodeURIComponent(firstCase.case_id)}` : "/transactions#cases-heading",
      title: "See how an analyst investigates",
      line: "Open a case: related flagged activity, the accounts around it, a cited summary and a decision.",
    },
  ];
  return (
    <Band aria-labelledby="start-heading">
      <h2 id="start-heading">Start here</h2>
      <ol className="start-paths surface">
        {paths.map((path) => (
          <li key={path.title} className="start-path">
            <Link to={path.to} className="start-link">
              {path.title}
            </Link>
            <p className="start-line">{path.line}</p>
          </li>
        ))}
      </ol>
    </Band>
  );
}

function Demonstration({ flagged }) {
  if (flagged.status === "error") {
    return (
      <Band>
        <ErrorNotice error={flagged.error} subject="The demonstration" onRetry={flagged.retry} />
      </Band>
    );
  }
  if (flagged.status === "loading") {
    return (
      <div aria-busy="true" aria-label="Loading demonstration">
        <DetailSkeleton />
        <TryBand />
        <CasesSkeleton />
      </div>
    );
  }
  if (flagged.data.length === 0) {
    return (
      <>
        <Band>
          <p>No transaction in the demo dataset is flagged for review, so there is nothing to demonstrate yet.</p>
        </Band>
        <TryBand />
      </>
    );
  }

  const [hero, ...rest] = flagged.data;
  const others = pickVaried(rest, hero, MORE_CASES);
  return (
    <>
      <TransactionAssessment
        id={hero.transaction_id}
        headingLevel={2}
        caption={<HeroOwner userId={hero.user_id} />}
      />
      <Band aria-label="Customer orbit">
        <OrbitView userId={hero.user_id} focal={[hero.transaction_id]} />
      </Band>
      <TryBand />
      {others.length > 0 && <Cases cases={others} />}
    </>
  );
}

/**
 * Whose data the featured section shows. It is always the dataset's top
 * transaction, whichever demo customer is chosen in the header, so it says so.
 */
function HeroOwner({ userId }) {
  const profile = useOptionalUser()?.users.find((u) => u.user_id === userId);
  const owner = profile ? `${customerLabel(userId)}, ${profile.home_city}, ${profile.home_state}` : customerLabel(userId);
  return (
    <>
      <strong className="hero-owner">{owner}</strong>. The highest risk score in the demo dataset; this section
      does not change with the demo customer chosen above.
    </>
  );
}

/**
 * Up to `count` of `rows` (highest score first), preferring a different top
 * indicator for each, so the strip shows different cases rather than three of
 * the same. Keeps the score order.
 */
function pickVaried(rows, hero, count) {
  const seen = new Set([hero.top_indicator]);
  const picked = new Set();
  for (const row of rows) {
    if (picked.size === count) break;
    if (seen.has(row.top_indicator)) continue;
    seen.add(row.top_indicator);
    picked.add(row);
  }
  for (const row of rows) {
    if (picked.size === count) break;
    picked.add(row);
  }
  return rows.filter((row) => picked.has(row));
}

function TryBand() {
  return (
    <Band>
      <p>
        <Link to="/analyze" className="button-secondary">
          Score your own transaction
        </Link>
      </p>
    </Band>
  );
}

function Cases({ cases }) {
  return (
    <Band aria-labelledby="home-cases-heading">
      <h2 id="home-cases-heading">More flagged transactions</h2>
      <CaseStrip cases={cases} />
    </Band>
  );
}

function CasesSkeleton() {
  return (
    <Band aria-hidden="true">
      <Skeleton width="11rem" />
      <CaseStripSkeleton count={MORE_CASES} />
    </Band>
  );
}
