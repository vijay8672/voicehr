/**
 * Telugu script → everyday Latin spelling ("Tenglish" style: mee, leave, cheyandi).
 *
 * Gemini writes its own speech out in Telugu script when a reply is mostly Telugu, even in a conversation the
 * user is having in romanised Tenglish. On screen that looks like a switch of language. When the user writes
 * in Latin letters, the transcript shows the assistant's Telugu in Latin letters too. The audio is unchanged.
 */

const VOWELS: Record<string, string> = {
  "అ": "a", "ఆ": "aa", "ఇ": "i", "ఈ": "ee", "ఉ": "u", "ఊ": "oo", "ఋ": "ru", "ౠ": "ruu",
  "ఎ": "e", "ఏ": "e", "ఐ": "ai", "ఒ": "o", "ఓ": "o", "ఔ": "au",
};

const CONSONANTS: Record<string, string> = {
  "క": "k", "ఖ": "kh", "గ": "g", "ఘ": "gh", "ఙ": "n",
  "చ": "ch", "ఛ": "chh", "జ": "j", "ఝ": "jh", "ఞ": "n",
  "ట": "t", "ఠ": "th", "డ": "d", "ఢ": "dh", "ణ": "n",
  "త": "t", "థ": "th", "ద": "d", "ధ": "dh", "న": "n",
  "ప": "p", "ఫ": "f", "బ": "b", "భ": "bh", "మ": "m",
  "య": "y", "ర": "r", "ఱ": "r", "ల": "l", "ళ": "l", "ఴ": "zh", "వ": "v",
  "శ": "sh", "ష": "sh", "స": "s", "హ": "h",
};

const SIGNS: Record<string, string> = {
  "ా": "aa", "ి": "i", "ీ": "ee", "ు": "u", "ూ": "oo", "ృ": "ru", "ౄ": "ruu",
  "ె": "e", "ే": "e", "ై": "ai", "ొ": "o", "ో": "o", "ౌ": "au",
};

const VIRAMA = "్";
const ANUSVARA = "ం";
const LIPS = new Set(["ప", "ఫ", "బ", "భ", "మ"]);
const TELUGU = /[ఀ-౿]/;

export function hasTelugu(text: string): boolean {
  return TELUGU.test(text);
}

export function teluguToLatin(text: string): string {
  const chars = Array.from(text.normalize("NFC"));
  let out = "";
  for (let i = 0; i < chars.length; i++) {
    const c = chars[i] ?? "";
    const next = chars[i + 1];
    if (c in CONSONANTS) {
      out += CONSONANTS[c];
      if (next === VIRAMA) i++;
      else if (next && next in SIGNS) {
        out += SIGNS[next];
        i++;
      } else out += "a";
    } else if (c in VOWELS) {
      out += VOWELS[c];
    } else if (c === ANUSVARA) {
      out += next && next in CONSONANTS ? (LIPS.has(next) ? "m" : "n") : "m";
    } else if (c === "ః") {
      out += "h";
    } else if (c === "ఁ") {
      out += "n";
    } else if (c >= "౦" && c <= "౯") {
      out += String(c.charCodeAt(0) - "౦".charCodeAt(0));
    } else if (c === "\u200c" || c === "\u200d") {
      // zero-width joiners carry no sound
    } else {
      out += c;
    }
  }
  return out;
}

// English words Gemini writes in Telugu script. Spelled back in English, with any Telugu ending kept
// ("పెండింగ్‌లో" → "pendinglo"). Longest keys first so "రిక్వెస్ట్" wins over shorter prefixes.
const LOANWORDS: [string, string][] = (
  [
    ["లీవ్స్", "leaves"], ["లీవ్", "leave"], ["రిక్వెస్ట్", "request"], ["రిక్వస్ట్", "request"],
    ["సబ్మిట్", "submit"], ["మేనేజర్", "manager"], ["అప్రూవల్", "approval"], ["అప్రూవ్", "approve"],
    ["రిజెక్ట్", "reject"], ["పెండింగ్", "pending"], ["బ్యాలెన్స్", "balance"], ["క్యాజువల్", "casual"],
    ["క్యాష్యువల్", "casual"], ["సిక్", "sick"], ["ఎర్న్డ్", "earned"], ["అప్లై", "apply"],
    ["కన్ఫర్మ్", "confirm"], ["క్యాన్సిల్", "cancel"], ["చెక్-ఇన్", "check-in"], ["చెక్", "check"],
    ["ఎస్", "yes"], ["ఓకే", "ok"], ["సారీ", "sorry"], ["థాంక్యూ", "thank you"], ["పాలసీ", "policy"],
    ["ఆడిట్", "audit"], ["స్టాక్", "stock"], ["డేట్", "date"], ["హాఫ్", "half"], ["డే", "day"],
    ["మండే", "Monday"], ["ట్యూస్‌డే", "Tuesday"], ["వెడ్నెస్‌డే", "Wednesday"], ["థర్స్‌డే", "Thursday"],
    ["ఫ్రైడే", "Friday"], ["సాటర్డే", "Saturday"], ["సండే", "Sunday"], ["డిసెంబర్", "December"],
    ["జనవరి", "January"], ["రిఫరెన్స్", "reference"], ["నంబర్", "number"],
  ] as [string, string][]
)
  .map(([te, en]): [string, string] => [te.replace(/[\u200c\u200d]/g, ""), en])
  .sort((x, y) => y[0].length - x[0].length);

function romaniseWord(word: string): string {
  const w = word.replace(/[\u200c\u200d]/g, "");
  for (const [te, en] of LOANWORDS) if (w.startsWith(te)) return en + teluguToLatin(w.slice(te.length));
  return teluguToLatin(w);
}

/** Capitalise the first letter of each sentence, as the romanised replies already are. */
export function romaniseReply(text: string): string {
  const latin = text.normalize("NFC").replace(/[ఀ-౿\u200c\u200d]+/g, romaniseWord);
  return latin.replace(/(^|[.!?]\s+)([a-z])/g, (_, p: string, ch: string) => p + ch.toUpperCase());
}
