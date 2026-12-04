import { redirect } from "next/navigation";

// The specialty studios live under /specialty/*; this old entry point (still
// linked from the command palette) forwards to the children's book studio.
export default function SpecialtyBooksIndexPage() {
  redirect("/specialty/childrens-books");
}
