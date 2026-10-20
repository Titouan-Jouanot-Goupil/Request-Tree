import { useRef, useState } from "react";

interface Props {
  onFile: (file: File) => void;
  busy: boolean;
  progress: number;
  compact?: boolean;
  onExplain?: () => void;
}

export default function UploadDropzone({ onFile, busy, progress, compact, onExplain }: Props) {
  const [over, setOver] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  function take(files: FileList | null) {
    const file = files?.[0];
    if (file) onFile(file);
  }

  const picker = (
    <input
      ref={input}
      type="file"
      accept=".har,application/json"
      hidden
      onChange={(event) => {
        take(event.target.files);
        event.target.value = "";
      }}
    />
  );

  if (compact) {
    return (
      <>
        {picker}
        <button onClick={() => input.current?.click()} disabled={busy}>
          {busy ? `Uploading ${Math.round(progress * 100)}%` : "Upload HAR"}
        </button>
      </>
    );
  }

  return (
    <div className="dropzone-wrap">
      <div
        className={`dropzone${over ? " over" : ""}`}
        onDragOver={(event) => {
          event.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(event) => {
          event.preventDefault();
          setOver(false);
          take(event.dataTransfer.files);
        }}
      >
        <h1>Drop a .har file</h1>
        <p>Then pick any request to see the chain that had to happen first.</p>
        {picker}
        <button className="primary" onClick={() => input.current?.click()} disabled={busy}>
          {busy ? "Analysing…" : "Choose a file"}
        </button>
        {busy && (
          <div className="progress">
            <div style={{ width: `${Math.round(progress * 100)}%` }} />
          </div>
        )}
        <div className="hint">
          Export from the browser's Network panel — Firefox: right-click → “Save All As HAR”.
          <br />
          A capture taken with a warm cache, or one that loses half the flow to a new tab,
          produces a misleading tree.{" "}
          <button className="link" onClick={onExplain}>
            How to capture a good .har
          </button>
        </div>
      </div>
    </div>
  );
}
