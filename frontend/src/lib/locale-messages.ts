import { deepMerge, isValidLocale, supportedNamespaces, type Locale } from "@/i18n/config";

type Messages = Record<string, unknown>;

/**
 * Loads the client-side messages for a non-English locale: messages/{locale}.json
 * plus every messages/{locale}/{namespace}.json, merged the same way as
 * i18n/request.ts, then laid over the English messages so a key that is
 * missing in the translation still renders in English rather than as a raw
 * key path. Loaded on demand, so English-only users never download them.
 */
export async function loadLocaleMessages(locale: Locale, english: Messages): Promise<Messages> {
  if (locale === "en" || !isValidLocale(locale)) return english;

  let merged: Messages = (await import(`../messages/${locale}.json`)).default as Messages;
  for (const namespace of supportedNamespaces) {
    try {
      const file = (await import(`../messages/${locale}/${namespace}.json`)).default as Messages;
      merged = deepMerge(merged, { [namespace]: file });
    } catch {
      // No file for this namespace in this locale: English covers it.
    }
  }
  return deepMerge(english, merged);
}
