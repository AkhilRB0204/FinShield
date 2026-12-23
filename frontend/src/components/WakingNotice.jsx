import { useEffect, useState } from "react";

import { subscribeInFlight } from "../api.js";
import "./WakingNotice.css";

// An awake server answers well within this; past it, assume a cold start.
const DELAY_MS = 3000;

/**
 * Shown once any request has been outstanding for 3 seconds, so a sleeping
 * instance reads as "waking up" rather than as a page that never loads. The
 * requests themselves retry automatically while it wakes (see `api.js`).
 * The live region is always mounted, so the message is announced when it appears.
 */
export default function WakingNotice() {
  const [waiting, setWaiting] = useState(false);

  useEffect(() => {
    let timer = null;
    const unsubscribe = subscribeInFlight((count) => {
      if (count > 0 && timer === null) {
        timer = setTimeout(() => setWaiting(true), DELAY_MS);
      } else if (count === 0) {
        clearTimeout(timer);
        timer = null;
        setWaiting(false);
      }
    });
    return () => {
      unsubscribe();
      clearTimeout(timer);
    };
  }, []);

  return (
    <div role="status" className="waking-notice-region">
      {waiting && (
        <p className="waking-notice">
          Waking up the server (free hosting sleeps when idle), usually 30-60 seconds. This page will load by
          itself; there is no need to refresh.
        </p>
      )}
    </div>
  );
}
