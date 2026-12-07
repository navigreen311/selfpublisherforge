/**
 * T-055 (P-24B): Spanish and German have every key English has, in every
 * message file, with the same ICU placeholders, and are real translations.
 *
 * A key missing in es/de silently falls back to English (or, server-side, to
 * the raw key path); a placeholder renamed in a translation renders "{count}"
 * literally. Both ship without an error anywhere, so this test is the gate.
 */
import fs from "fs";
import path from "path";

const MESSAGES = path.join(__dirname, "..");
const LOCALES = ["es", "de"] as const;

type Tree = { [key: string]: string | Tree };

function read(file: string): Tree {
  return JSON.parse(fs.readFileSync(file, "utf8")) as Tree;
}

function flatten(tree: Tree, prefix = "", out: Record<string, string> = {}): Record<string, string> {
  for (const [key, value] of Object.entries(tree)) {
    const full = prefix ? `${prefix}.${key}` : key;
    if (value && typeof value === "object") flatten(value, full, out);
    else out[full] = value as string;
  }
  return out;
}

/** Placeholder names (and ICU argument types) used by a message. */
function placeholders(message: string): string {
  return Array.from(message.matchAll(/\{\s*([A-Za-z0-9_]+)\s*(?:,\s*(plural|select|number|date))?/g))
    .map((m) => (m[2] ? `${m[1]}:${m[2]}` : m[1]))
    .sort()
    .join("|");
}

const englishFiles = [
  "en.json",
  ...fs
    .readdirSync(path.join(MESSAGES, "en"))
    .filter((f) => f.endsWith(".json"))
    .map((f) => `en/${f}`),
];

const localeFile = (enFile: string, locale: string) => path.join(MESSAGES, enFile.replace(/^en/, locale));

describe.each(LOCALES)("%s messages", (locale) => {
  it.each(englishFiles)(`%s has a ${locale} file with exactly the English keys`, (enFile) => {
    const target = localeFile(enFile, locale);
    expect(fs.existsSync(target)).toBe(true);
    const en = flatten(read(path.join(MESSAGES, enFile)));
    const tr = flatten(read(target));
    expect(Object.keys(tr).sort()).toEqual(Object.keys(en).sort());
  });

  it.each(englishFiles)(`%s keeps every ICU placeholder in ${locale}`, (enFile) => {
    const en = flatten(read(path.join(MESSAGES, enFile)));
    const tr = flatten(read(localeFile(enFile, locale)));
    const mismatched = Object.keys(en).filter(
      (key) => typeof tr[key] !== "string" || tr[key].trim() === "" || placeholders(tr[key]) !== placeholders(en[key])
    );
    expect(mismatched).toEqual([]);
  });

  it(`is a translation, not a copy of English`, () => {
    let multiWord = 0;
    let copied = 0;
    for (const enFile of englishFiles) {
      const en = flatten(read(path.join(MESSAGES, enFile)));
      const tr = flatten(read(localeFile(enFile, locale)));
      for (const [key, value] of Object.entries(en)) {
        // Sentences only: single words ("Status", "PDF") and product names
        // are legitimately the same in every language.
        if ((value.match(/[A-Za-z]{3,}/g) ?? []).length < 3) continue;
        multiWord += 1;
        if (tr[key] === value) copied += 1;
      }
    }
    expect(multiWord).toBeGreaterThan(1000);
    expect(copied / multiWord).toBeLessThan(0.01);
  });
});
