# Escalation from P-06 (webhooks)

## `frontend/src/components/providers.tsx` does not load the new i18n namespaces

**What:** The client-side `NextIntlClientProvider` in `src/components/providers.tsx`
imports a fixed list of `messages/en/<namespace>.json` files. The namespaces P-00
created for the platform-sprint pages (`webhooks`, `team`, `royalties`, `tax`,
`forecast`, `pen-names`, `series`, `favorites`, `preferences`, `dictation`,
`proof-orders`, `privacy`, `bulk-ops`) are listed in `src/i18n/config.ts` but not
imported there, so `useTranslations("<namespace>")` in a client component finds no
messages (`npm run build` logs `MISSING_MESSAGE: webhooks (en)` while prerendering,
and the page would show raw key paths).

**Why it matters to every new-page package:** each of them hits the same gap.
`providers.tsx` is a shared file none of us owns.

**Status:** resolved by coordinator PR #40, which registers all 14 new en
namespaces in `providers.tsx`. P-06's page-local provider workaround has been
removed; `/settings/webhooks` uses the global provider.

**Suggested fix (owner: coordinator / P-24):** import every namespace in
`supportedNamespaces` into `providers.tsx` (or build the map from `config.ts`).
