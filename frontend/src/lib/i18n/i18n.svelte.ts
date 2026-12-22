import { en } from "./en";
import { englishParam, recordSwitched } from "./labelReveal";
import { NEVER_SWITCH } from "./neverSwitch";

export type MessageKey = keyof typeof en;
export type PluralMessage = {
  other: string;
  zero?: string;
  one?: string;
  two?: string;
  few?: string;
  many?: string;
};
export type Message = string | PluralMessage;
export type Params = Record<string, string | number>;

// Reactive: templates calling t() re-render when the locale or the switched set changes.
let locale = $state("en");

// Which keys show the target language (design-xqqz2-ui-catalogs-2026-12.md § 3).
// Empty for everyone until the switch rule (tunatale-xqqz.4) fills it from SRS
// state; "all" is the layout preview (?ui-preview=all).
export type Switched = ReadonlySet<MessageKey> | "all";
let switched = $state<Switched>(new Set());

const catalogs: Record<string, Partial<Record<MessageKey, Message>>> = { en };

export function getLocale(): string {
  return locale;
}

export function setLocale(code: string): void {
  // A switched set belongs to one language: until /switched answers for the new
  // one, every key the old language switched would show the new language's text
  // (tunatale-xqqz.9 F5). The layout preview ("all") is not a learner's set.
  if (code !== locale && switched !== "all") switched = new Set();
  locale = code;
}

export function setSwitched(next: Switched): void {
  switched = next;
}

export function registerCatalog(
  code: string,
  messages: Partial<Record<MessageKey, Message>>,
): void {
  const existing = catalogs[code];
  catalogs[code] = existing ? { ...existing, ...messages } : messages;
}

// Test hook for the UI rot guard (tests/ui-strings/, tunatale-xqqz.5): vitest
// records every message t() returns, so a visible string with no t() behind it
// can be told apart. The slot lives on globalThis rather than in this module
// because several suites call vi.resetModules(): the fresh module instance they
// import must still report to the same observer. Unset in production.
export type TranslateObserver = (key: MessageKey, out: string) => void;
const OBSERVER = Symbol.for("tunatale.translateObserver");
type ObserverSlot = { [OBSERVER]?: TranslateObserver | null };

export function setTranslateObserver(fn: TranslateObserver | null): void {
  (globalThis as ObserverSlot)[OBSERVER] = fn;
}

/** *params* with any switched label among them in English ("Sabot: Mga semana"). */
function inEnglish(params: Params): Params {
  return Object.fromEntries(
    Object.entries(params).map(([k, v]) => [k, typeof v === "string" ? englishParam(v) : v]),
  );
}

export function t(key: MessageKey, params?: Params): string {
  const resolved = resolve(key);
  const out = resolved === undefined ? key : format(resolved.message, resolved.lang, params);
  // A target-language label remembers its English for the long-press reveal.
  if (resolved !== undefined && resolved.lang !== "en" && Object.hasOwn(en, key))
    recordSwitched(out, format(en[key], "en", params && inEnglish(params)));
  (globalThis as ObserverSlot)[OBSERVER]?.(key, out);
  return out;
}

/** The language *key* is shown in now: the locale once it is switched and the catalog has it,
 * else English. A value formatted into the message (a date, a number) follows it, so an English
 * sentence never carries a date in the app language's format (owner's phone, 2026-12-10). */
export function messageLocale(key: MessageKey): string {
  return resolve(key)?.lang ?? "en";
}

/**
 * *lang* when this browser can format dates and numbers in it, else English
 * (tunatale-vt7t). A browser with no data for a language formats in the
 * device's own instead: the owner's phone showed a Cebuano date as "10. des.",
 * its Norwegian. Every toLocale*String / Intl call passes its locale through
 * here (the G6 scan).
 */
export function formatLocale(lang: string): string {
  const known =
    Intl.DateTimeFormat.supportedLocalesOf([lang]).length > 0 &&
    Intl.NumberFormat.supportedLocalesOf([lang]).length > 0;
  return known ? lang : "en";
}

// The target entry only when the catalog has the key AND it is switched AND it
// is not a never-switch key; otherwise English, tagged "en" so its plural rule
// is English's.
function resolve(key: MessageKey): { message: Message; lang: string } | undefined {
  const catalog = catalogs[locale];
  const isSwitched = !NEVER_SWITCH.has(key) && (switched === "all" || switched.has(key));
  if (isSwitched && catalog && Object.hasOwn(catalog, key))
    return { message: catalog[key]!, lang: locale };
  if (Object.hasOwn(en, key)) return { message: en[key], lang: "en" };
  return undefined;
}

function format(message: Message, lang: string, params?: Params): string {
  if (typeof message === "string") return interpolate(message, params);
  const plural = message;
  if (params?.count === undefined) return interpolate(plural.other, params);
  const category = new Intl.PluralRules(lang).select(Number(params.count));
  return interpolate(plural[category] ?? plural.other, params);
}

function interpolate(text: string, params?: Params): string {
  if (params === undefined) return text;
  return text.replace(/\{(\w+)\}/g, (match, name: string) => {
    return Object.hasOwn(params, name) ? String(params[name]) : match;
  });
}
