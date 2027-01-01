// Matching logic for the ESP32 troubleshooting index.
//
// Kept in its own module so the tests can import it directly and prove that a
// pasted error line finds the right entry, without a browser.
//
// Two ideas do the work:
//   1. an exact or contained match on the error text (or one of its variants)
//      beats everything else, because that is what people paste;
//   2. otherwise compare words, weighting rare words above common ones, so
//      "timed out waiting" points somewhere and "the failed" does not.

const STOP_WORDS = new Set([
  // English
  "the", "a", "an", "to", "of", "in", "is", "it", "and", "or", "for", "on",
  "at", "as", "be", "by", "if", "not", "no", "you", "your", "my", "this",
  "that", "with", "from", "was", "were", "are", "error", "err", "when",
  // Arabic
  "مش", "ما", "في", "من", "على", "علي", "الى", "إلى", "اللي", "ده", "دي",
  "عن", "مع", "او", "أو", "ان", "إن", "كان", "لو", "كل", "بعد", "قبل",
  "هو", "هي", "يا", "بي", "دا", "عشان", "لان", "لأن",
  // Egyptian filler that says nothing about the fault
  "راضي", "خالص", "عايز", "عاوز", "حاجة", "ازاي", "إزاي", "بردو", "كمان",
  "تاني", "بقى", "بقي", "يبقى", "يعني", "خلاص", "لسه", "دلوقتي",
]);

const ARABIC = /[\u0600-\u06FF]/;
const AR_DIACRITICS = /[\u064B-\u0652\u0670\u0640]/g;

export function normalize(text) {
  return String(text == null ? "" : text)
    .toLowerCase()
    .replace(/[\u2018\u2019`]/g, "'")
    .replace(/\s+/g, " ")
    .trim();
}

/** Arabic needs a light fold: hamza forms, alef maqsura, ta marbuta, and the article. */
function foldArabic(token) {
  let s = token
    .replace(AR_DIACRITICS, "")
    .replace(/[\u0623\u0625\u0622\u0671]/g, "\u0627")
    .replace(/\u0649/g, "\u064A")
    .replace(/\u0629/g, "\u0647");
  if (s.length > 4 && s.startsWith("\u0627\u0644")) s = s.slice(2);
  return s;
}

export function tokens(text) {
  return normalize(text)
    .split(/[^0-9a-z\u0600-\u06FF_]+/)
    .filter((t) => t.length > 1 && !STOP_WORDS.has(t))
    .map((t) => (ARABIC.test(t) ? foldArabic(t) : t))
    .filter((t) => t.length > 1);
}

function searchableText(entry) {
  return [
    entry.error,
    (entry.variants || []).join(" "),
    entry.title,
    entry.means,
    (entry.fixes || []).join(" "),
    (entry.tags || []).join(" "),
    entry.id,
    entry.arabic,
  ].join(" ");
}

/** How many entries contain each word. Used to weight rare words higher. */
export function buildWeights(entries) {
  const df = new Map();
  for (const entry of entries) {
    for (const token of new Set(tokens(searchableText(entry)))) {
      df.set(token, (df.get(token) || 0) + 1);
    }
  }
  return df;
}

function weightOf(token, weights) {
  if (!weights) return 1;
  return 1 / (1 + (weights.get(token) || 0));
}

/** Overlap of the query with one text, plus the rarest query word that matched. */
function overlapStats(queryTokens, text, weights) {
  if (queryTokens.length === 0) return { overlap: 0, best: 0 };
  const have = new Set(tokens(text));
  let matched = 0;
  let total = 0;
  let best = 0;
  for (const token of queryTokens) {
    const w = weightOf(token, weights);
    total += w;
    if (have.has(token)) {
      matched += w;
      if (w > best) best = w;
    }
  }
  return { overlap: total === 0 ? 0 : matched / total, best };
}

function weightedOverlap(queryTokens, text, weights) {
  if (queryTokens.length === 0) return 0;
  const have = new Set(tokens(text));
  let matched = 0;
  let total = 0;
  for (const token of queryTokens) {
    const w = weightOf(token, weights);
    total += w;
    if (have.has(token)) matched += w;
  }
  return total === 0 ? 0 : matched / total;
}

/**
 * Score one entry against one line of pasted text.
 * 0 means "no match". The numbers only matter relative to each other.
 */
export function scoreEntry(query, entry, weights) {
  const q = normalize(query);
  if (!q) return 0;
  const qTokens = tokens(q);
  let score = 0;

  const isArabic = ARABIC.test(q);
  const fields = isArabic
    ? [normalize(entry.arabic), normalize(entry.title)]
    : [normalize(entry.error), ...(entry.variants || []).map(normalize)];

  for (let i = 0; i < fields.length; i++) {
    const text = fields[i];
    if (!text) continue;
    // The entry that owns the error text outranks an entry that only lists it as a
    // variant, so two entries cannot tie on the same pasted line.
    if (text === q) return i === 0 ? 140 : 130;
    if (q.length >= 4 && text.includes(q)) score = Math.max(score, i === 0 ? 105 : 100);
    if (text.length >= 12 && q.includes(text)) score = Math.max(score, 95);
  }

  if (qTokens.length) {
    const primary = isArabic ? entry.arabic : [entry.error, ...(entry.variants || [])].join(" ");
    const stats = overlapStats(qTokens, primary, weights);
    score = Math.max(score, Math.round(stats.overlap * 90));
    // One distinctive word is enough to surface an entry inside a longer sentence,
    // which is how Arabic questions arrive: the rest of the words dilute the overlap.
    if (stats.best >= 0.2) score = Math.max(score, Math.round(30 + stats.overlap * 60));

    const context = [entry.title, entry.means, (entry.tags || []).join(" "), entry.id].join(" ");
    score = Math.max(score, Math.round(weightedOverlap(qTokens, context, weights) * 55));
  }

  // A longer paste carries more signal than a single word, so give it a small edge.
  if (score > 0) score += Math.min(10, Math.floor(q.length / 12));
  return score;
}

/** Best score over every line of a pasted log, so one bad line cannot hide the error. */
export function scoreText(text, entry, weights) {
  const lines = String(text == null ? "" : text)
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  if (lines.length === 0) return 0;
  let best = scoreEntry(text, entry, weights);
  for (const line of lines) {
    best = Math.max(best, scoreEntry(line, entry, weights));
  }
  return best;
}

export function search(text, entries, options = {}) {
  const limit = options.limit || 8;
  const threshold = options.threshold == null ? 30 : options.threshold;
  if (!normalize(text)) return [];
  const weights = buildWeights(entries);
  return entries
    .map((entry) => ({ entry, score: scoreText(text, entry, weights) }))
    .filter((hit) => hit.score >= threshold)
    .sort((a, b) => b.score - a.score || a.entry.id.localeCompare(b.entry.id))
    .slice(0, limit);
}
