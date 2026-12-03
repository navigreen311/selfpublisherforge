"use client";

import { useMemo, useState } from "react";
import { Card } from "@/components/ui/card";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableFooter,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
  ResponsiveContainer,
  Cell,
} from "recharts";
import { AlertTriangle, Info } from "lucide-react";
import { useRoyaltyAnalysis } from "../hooks";

interface RoyaltyRow {
  book: string;
  price?: number;
  format: string;
  rate?: string;
  units: number;
  revenue: number;
  royalty: number;
}

interface RoyaltyBreakdownProps {
  /** Highlights this price in the per-sale chart; nothing is highlighted when unknown. */
  currentPrice?: number;
}

export function RoyaltyBreakdown({ currentPrice }: RoyaltyBreakdownProps) {
  const [period, setPeriod] = useState("30d");

  // Fetch royalty analysis from API
  const { data: analysisData } = useRoyaltyAnalysis(period);

  // Table rows come from the API only. (It used to fall back to invented
  // books, sales and royalties whenever the analysis was empty.)
  const royaltyRows = useMemo<RoyaltyRow[]>(() => {
    if (analysisData?.rows && analysisData.rows.length > 0) {
      return analysisData.rows.map((row) => ({
        book: row.book_title,
        price: row.price,
        format: row.format,
        rate: `${Math.round(row.royalty_rate * 100)}%`,
        units: row.units,
        revenue: row.revenue,
        royalty: row.royalty,
      }));
    }
    return [];
  }, [analysisData]);

  // Totals
  const totalRevenue = royaltyRows.reduce((sum, r) => sum + r.revenue, 0);
  const totalRoyalty = royaltyRows.reduce((sum, r) => sum + r.royalty, 0);
  // effective_rate is a fraction (0.68); it used to be printed as "0.68%".
  const effectiveRate =
    totalRevenue > 0
      ? Math.round((analysisData?.effective_rate ?? totalRoyalty / totalRevenue) * 1000) / 10
      : null;

  // Optimization tips from the API only.
  const tips = useMemo(
    () =>
      (analysisData?.optimization_tips ?? []).map((tip, idx) => ({
        type: idx === 0 && royaltyRows.length > 0 ? ("warning" as const) : ("info" as const),
        text: tip,
      })),
    [analysisData, royaltyRows.length]
  );

  // --- Existing bar chart data ---
  const pricePoints = [
    0.99, 1.99, 2.99, 3.99, 4.99, 5.99, 6.99, 7.99, 8.99, 9.99, 10.99, 11.99, 12.99,
  ];

  const getRoyaltyRate = (price: number): number => {
    if (price >= 2.99 && price <= 9.99) return 0.7;
    return 0.35;
  };

  // Royalty per sale at each price under the KDP ebook tiers: a rule, not an
  // estimate. (The chart used to multiply this by an invented demand curve.)
  const barData = pricePoints.map((price) => {
    const royaltyRate = getRoyaltyRate(price);
    const royaltyPerSale = Math.round(price * royaltyRate * 100) / 100;

    return {
      price: `$${price.toFixed(2)}`,
      priceValue: price,
      royaltyRate: royaltyRate * 100,
      royaltyPerSale,
      isCurrent: currentPrice != null && Math.abs(price - currentPrice) < 0.01,
    };
  });

  return (
    <div className="space-y-6">
      {/* Header with Period Selector */}
      <Card className="p-6">
        <div className="flex items-center justify-between mb-6">
          <h3 className="text-lg font-semibold">Royalty Analysis</h3>
          <Select value={period} onValueChange={setPeriod}>
            <SelectTrigger className="w-[180px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="30d">Last 30 Days</SelectItem>
              <SelectItem value="90d">Last 90 Days</SelectItem>
              <SelectItem value="365d">Last 12 Months</SelectItem>
            </SelectContent>
          </Select>
        </div>

        {/* Royalty Analysis Table */}
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Book</TableHead>
              <TableHead className="text-right">Price</TableHead>
              <TableHead>Format</TableHead>
              <TableHead className="text-right">Royalty Rate</TableHead>
              <TableHead className="text-right">Units</TableHead>
              <TableHead className="text-right">Revenue</TableHead>
              <TableHead className="text-right">Royalty</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {royaltyRows.length === 0 && (
              <TableRow>
                <TableCell colSpan={7} className="text-center text-muted-foreground py-8">
                  No royalty records for this period. Import a royalty report to see the breakdown.
                </TableCell>
              </TableRow>
            )}
            {royaltyRows.map((row, idx) => (
              <TableRow key={idx}>
                <TableCell className="font-medium">{row.book}</TableCell>
                <TableCell className="text-right">
                  {row.price != null ? `$${row.price.toFixed(2)}` : "--"}
                </TableCell>
                <TableCell>{row.format}</TableCell>
                <TableCell className="text-right">{row.rate ?? "--"}</TableCell>
                <TableCell className="text-right">{row.units.toLocaleString()}</TableCell>
                <TableCell className="text-right">${row.revenue.toLocaleString()}</TableCell>
                <TableCell className="text-right font-medium">
                  ${row.royalty.toLocaleString()}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
          <TableFooter>
            <TableRow>
              <TableCell colSpan={5} className="font-semibold">
                Total
              </TableCell>
              <TableCell className="text-right font-semibold">
                ${totalRevenue.toLocaleString()}
              </TableCell>
              <TableCell className="text-right font-semibold">
                ${totalRoyalty.toLocaleString()}
              </TableCell>
            </TableRow>
          </TableFooter>
        </Table>

        <p className="mt-3 text-sm text-muted-foreground">
          Effective royalty rate:{" "}
          <span className="font-semibold">{effectiveRate == null ? "—" : `${effectiveRate}%`}</span>
        </p>
      </Card>

      {/* Royalty Optimization Tips */}
      <Card className="p-6">
        <h3 className="text-lg font-semibold mb-4">Optimization Tips</h3>
        <div className="space-y-4">
          {tips.map((tip, idx) => (
            <div
              key={idx}
              className={`flex gap-3 p-4 rounded-lg ${
                tip.type === "warning"
                  ? "bg-amber-50 dark:bg-amber-950 border border-amber-200 dark:border-amber-800"
                  : "bg-blue-50 dark:bg-blue-950 border border-blue-200 dark:border-blue-800"
              }`}
            >
              {tip.type === "warning" ? (
                <AlertTriangle className="h-5 w-5 text-amber-600 dark:text-amber-400 mt-0.5 flex-shrink-0" />
              ) : (
                <Info className="h-5 w-5 text-blue-600 dark:text-blue-400 mt-0.5 flex-shrink-0" />
              )}
              <p className="text-sm leading-relaxed">{tip.text}</p>
            </div>
          ))}
        </div>
      </Card>

      {/* Existing Royalty by Price Point Chart */}
      <Card className="p-6">
        <h3 className="text-lg font-semibold mb-6">Royalty per Sale by Price Point (KDP ebook tiers)</h3>

        <ResponsiveContainer width="100%" height={300}>
          <BarChart data={barData}>
            <CartesianGrid strokeDasharray="3 3" />
            <XAxis dataKey="price" tick={{ fontSize: 12 }} />
            <YAxis
              tick={{ fontSize: 12 }}
              label={{ value: "Royalty per sale ($)", angle: -90, position: "insideLeft" }}
            />
            <Tooltip
              content={({ active, payload }) => {
                if (!active || !payload || !payload.length) return null;
                const d = payload[0].payload;
                return (
                  <div className="bg-background border rounded-lg shadow-lg p-3">
                    <p className="font-medium mb-1">{d.price}</p>
                    <p className="text-sm">
                      Royalty Rate: <span className="font-medium">{d.royaltyRate}%</span>
                    </p>
                    <p className="text-sm">
                      Per Sale: <span className="font-medium">${d.royaltyPerSale.toFixed(2)}</span>
                    </p>

                  </div>
                );
              }}
            />
            <Legend />
            <Bar dataKey="royaltyPerSale" name="Royalty per sale ($)" radius={[4, 4, 0, 0]}>
              {barData.map((entry, index) => (
                <Cell
                  key={`cell-${index}`}
                  fill={entry.isCurrent ? "#2563eb" : entry.royaltyRate === 70 ? "#16a34a" : "#94a3b8"}
                />
              ))}
            </Bar>
          </BarChart>
        </ResponsiveContainer>

        {/* Royalty Tiers Info */}
        <div className="mt-6 grid grid-cols-1 md:grid-cols-2 gap-4">
          <div className="p-4 bg-green-50 dark:bg-green-950 rounded-lg">
            <div className="flex items-center justify-between mb-2">
              <h4 className="font-medium">70% Royalty Tier</h4>
              <span className="text-2xl font-bold text-green-600">70%</span>
            </div>
            <p className="text-sm text-muted-foreground">
              Price range: <span className="font-medium">$2.99 - $9.99</span>
            </p>
            <p className="text-xs text-muted-foreground mt-1">
              Maximum royalty rate for ebooks priced within this range
            </p>
          </div>

          <div className="p-4 bg-slate-50 dark:bg-slate-950 rounded-lg">
            <div className="flex items-center justify-between mb-2">
              <h4 className="font-medium">35% Royalty Tier</h4>
              <span className="text-2xl font-bold text-slate-600">35%</span>
            </div>
            <p className="text-sm text-muted-foreground">
              Price range: <span className="font-medium">$0.99 - $2.98, $10.00+</span>
            </p>
            <p className="text-xs text-muted-foreground mt-1">
              Lower royalty rate for books priced outside the 70% tier
            </p>
          </div>
        </div>

      </Card>
    </div>
  );
}
