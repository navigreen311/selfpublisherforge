import { redirect } from "next/navigation";

// The children's book studio is /specialty/childrens-books. The page that used
// to live here called the deleted /api/v1/specialty-books routes (D-1).
export default function LegacyChildrensBooksPage() {
  redirect("/specialty/childrens-books");
}
