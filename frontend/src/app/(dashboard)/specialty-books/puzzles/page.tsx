import { redirect } from "next/navigation";

// The puzzle studio, wired to the puzzle generators, is /specialty/puzzle-books.
// This path used to render a "Coming soon" placeholder.
export default function LegacyPuzzleBooksPage() {
  redirect("/specialty/puzzle-books");
}
