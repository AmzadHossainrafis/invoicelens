"use client";
import { useRef, useState } from "react";
import { uploadFiles } from "@/lib/api";

const ACCEPT = ".pdf,.jpg,.jpeg,.png,.tif,.tiff,.xlsx,.xls,.csv";
const MAX_MB = 50;

type Result = { filename: string; ok: boolean; message: string };

export default function UploadZone({ onUploaded }: { onUploaded: () => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [drag, setDrag] = useState(false);
  const [progress, setProgress] = useState<number | null>(null);
  const [results, setResults] = useState<Result[]>([]);

  async function send(list: FileList | File[]) {
    const files = Array.from(list);
    if (!files.length) return;
    const tooBig = files.filter((f) => f.size > MAX_MB * 1024 * 1024);
    const ok = files.filter((f) => f.size <= MAX_MB * 1024 * 1024);
    const local: Result[] = tooBig.map((f) => ({ filename: f.name, ok: false, message: `Larger than ${MAX_MB} MB` }));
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
          message: d.error ?? (d.duplicate_file_of ? "Queued — this exact file was uploaded before" : "Queued"),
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
            <li key={i} className={r.ok ? "ok" : "bad"}>
              <span aria-hidden>{r.ok ? "✓" : "✕"}</span> <b>{r.filename}</b> — {r.message}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
