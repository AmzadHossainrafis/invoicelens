"use client";
import { useRef, useState } from "react";
import { uploadFiles } from "@/lib/api";

const SUPPORTED = [".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".xlsx", ".xls", ".csv"];
const ACCEPT = SUPPORTED.join(",");
const MAX_MB = 50;

// Same advice as the API's guardrail (backend/app/extraction/filetypes.py). Drag and drop
// ignores the input's `accept`, so unsupported files are refused here, before uploading.
const AS_PDF = "Save or print it as PDF and upload the PDF.";
const AS_IMAGE = "Save or export it as JPEG or PNG and upload that.";
const AS_SHEET = "Save it as .xlsx or .csv and upload that.";
const UNPACK = "Unpack it and upload the invoices inside.";
const NEVER = "Programs and scripts are never accepted.";
const HINTS: Record<string, [string, string]> = {
  ".heic": ["an iPhone HEIC photo", "Export it as JPEG and upload that."],
  ".heif": ["a HEIF photo", "Export it as JPEG and upload that."],
  ".webp": ["a WebP image", AS_IMAGE], ".gif": ["a GIF image", AS_IMAGE], ".bmp": ["a BMP image", AS_IMAGE],
  ".avif": ["an AVIF image", AS_IMAGE], ".svg": ["an SVG drawing", AS_PDF],
  ".doc": ["a Word document", AS_PDF], ".docx": ["a Word document", AS_PDF], ".odt": ["an OpenDocument text", AS_PDF],
  ".rtf": ["an RTF document", AS_PDF], ".pages": ["a Pages document", AS_PDF], ".txt": ["a text file", AS_PDF],
  ".html": ["a web page", AS_PDF], ".htm": ["a web page", AS_PDF],
  ".ppt": ["a PowerPoint file", AS_PDF], ".pptx": ["a PowerPoint file", AS_PDF],
  ".xlsm": ["a macro-enabled workbook", "Save it as .xlsx without macros and upload that."],
  ".xlsb": ["a binary Excel workbook", AS_SHEET], ".ods": ["an OpenDocument spreadsheet", AS_SHEET],
  ".numbers": ["a Numbers spreadsheet", AS_SHEET],
  ".zip": ["a ZIP archive", UNPACK], ".rar": ["a RAR archive", UNPACK], ".7z": ["a 7-Zip archive", UNPACK],
  ".eml": ["an email", "Save the invoice attached to the email and upload that file."],
  ".msg": ["an Outlook email", "Save the invoice attached to the email and upload that file."],
  ".exe": ["a program", NEVER], ".bat": ["a script", NEVER], ".sh": ["a script", NEVER], ".js": ["a script", NEVER],
};

function unsupportedReason(name: string): string | null {
  const dot = name.lastIndexOf(".");
  const ext = dot > 0 ? name.slice(dot).toLowerCase() : "";
  if (SUPPORTED.includes(ext)) return null;
  if (!ext) return "The file has no extension, so its type is unknown. Upload PDF, JPG, PNG, TIFF, XLSX, XLS or CSV files.";
  const hint = HINTS[ext];
  return hint ? `${ext} files (${hint[0]}) aren't supported. ${hint[1]}`
    : `${ext} files aren't supported. Upload PDF, JPG, PNG, TIFF, XLSX, XLS or CSV files.`;
}

type Result = { filename: string; ok: boolean; warn?: boolean; message: string };

export default function UploadZone({ onUploaded }: { onUploaded: () => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [drag, setDrag] = useState(false);
  const [progress, setProgress] = useState<number | null>(null);
  const [results, setResults] = useState<Result[]>([]);

  async function send(list: FileList | File[]) {
    const files = Array.from(list);
    if (!files.length) return;
    const local: Result[] = [];
    const ok: File[] = [];
    for (const f of files) {
      const reason = unsupportedReason(f.name)
        ?? (f.size === 0 ? "The file is empty" : f.size > MAX_MB * 1024 * 1024 ? `Larger than ${MAX_MB} MB` : null);
      if (reason) local.push({ filename: f.name, ok: false, message: reason });
      else ok.push(f);
    }
    if (!ok.length) return setResults(local);

    setProgress(0);
    setResults([]);
    try {
      const res = await uploadFiles(ok, setProgress);
      setResults([
        ...local,
        ...res.documents.map((d) => ({
          filename: d.filename,
          ok: !d.error,
          warn: !d.error && !!d.warnings?.length,
          message: d.error ?? [
            d.duplicate_file_of ? "Queued — this exact file was uploaded before" : "Queued",
            ...(d.warnings ?? []),
          ].join(". "),
        })),
      ]);
      onUploaded();
    } catch (e) {
      setResults([...local, { filename: `${ok.length} file(s)`, ok: false, message: (e as Error).message }]);
    } finally {
      setProgress(null);
      if (input.current) input.current.value = "";
    }
  }

  return (
    <section className="card">
      <div
        className={`dropzone${drag ? " drag" : ""}${progress !== null ? " busy" : ""}`}
        onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => { e.preventDefault(); setDrag(false); send(e.dataTransfer.files); }}
        onClick={() => progress === null && input.current?.click()}
        onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && input.current?.click()}
        role="button"
        tabIndex={0}
        aria-label="Upload documents"
      >
        <input ref={input} type="file" multiple accept={ACCEPT} hidden
          onChange={(e) => e.target.files && send(e.target.files)} />
        {progress === null ? (
          <>
            <div className="dropzone-title">Drop invoices here or <u>browse</u></div>
            <div className="muted">PDF, JPG, PNG, TIFF, XLSX, XLS, CSV · up to {MAX_MB} MB each · many at once</div>
          </>
        ) : (
          <>
            <div className="dropzone-title">Uploading… {Math.round(progress * 100)}%</div>
            <div className="progress"><span style={{ width: `${progress * 100}%` }} /></div>
          </>
        )}
      </div>
      {results.length > 0 && (
        <ul className="upload-results">
          {results.map((r, i) => (
            <li key={i} className={r.warn ? "warn" : r.ok ? "ok" : "bad"}>
              <span aria-hidden>{r.warn ? "!" : r.ok ? "✓" : "✕"}</span> <b>{r.filename}</b> — {r.message}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
