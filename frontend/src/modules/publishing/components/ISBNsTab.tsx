"use client";

import { useMemo, useState } from "react";
import { Plus, Barcode, Download, Info } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { toast } from "sonner";
import { useBooks } from "@/modules/writing/hooks";
import {
  downloadISBNBarcode,
  useCreateISBN,
  useISBNs,
  useUpdateISBN,
} from "../hooks";
import type { ISBN, ISBNFormat, ISBNStatus } from "../types";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const ISBN_FORMATS: { value: ISBNFormat; label: string }[] = [
  { value: "print", label: "Print" },
  { value: "hardcover", label: "Hardcover" },
  { value: "ebook", label: "Ebook" },
  { value: "audiobook", label: "Audiobook" },
];

const FORMAT_LABEL: Record<string, string> = Object.fromEntries(
  ISBN_FORMATS.map((f) => [f.value, f.label]),
);

const STATUS_LABEL: Record<ISBNStatus, string> = {
  available: "Available",
  assigned: "In Use",
  retired: "Retired",
};

const STATUS_VARIANT: Record<ISBNStatus, "default" | "secondary" | "destructive"> = {
  available: "default",
  assigned: "secondary",
  retired: "destructive",
};

const NO_BOOK = "__none__";

/** 13 digits with a valid ISBN-13 check digit (the server checks too). */
export function isValidISBN13(value: string): boolean {
  if (!/^\d{13}$/.test(value)) return false;
  const sum = value
    .split("")
    .reduce((acc, d, i) => acc + Number(d) * (i % 2 === 0 ? 1 : 3), 0);
  return sum % 10 === 0;
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export function ISBNsTab() {
  const { data: isbns = [], isLoading, error } = useISBNs();
  const { data: books = [] } = useBooks();
  const createISBN = useCreateISBN();
  const updateISBN = useUpdateISBN();

  // Add-ISBN dialog state
  const [dialogOpen, setDialogOpen] = useState(false);
  const [newIsbn, setNewIsbn] = useState("");
  const [newFormat, setNewFormat] = useState<ISBNFormat>("print");
  const [newBookId, setNewBookId] = useState<string>(NO_BOOK);
  const [isbnError, setIsbnError] = useState("");

  // Barcode state
  const [barcodeIsbnId, setBarcodeIsbnId] = useState<string>("");
  const [downloading, setDownloading] = useState(false);

  const unassignedCount = useMemo(
    () => isbns.filter((i) => i.status === "available").length,
    [isbns],
  );

  // ------ handlers ------

  const resetDialog = () => {
    setNewIsbn("");
    setNewFormat("print");
    setNewBookId(NO_BOOK);
    setIsbnError("");
  };

  const handleAddISBN = () => {
    if (!isValidISBN13(newIsbn)) {
      setIsbnError("Enter a valid 13-digit ISBN (the check digit did not match)");
      return;
    }
    createISBN.mutate(
      {
        isbn: newIsbn,
        format: newFormat,
        book_id: newBookId === NO_BOOK ? null : newBookId,
      },
      {
        onSuccess: () => {
          toast.success("ISBN added");
          resetDialog();
          setDialogOpen(false);
        },
      },
    );
  };

  const handleRetire = (entry: ISBN) => {
    updateISBN.mutate(
      { id: entry.id, status: "retired" },
      { onSuccess: () => toast.success(`ISBN ${entry.isbn} retired`) },
    );
  };

  const handleDownloadBarcode = async () => {
    const entry = isbns.find((i) => i.id === barcodeIsbnId);
    if (!entry) {
      toast.error("Please select an ISBN first");
      return;
    }
    setDownloading(true);
    try {
      await downloadISBNBarcode(entry);
    } catch {
      toast.error("Could not generate the barcode");
    } finally {
      setDownloading(false);
    }
  };

  // ------ render ------

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-2xl font-semibold tracking-tight">ISBN Management</h2>
          <p className="text-sm text-muted-foreground">
            Manage ISBNs across your books and formats.
          </p>
        </div>

        <Dialog
          open={dialogOpen}
          onOpenChange={(open) => {
            setDialogOpen(open);
            if (!open) resetDialog();
          }}
        >
          <DialogTrigger asChild>
            <Button>
              <Plus className="mr-2 h-4 w-4" />
              Add ISBN
            </Button>
          </DialogTrigger>

          <DialogContent>
            <DialogHeader>
              <DialogTitle>Add ISBN</DialogTitle>
              <DialogDescription>
                Enter a 13-digit ISBN, choose a format, and optionally assign it to a book.
              </DialogDescription>
            </DialogHeader>

            <div className="space-y-4 py-2">
              <div className="space-y-2">
                <Label htmlFor="isbn-input">ISBN (13 digits)</Label>
                <Input
                  id="isbn-input"
                  placeholder="9780306406157"
                  maxLength={13}
                  value={newIsbn}
                  onChange={(e) => {
                    setNewIsbn(e.target.value.replace(/\D/g, ""));
                    if (isbnError) setIsbnError("");
                  }}
                  error={isbnError || undefined}
                />
              </div>

              <div className="space-y-2">
                <Label>Format</Label>
                <Select value={newFormat} onValueChange={(v) => setNewFormat(v as ISBNFormat)}>
                  <SelectTrigger>
                    <SelectValue placeholder="Select format" />
                  </SelectTrigger>
                  <SelectContent>
                    {ISBN_FORMATS.map((f) => (
                      <SelectItem key={f.value} value={f.value}>
                        {f.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>

              <div className="space-y-2">
                <Label>Assign to Book (optional)</Label>
                <Select value={newBookId} onValueChange={setNewBookId}>
                  <SelectTrigger>
                    <SelectValue placeholder="None" />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={NO_BOOK}>None</SelectItem>
                    {books.map((book) => (
                      <SelectItem key={book.id} value={book.id}>
                        {book.title}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>

            <DialogFooter>
              <Button
                variant="outline"
                onClick={() => {
                  resetDialog();
                  setDialogOpen(false);
                }}
              >
                Cancel
              </Button>
              <Button onClick={handleAddISBN} disabled={createISBN.isPending}>
                {createISBN.isPending ? "Adding..." : "Add ISBN"}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </div>

      <div className="flex items-center gap-2 rounded-lg border bg-muted/40 px-4 py-3 text-sm">
        <Info className="h-4 w-4 text-muted-foreground" />
        <span>
          You have <span className="font-semibold">{unassignedCount}</span> unassigned ISBN
          {unassignedCount !== 1 ? "s" : ""}.
        </span>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="text-lg">ISBNs</CardTitle>
          <CardDescription>
            {isbns.length === 0
              ? 'No ISBNs registered yet. Click "Add ISBN" to get started.'
              : `${isbns.length} ISBN${isbns.length !== 1 ? "s" : ""} registered.`}
          </CardDescription>
        </CardHeader>

        <CardContent>
          {error ? (
            <p role="alert" className="text-sm text-red-600">
              Could not load ISBNs. Please try again.
            </p>
          ) : isLoading ? (
            <p className="text-sm text-muted-foreground">Loading ISBNs...</p>
          ) : isbns.length > 0 ? (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>ISBN</TableHead>
                  <TableHead>Format</TableHead>
                  <TableHead>Assigned To</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead className="text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {isbns.map((entry) => (
                  <TableRow key={entry.id}>
                    <TableCell className="font-mono text-sm">{entry.isbn}</TableCell>
                    <TableCell>{FORMAT_LABEL[entry.format] ?? entry.format}</TableCell>
                    <TableCell>
                      {entry.book_title ?? (
                        <span className="text-muted-foreground">Unassigned</span>
                      )}
                    </TableCell>
                    <TableCell>
                      <Badge variant={STATUS_VARIANT[entry.status] ?? "default"}>
                        {STATUS_LABEL[entry.status] ?? entry.status}
                      </Badge>
                    </TableCell>
                    <TableCell className="text-right">
                      {entry.status !== "retired" && (
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={() => handleRetire(entry)}
                          disabled={updateISBN.isPending}
                        >
                          Retire
                        </Button>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          ) : (
            <div className="rounded-lg border-2 border-dashed border-gray-300 p-12 text-center">
              <p className="text-sm text-muted-foreground">No ISBNs to display.</p>
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-lg">
            <Barcode className="h-5 w-5" />
            Barcode
          </CardTitle>
          <CardDescription>Download the EAN-13 barcode image (PNG) for a registered ISBN.</CardDescription>
        </CardHeader>

        <CardContent>
          <div className="grid gap-4 sm:grid-cols-3">
            <div className="space-y-2 sm:col-span-2">
              <Label>ISBN</Label>
              <Select value={barcodeIsbnId} onValueChange={setBarcodeIsbnId}>
                <SelectTrigger>
                  <SelectValue placeholder="Select ISBN" />
                </SelectTrigger>
                <SelectContent>
                  {isbns.length === 0 ? (
                    <SelectItem value="__empty__" disabled>
                      No ISBNs available
                    </SelectItem>
                  ) : (
                    isbns.map((entry) => (
                      <SelectItem key={entry.id} value={entry.id}>
                        {entry.isbn} ({FORMAT_LABEL[entry.format] ?? entry.format})
                      </SelectItem>
                    ))
                  )}
                </SelectContent>
              </Select>
            </div>
            <div className="flex items-end">
              <Button
                variant="outline"
                className="w-full"
                disabled={!barcodeIsbnId || downloading}
                onClick={handleDownloadBarcode}
              >
                <Download className="mr-2 h-4 w-4" />
                {downloading ? "Preparing..." : "Download PNG"}
              </Button>
            </div>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
