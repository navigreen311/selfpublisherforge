import { redirect } from "next/navigation";

export default async function LegacyChildrensBookPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  redirect(`/specialty/childrens-books/${encodeURIComponent(id)}`);
}
