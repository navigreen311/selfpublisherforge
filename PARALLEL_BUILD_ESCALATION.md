# P-04 escalations

## E-1 — users_router shadows the organization router (P-01's files)

`main.py` mounts `users_router` (prefix `/api/v1`) before `organization_router`
(prefix `/api/v1/orgs`). users_router declares `GET /orgs/{org_id}`,
`GET /orgs/{org_id}/members` and `DELETE /orgs/{org_id}/members/{user_id}`
(plus `POST /orgs/{org_id}/invite` and `PATCH /orgs/{org_id}/members/{user_id}/role`),
so the organization router's copies of the first three were unreachable.

What P-04 did within its own files: removed the three dead handlers from
`organization/router.py`, and put the real member/role/invitation API at
`/api/v1/team/*` (the team router, already mounted, no org id in the path).
The `/orgs/{org_id}/invitations` family is not shadowed and is now real.

What is left, in `users/**` (P-01, must not touch): the users_router member
routes still run `UserService`, which has different semantics from the team API:

* `DELETE /orgs/{org_id}/members/{user_id}` soft-deletes the user's account
  (`deleted_at`), which ends their access but also destroys the account (the
  email stays taken by the unique constraint), and leaves their sessions
  unrevoked and API keys active. The team API detaches them into a personal
  workspace and revokes sessions and keys.
* `POST /orgs/{org_id}/invite` writes the legacy `invitations` table, which
  has no token column (nothing can accept it) and sends no email.
* no last-owner protection on role change.

Ask: P-01 (or a follow-up) either deletes those users_router routes or makes
them delegate to `app.modules.organization.service` (`remove_member`,
`create_invitation`, `change_member_role`, `list_members`), and the frontend
`src/modules/users/hooks.ts` member/invite hooks move to `/api/v1/team/*`.
Then the legacy `invitations` table and `app.models.organization.Invitation`
can be dropped.

## E-2 — session revocation call writes a slightly misleading audit row

`remove_member` and the accept-as-existing-user flow call
`UserService.revoke_other_sessions(db, user_id, None)` as the card asks. That
function records `session.revoked_others` with `actor_user_id = <the removed
member>` and `org_id = get_current_org()`. P-04 additionally records its own
`member.removed` / `member.left` row with the real actor, so nothing is lost,
but P-01 may want an `actor_user_id` parameter on that function.

## E-3 — the app's client i18n provider does not load the new namespaces (shared file)

`frontend/src/components/providers.tsx` builds the `NextIntlClientProvider`
messages from a hard-coded import list. P-00 registered the sprint's new
namespaces (`team`, `royalties`, `tax`, `webhooks`, `privacy`, ...) in
`src/i18n/config.ts` only, so on the client `useTranslations("team")` finds
nothing (`next build` logged `MISSING_MESSAGE: team (en)` while prerendering
`/team`), and pages would show raw key paths. This affects every package that
fills one of those namespace files.

P-04's workaround, in its own files: `src/modules/team/TeamIntlProvider.tsx`
merges `messages/en/team.json` into a nested provider around the two team
pages, and becomes a pass-through once the app provider carries `team`.

Ask (P-00 / P-24, owner of providers.tsx): import each new
`messages/en/<namespace>.json` there (or build the list from
`supportedNamespaces`), after which `TeamIntlProvider` can be deleted.
