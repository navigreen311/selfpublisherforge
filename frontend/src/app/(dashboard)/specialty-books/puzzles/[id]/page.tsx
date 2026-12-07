import { redirect } from "next/navigation";

export default async function LegacyPuzzleBookPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  redirect(`/specialty/puzzle-books/${encodeURIComponent(id)}`);
}
