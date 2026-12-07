"use client";

import { useParams } from "next/navigation";
import { ProofOrderDetailView } from "@/modules/proof-orders/components/ProofOrderDetailView";

export default function ProofOrderDetailPage() {
  const params = useParams<{ id: string }>();
  return <ProofOrderDetailView id={params?.id ?? ""} />;
}
