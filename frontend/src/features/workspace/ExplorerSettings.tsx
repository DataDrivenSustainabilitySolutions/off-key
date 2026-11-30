import { useRef, useState } from "react";
import { Database, Download, Upload } from "lucide-react";
import { Button } from "@/components/ui/button";
import { getErrorMessage } from "@/lib/errors";
import { MAX_SYSTEM_BYTES, parseSystemDocument } from "@/domain/system/systemDocument";
import type { SystemDocument } from "@/types/system";
import { CatalogueImportReview } from "./CatalogueImportReview";
import { LOCALE } from "@/lib/locale";
import { BusyOverlay } from "@/components/BusyOverlay";
import { useBusyArea } from "@/hooks/use-busy-area";

type Props = {
  document: SystemDocument;
  revision: number;
  canEdit: boolean;
  saving: boolean;
  error: string;
  onImport: (document: SystemDocument, revision: number) => Promise<boolean>;
  onExport: () => Promise<void>;
};
type Candidate = { document: SystemDocument; revision: number; fileName: string };
const itemCount = (count: number, singular: string) =>
  count.toLocaleString(LOCALE) + " " + (count === 1 ? singular : singular + "s");
const catalogueSummary = (document: SystemDocument, includeGroups = false) => [
  itemCount(document.brokers.length, "broker"),
  itemCount(document.devices.length, "device"),
  itemCount(document.readings.length, "reading"),
  ...(includeGroups ? [itemCount(document.groups.length, "collection")] : []),
].join(" · ");

function ExplorerSettings({
  document, revision, canEdit, saving, error, onImport, onExport,
}: Props) {
  const fileInput = useRef<HTMLInputElement>(null);
  const busy = useRef(false);
  const fileSequence = useRef(0);
  const [candidate, setCandidate] = useState<Candidate>();
  const [fileError, setFileError] = useState("");
  const [pending, setPending] = useState<"read" | "import" | "export">();
  const filesBusy = pending && {
    label: pending === "read" ? "Reading your file" : pending === "import" ? "Saving catalogue" : "Preparing your export" };
  const { ref: files, "aria-busy": filesPending } = useBusyArea<HTMLElement>(filesBusy);
  const disabled = saving || pending !== undefined;
  const failureMessage = (failure: unknown) =>
    failure instanceof SyntaxError ? "Use a valid JSON catalogue file." : getErrorMessage(failure).slice(0, 240);

  const readFile = async (file: File) => {
    if (!canEdit || disabled || busy.current) return;
    const sequence = ++fileSequence.current;
    const selectedRevision = revision;
    busy.current = true;
    setPending("read");
    setCandidate(undefined);
    setFileError("");
    try {
      if (file.size > MAX_SYSTEM_BYTES) throw new Error("Use a catalogue file smaller than 1 MiB.");
      const imported = parseSystemDocument(await file.text());
      if (sequence === fileSequence.current)
        setCandidate({ document: imported, revision: selectedRevision, fileName: file.name });
    } catch (failure) {
      if (sequence === fileSequence.current) setFileError(failureMessage(failure));
    } finally {
      busy.current = false;
      setPending(undefined);
    }
  };

  const importCandidate = async () => {
    if (!candidate || !canEdit || disabled || busy.current) return;
    busy.current = true;
    setPending("import");
    setFileError("");
    try {
      if (await onImport(candidate.document, candidate.revision)) setCandidate(undefined);
      else setFileError("The catalogue was not imported. Refresh and review the saved version.");
    } catch (failure) {
      setFileError(failureMessage(failure));
    } finally {
      busy.current = false;
      setPending(undefined);
    }
  };

  const exportFile = async () => {
    if (disabled || busy.current) return;
    busy.current = true;
    setPending("export");
    setFileError("");
    try {
      await onExport();
    } catch (failure) {
      setFileError(failureMessage(failure));
    } finally {
      busy.current = false;
      setPending(undefined);
    }
  };

  return (
    <div className="catalogue-settings">
      <div className="catalogue-settings-content">
        <div className="catalogue-settings-overview" aria-label="Current catalogue">
          <Database size={20} aria-hidden="true" />
          <div>
            <span className="catalogue-settings-eyebrow">Current catalogue</span>
            <strong>{document.label}</strong>
            <p>{catalogueSummary(document)}</p>
          </div>
        </div>
        {!canEdit && <p className="catalogue-settings-access">Editing is currently unavailable. You can still export the catalogue.</p>}

        <section ref={files} className="catalogue-settings-section catalogue-settings-files busy-area" aria-label="Import and export" aria-busy={filesPending}>
          <div className="catalogue-settings-section-heading">
            <h3>Import &amp; export</h3>
          </div>
          <div className="catalogue-settings-file-actions">
            <Button type="button" variant="outline" disabled={disabled} onClick={() => void exportFile()}><Download aria-hidden="true" />Export JSON</Button>
            <Button type="button" variant="outline" disabled={!canEdit || disabled} onClick={() => fileInput.current?.click()}><Upload aria-hidden="true" />Import JSON</Button>
          </div>
          <p className="catalogue-settings-hint">Import limit is 1 MiB.</p>
          <input ref={fileInput} type="file" hidden disabled={!canEdit || disabled} accept=".json,application/json" aria-label="Catalogue file"
            onChange={event => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (file) void readFile(file);
            }} />

          {candidate && <CatalogueImportReview name={candidate.document.label} fileName={candidate.fileName}
            summary={catalogueSummary(candidate.document, true)} disabled={disabled} canEdit={canEdit} importing={pending === "import"}
            onConfirm={() => void importCandidate()} onCancel={() => {
              fileSequence.current += 1;
              setCandidate(undefined);
              setFileError("");
            }} />}
          {(fileError || error) && <p className="catalogue-settings-error" role="alert">{fileError || error}</p>}
          <BusyOverlay state={filesBusy} />
        </section>
      </div>
      <footer className="catalogue-settings-footer"><span>Shared across your workspace</span><span>Revision {revision}</span></footer>
    </div>
  );
}

export default ExplorerSettings;
