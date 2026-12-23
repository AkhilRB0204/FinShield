// Example transactions for the Analyze page. Each one shows a different behaviour of the
// scoring engine, and each is built from the selected customer's own profile (their home,
// average amount, usual categories and hours, and recent history), so it means the same thing
// for every demo customer.
//
// Plain functions with no React or build-tool features: backend/tests/test_analyze_examples.py
// runs this file in Node for every demo customer and checks each example's risk level against
// the real scoring engine, so an example cannot silently stop showing what its label says.

const EARTH_RADIUS_MILES = 3958.8; // the backend's value (app/generator.py)

/** Great-circle distance in miles, the same formula the engine uses. */
export function milesBetween(a, b) {
  const rad = (d) => (d * Math.PI) / 180;
  const dLat = rad(b.latitude - a.latitude);
  const dLon = rad(b.longitude - a.longitude);
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(rad(a.latitude)) * Math.cos(rad(b.latitude)) * Math.sin(dLon / 2) ** 2;
  return 2 * EARTH_RADIUS_MILES * Math.asin(Math.sqrt(h));
}

/** "06:00-20:59" -> { start: 6, end: 20 } */
export function parseActiveHours(text) {
  const m = /^(\d{2}):\d{2}-(\d{2}):\d{2}$/.exec(text ?? "");
  return m ? { start: Number(m[1]), end: Number(m[2]) } : { start: 9, end: 17 };
}

const pad = (n) => String(n).padStart(2, "0");

/**
 * "YYYY-MM-DDTHH:MM" for today's UTC date at an hour: the datetime-local format. The UTC
 * date, not the local one: the demo data ends yesterday in UTC, and west of UTC late in the
 * day the local date is still that last day, which would put an example among the
 * customer's own transactions from that day.
 */
function atHour(day, hour) {
  return `${day.getUTCFullYear()}-${pad(day.getUTCMonth() + 1)}-${pad(day.getUTCDate())}T${pad(hour)}:00`;
}

/** "YYYY-MM-DDTHH:MM:SS" (naive, as the API stores it) plus minutes, to the minute. */
function plusMinutes(naive, minutes) {
  const [date, clock] = naive.split("T");
  const [y, mo, d] = date.split("-").map(Number);
  const [h, mi] = clock.split(":").map(Number);
  const t = new Date(Date.UTC(y, mo - 1, d, h, mi + minutes));
  return `${t.getUTCFullYear()}-${pad(t.getUTCMonth() + 1)}-${pad(t.getUTCDate())}T${pad(t.getUTCHours())}:${pad(t.getUTCMinutes())}`;
}

function naiveMs(naive) {
  return Date.parse(`${naive.slice(0, 19)}Z`);
}

const money = (n) => `$${n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const cents = (n) => Math.round(n * 100) / 100;
const miles = (n) => `${(Math.floor(n / 100) * 100).toLocaleString("en-US")} miles`;

function context({ user, cities, categories }) {
  const home = cities.find((c) => c.city === user.home_city && c.state === user.home_state) ?? null;
  const usual = (user.typical_categories ?? [])
    .map((label) => categories.find((c) => c.label === label))
    .filter(Boolean);
  const usualValues = new Set(usual.map((c) => c.value));
  const hours = parseActiveHours(user.active_hours);
  return {
    home,
    usual,
    usualValues,
    midHour: Math.floor((hours.start + hours.end) / 2),
    average: Number(user.average_amount) || 50,
    byValue: (value) => categories.find((c) => c.value === value),
  };
}

function cityFields(city) {
  return {
    city: `${city.city}, ${city.state}`,
    latitude: String(city.latitude),
    longitude: String(city.longitude),
  };
}

/**
 * The examples, in display order. `expected` is the risk level the engine gives every demo
 * customer (checked by the backend test). `build` returns the form's fields and a one-line
 * description of what the example demonstrates, or null when the customer lacks what it needs.
 */
export const TRANSACTION_EXAMPLES = [
  {
    id: "several-signals",
    name: "Several signals at once",
    expected: "critical",
    build: (input, now) => {
      const { home, average } = context(input);
      if (!home) return null;
      const far = input.cities.reduce((best, c) => (milesBetween(home, c) > milesBetween(home, best) ? c : best));
      const distance = milesBetween(home, far);
      if (distance < 1000) return null;
      // Ten times their average, rounded up to whole hundreds: also a round amount.
      const amount = Math.ceil((average * 10) / 100) * 100;
      return {
        form: { amount: amount.toFixed(2), merchant: "GiftCardMall", category: "gift_cards", ...cityFields(far), timestamp: atHour(now, 3) },
        description: `Several signals at once: ${money(amount)} of gift cards, ten times their average, ${miles(distance)}+ from home at 3:00 in the morning.`,
      };
    },
  },
  {
    id: "amount-capped",
    name: "A large purchase at home",
    expected: "medium",
    build: (input, now) => {
      const { home, average, midHour } = context(input);
      if (!home) return null;
      const amount = cents(average * 12) + 0.37;
      return {
        form: { amount: amount.toFixed(2), merchant: "ElectroMart", category: "electronics", ...cityFields(home), timestamp: atHour(now, midHour) },
        description: `Signals about the purchase alone are held at medium: ${money(amount)} of electronics, twelve times their average, at home during their usual hours.`,
      };
    },
  },
  {
    id: "burst",
    name: "A burst of small purchases",
    expected: "medium",
    needsHistory: true,
    build: (input) => {
      const { byValue } = context(input);
      // Newest first: the most recent pair of their own purchases at most 25 minutes apart.
      const recent = [...(input.recent ?? [])].sort((a, b) => naiveMs(b.timestamp) - naiveMs(a.timestamp));
      for (let i = 0; i + 1 < recent.length; i++) {
        const later = recent[i];
        const earlier = recent[i + 1];
        if (naiveMs(later.timestamp) - naiveMs(earlier.timestamp) > 25 * 60_000) continue;
        const city = input.cities.find((c) => c.city === later.city && c.state === later.state);
        const category = input.categories.find((c) => c.label === later.category) ?? byValue("retail");
        if (!city || !category) continue;
        return {
          form: {
            amount: "0.99",
            merchant: later.merchant,
            category: category.value,
            ...cityFields(city),
            timestamp: plusMinutes(later.timestamp, 2),
          },
          description: "A burst of small purchases: $0.99, two minutes after two of their own purchases, the pattern of testing a card.",
        };
      }
      return null;
    },
  },
  {
    id: "one-weak-signal",
    name: "An unusual category at home",
    expected: "low",
    build: (input, now) => {
      const { home, average, midHour, usualValues, byValue } = context(input);
      const unusual = ["jewelry", "electronics"].map(byValue).find((c) => c && !usualValues.has(c.value));
      if (!home || !unusual) return null;
      const amount = cents(average) + 0.21;
      return {
        form: { amount: amount.toFixed(2), merchant: "Corner Shop", category: unusual.value, ...cityFields(home), timestamp: atHour(now, midHour) },
        description: `One weak signal stays low: ${unusual.label.toLowerCase()} they do not usually buy, at their usual amount, at home.`,
      };
    },
  },
  {
    id: "ordinary",
    name: "An ordinary purchase",
    expected: "low",
    build: (input, now) => {
      const { home, average, midHour, usual } = context(input);
      if (!home || usual.length === 0) return null;
      const amount = cents(average * 0.9) + 0.07;
      return {
        form: { amount: amount.toFixed(2), merchant: "Neighborhood Store", category: usual[0].value, ...cityFields(home), timestamp: atHour(now, midHour) },
        description: `An ordinary purchase scores low: ${usual[0].label.toLowerCase()}, close to their average, at home during their usual hours.`,
      };
    },
  },
];

/** The examples built for one customer, in order, leaving out any it cannot support. */
export function buildExamples(input, now = new Date()) {
  return TRANSACTION_EXAMPLES.map((example) => ({ ...example, built: example.build(input, now) })).filter((e) => e.built);
}
