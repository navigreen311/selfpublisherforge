# P-22 escalations

Files P-22 needed but does not own. Everything below works without them; each
item says what is missing until it lands.

## 1. Mount `<PreferencesSync />` in the dashboard layout (shared file)

- File: `frontend/src/app/(dashboard)/layout.tsx`
- Change: `import { PreferencesSync } from "@/modules/preferences/components/PreferencesSync";`
  and render `<PreferencesSync />` once inside `DashboardLayout` (it renders nothing).
- Why: it is the sync-on-login effect. It loads the saved theme from the profile
  when a user signs in (server wins; localStorage stays as the cache), saves
  every later theme change (including the header toggle) to the profile, and
  sends a `/dashboard` visit to the user's default landing page once per login.
- Until then: it runs only on the P-22 pages (`/favorites`, `/settings/preferences`),
  so the theme syncs when the user visits one of them, not at sign-in.

## 2. Add a "Preferences" tab to the settings layout (shared file)

- File: `frontend/src/app/(dashboard)/settings/layout.tsx`
- Change: add `{ label: "Preferences", href: "/settings/preferences" }` to `TABS`
  (after "Profile" reads best).
- Until then: the page works at `/settings/preferences` but has no tab.

## 3. One shared helper for encrypting secrets at rest (core)

- P-06 has a Fernet helper inside `webhooks/signing.py`; the card forbids importing
  it across packages, and `core/` has none. P-22 therefore has its own,
  `settings/integrations/crypto.py`. Same pattern (Fernet, key = SHA-256 of a
  context string + `SECRET_KEY`), but its own context string, so neither can
  decrypt the other's tokens.
- Ask: a `core/secret_box.py` (or similar) that both import, with key rotation
  (MultiFernet) planned in. Moving to it does not need a data migration if it
  keeps each caller's context string.

## 4. The language preference is saved but not applied

- `frontend/src/components/providers.tsx` hard-codes `locale="en"`, and the es/de
  message files belong to P-24. The preferences tab says so on screen
  ("The interface is currently shown in English only.").
- Ask: once translations ship, the provider should read `language` from
  `GET /api/v1/preferences`.

## 5. Default landing page at login (P-01's `use-auth.ts`)

- `useAuth().login` always does `router.push("/dashboard")`. With item 1 mounted,
  PreferencesSync redirects to the saved landing page once per login. Doing it in
  `login()` would skip the brief dashboard render.

## Where other packages can add the pin toggle

`import { PinToggle } from "@/modules/preferences/components/PinToggle";`

- `/projects/[id]`: `<PinToggle itemType="project" itemId={project.id} />` (P-09)
- `/writing/[bookId]`: `<PinToggle itemType="book" itemId={bookId} />` (book owner)
- Any page: `<PinToggle itemType="page" itemId="/royalties" label="Royalties" />`.
  Candidates: `/royalties`, `/tax`, `/forecast` (P-05), `/series` (P-10),
  `/pen-names` (P-09), `/proof-orders` (P-11), `/team` (P-04).

P-22 added it only to its own `/settings/integrations` page.
