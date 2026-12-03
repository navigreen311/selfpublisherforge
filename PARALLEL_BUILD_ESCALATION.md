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

**What P-06 did instead:** `src/app/(dashboard)/settings/webhooks/page.tsx` wraps its
content in a nested `NextIntlClientProvider` that adds the `webhooks` namespace to the
inherited messages. It is harmless once `providers.tsx` is fixed and can then be
reduced to `<WebhooksManager />`.

**Suggested fix (owner: coordinator / P-24):** import every namespace in
`supportedNamespaces` into `providers.tsx` (or build the map from `config.ts`).
