/**
 * What the page works out itself: speed, as a word on fixed anchors and a gauge
 * fill, and which rows ran only part of a suite. The blended scores (extraction,
 * chat, overall) come from scripts/benchmark/export_leaderboard.py in the data file.
 */

type SuiteName = "native" | "carrier" | "chat";
type Totals = Partial<Record<SuiteName, { total: number | null } | null>>;

const SUITE_WORDS: Record<SuiteName, string> = {
  native: "isolated probes",
  carrier: "in-chunks probes",
  chat: "chat questions",
};

/** The suites each measured column is built from; the other columns have none. */
const COLUMN_SUITES: Record<string, readonly SuiteName[]> = {
  overall: ["carrier", "native", "chat"],
  extraction: ["carrier", "native"],
  chat: ["chat"],
  speed: ["carrier", "native"],
};

const APART =
  "Its probes were run with an older, shorter prompt and an older scorer. Such scores tend to run higher, so they cannot be put beside the local rows.";

/**
 * Why a row does not rank on a column, or null: it ran only part of a suite
 * behind it, or its probes are another measurement than the local rows'
 * (`probes_apart`). Such a score is shown with this note but never ranks above
 * a whole one; the exporter gives the row no Overall at all.
 */
export function shortRun(
  row: Totals & { probes_apart?: boolean },
  suites: Totals,
  column: string,
): { short: string; long: string } | null {
  const keys = COLUMN_SUITES[column] ?? [];
  const apart = row.probes_apart === true && keys.includes("carrier");
  for (const key of keys) {
    const ran = row[key]?.total;
    const all = suites[key]?.total;
    if (ran != null && all != null && ran < all) {
      return {
        short: `${ran} of ${all} ${key === "chat" ? "questions" : "probes"}`,
        long: `It ran ${ran} of the ${all} ${SUITE_WORDS[key]}, so it is not ranked against the rows that ran them all.${apart ? ` ${APART}` : ""}`,
      };
    }
  }
  return apart ? { short: "older probes", long: APART } : null;
}

/**
 * Order two rows on a column. In either direction the whole scores come first,
 * then the scores from part of a suite, then the rows with no value.
 */
export function compareColumn(
  a: { value: number | string | null; partial: boolean },
  b: { value: number | string | null; partial: boolean },
  dir: "asc" | "desc",
): number {
  const group = (x: typeof a) => (x.value == null ? 2 : x.partial ? 1 : 0);
  if (group(a) !== group(b)) return group(a) - group(b);
  if (a.value == null || b.value == null) return 0;
  const c =
    typeof a.value === "string"
      ? a.value.localeCompare(b.value as string)
      : a.value - (b.value as number);
  return dir === "asc" ? c : -c;
}

/** Speed tiers on fixed anchors (median seconds per probe), so a label never moves when the field changes. */
export const SPEED_TIERS: readonly { label: string; maxSeconds: number }[] = [
  { label: "Fast", maxSeconds: 15 },
  { label: "Moderate", maxSeconds: 45 },
  { label: "Slow", maxSeconds: 120 },
  { label: "Very slow", maxSeconds: Infinity },
];

/** The tiers as one sentence ("Fast under 15 s, moderate under 45 s, slow under 120 s, very slow above"), so the page never types the thresholds by hand. */
export function speedTiersSentence(): string {
  const bounded = SPEED_TIERS.filter((t) => Number.isFinite(t.maxSeconds));
  const last = SPEED_TIERS[SPEED_TIERS.length - 1];
  const parts = bounded.map((t, i) => `${i === 0 ? t.label : t.label.toLowerCase()} under ${t.maxSeconds} s`);
  return `${parts.join(", ")}, ${last.label.toLowerCase()} above`;
}

export function speedLabel(ms: number): string {
  const s = ms / 1000;
  return SPEED_TIERS.find((t) => s < t.maxSeconds)!.label;
}

/** Gauge fill 0..1 on a log scale: 4 s per probe fills the bar, 250 s empties it. */
export function speedFill(ms: number): number {
  const s = Math.min(Math.max(ms / 1000, 4), 250);
  return 1 - Math.log(s / 4) / Math.log(250 / 4);
}
