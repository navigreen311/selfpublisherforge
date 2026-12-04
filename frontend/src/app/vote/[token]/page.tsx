"use client";

import { useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { Loader2, CheckCircle2, ImageIcon } from "lucide-react";
import { api } from "@/lib/api";
import { useTranslations } from "@/hooks/use-translations";
import type { CastVoteResponse, PublicABTest } from "@/modules/cover-design/types";

/**
 * Public cover A/B vote page (no login). The author shares /vote/{share_token};
 * the page reads GET /api/v1/covers/vote/{token} and votes with
 * POST /api/v1/covers/vote/{token}.
 *
 * One vote per browser: the backend counts one vote per voter fingerprint per
 * test, and the page sends a random per-browser fingerprint kept in
 * localStorage. It also remembers locally that this browser voted, so a
 * returning visitor sees the thank-you state instead of the ballot.
 */

const FINGERPRINT_KEY = "spf-vote-fingerprint";
const votedKey = (token: string) => `spf-voted-${token}`;

function readStorage(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStorage(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Private mode / blocked storage: the backend's fingerprint rule still applies.
  }
}

function browserFingerprint(): string {
  const existing = readStorage(FINGERPRINT_KEY);
  if (existing) return existing;
  const fresh =
    typeof crypto !== "undefined" && "randomUUID" in crypto
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  writeStorage(FINGERPRINT_KEY, fresh);
  return fresh;
}

type LoadState =
  | { kind: "loading" }
  | { kind: "not-found" }
  | { kind: "error" }
  | { kind: "ready"; test: PublicABTest };

function errorStatus(err: unknown): number | undefined {
  return (err as { response?: { status?: number } })?.response?.status;
}

export default function PublicVotePage() {
  const params = useParams();
  const token = (params?.token as string) ?? "";
  const t = useTranslations("cover-design");

  const [load, setLoad] = useState<LoadState>({ kind: "loading" });
  const [submitting, setSubmitting] = useState<string | null>(null);
  const [voted, setVoted] = useState(false);
  const [closed, setClosed] = useState(false);
  const [results, setResults] = useState<Record<string, number> | null>(null);
  const [voteError, setVoteError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setVoted(readStorage(votedKey(token)) === "1");
    api
      .get<{ data: PublicABTest }>(`/api/v1/covers/vote/${encodeURIComponent(token)}`)
      .then(({ data }) => {
        if (cancelled) return;
        setLoad({ kind: "ready", test: data.data });
        if (data.data.status !== "active") setClosed(true);
      })
      .catch((err) => {
        if (cancelled) return;
        setLoad({ kind: errorStatus(err) === 404 ? "not-found" : "error" });
      });
    return () => {
      cancelled = true;
    };
  }, [token]);

  const vote = async (coverId: string) => {
    setSubmitting(coverId);
    setVoteError(false);
    try {
      const { data } = await api.post<{ data: CastVoteResponse }>(
        `/api/v1/covers/vote/${encodeURIComponent(token)}`,
        { cover_id: coverId, voter_fingerprint: browserFingerprint() }
      );
      writeStorage(votedKey(token), "1");
      setVoted(true);
      setResults(data.data.votes_by_cover);
    } catch (err) {
      const status = errorStatus(err);
      if (status === 410) setClosed(true);
      else if (status === 404) setLoad({ kind: "not-found" });
      else setVoteError(true);
    } finally {
      setSubmitting(null);
    }
  };

  if (load.kind === "loading") {
    return (
      <main className="min-h-screen flex items-center justify-center" aria-busy="true">
        <Loader2 className="h-8 w-8 animate-spin" aria-label={t("vote.loading")} />
      </main>
    );
  }

  if (load.kind === "not-found" || load.kind === "error") {
    return (
      <main className="min-h-screen flex items-center justify-center px-4">
        <div role="alert" className="text-center max-w-md">
          <h1 className="text-xl font-semibold mb-2">
            {load.kind === "not-found" ? t("vote.notFoundTitle") : t("vote.errorTitle")}
          </h1>
          <p className="text-muted-foreground">
            {load.kind === "not-found" ? t("vote.notFoundBody") : t("vote.errorBody")}
          </p>
        </div>
      </main>
    );
  }

  const { test } = load;
  const total = results ? Object.values(results).reduce((a, b) => a + b, 0) : 0;

  return (
    <main className="min-h-screen px-4 py-10">
      <div className="max-w-4xl mx-auto space-y-6">
        <header className="text-center space-y-2">
          <h1 className="text-2xl font-bold">{test.name}</h1>
          {!voted && !closed && <p className="text-muted-foreground">{t("vote.prompt")}</p>}
        </header>

        {closed && (
          <p role="status" className="text-center font-medium">
            {t("vote.closed")}
          </p>
        )}
        {voted && !closed && (
          <p role="status" className="text-center font-medium flex items-center justify-center gap-2">
            <CheckCircle2 className="h-5 w-5 text-green-600" aria-hidden="true" /> {t("vote.thanks")}
          </p>
        )}
        {voteError && (
          <p role="alert" className="text-center text-destructive">
            {t("vote.voteFailed")}
          </p>
        )}

        <ul className="grid grid-cols-1 sm:grid-cols-2 gap-6">
          {test.covers.map((cover, index) => {
            const count = results?.[cover.id];
            return (
              <li key={cover.id} className="border rounded-lg overflow-hidden">
                <div className="aspect-[2/3] bg-muted flex items-center justify-center">
                  {cover.image_url || cover.thumbnail_url ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img
                      src={(cover.thumbnail_url || cover.image_url) as string}
                      alt={t("vote.coverAlt", { index: index + 1, title: cover.title })}
                      className="w-full h-full object-cover"
                    />
                  ) : (
                    <ImageIcon className="h-10 w-10 text-muted-foreground" aria-hidden="true" />
                  )}
                </div>
                <div className="p-4 space-y-2">
                  <p className="font-medium">{t("vote.option", { index: index + 1 })}</p>
                  {!voted && !closed && (
                    <button
                      type="button"
                      onClick={() => vote(cover.id)}
                      disabled={submitting !== null}
                      className="w-full px-4 py-2 text-sm bg-primary text-primary-foreground rounded-lg disabled:opacity-50"
                    >
                      {submitting === cover.id ? t("vote.sending") : t("vote.voteFor", { index: index + 1 })}
                    </button>
                  )}
                  {results && count !== undefined && (
                    <p className="text-sm text-muted-foreground">
                      {[
                        t(count === 1 ? "vote.voteOne" : "vote.voteMany", { count }),
                        total > 0 ? t("vote.percent", { percent: Math.round((count / total) * 100) }) : "",
                      ]
                        .filter(Boolean)
                        .join(" ")}
                    </p>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      </div>
    </main>
  );
}
