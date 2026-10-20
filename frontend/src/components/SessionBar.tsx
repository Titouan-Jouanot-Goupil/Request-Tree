import { useState } from "react";
import type { SessionMeta } from "../types";
import { formatTime } from "../format";

interface Props {
  sessions: SessionMeta[];
  current: SessionMeta | null;
  onPick: (id: string) => void;
  onDelete: (id: string) => void;
}

export default function SessionBar({ sessions, current, onPick, onDelete }: Props) {
  const [confirming, setConfirming] = useState(false);

  if (sessions.length === 0) return null;

  return (
    <>
      <select
        value={current?.id ?? ""}
        onChange={(event) => {
          setConfirming(false);
          onPick(event.target.value);
        }}
        title="Captures already uploaded. They live on the data volume and survive restarts."
      >
        {sessions.map((session) => (
          <option key={session.id} value={session.id}>
            {session.name} — {session.entryCount} requests, {formatTime(session.uploadedAt)}
          </option>
        ))}
      </select>

      {current && !confirming && (
        <button onClick={() => setConfirming(true)} title="Delete this capture from the server">
          Delete
        </button>
      )}

      {/* Deleting a capture cannot be undone -- the file is gone from the volume,
          so the destructive click is never the first one. */}
      {current && confirming && (
        <span className="confirm">
          Delete “{current.name}” ({current.entryCount} requests)?
          <button
            className="danger"
            onClick={() => {
              setConfirming(false);
              onDelete(current.id);
            }}
          >
            Delete
          </button>
          <button onClick={() => setConfirming(false)}>Cancel</button>
        </span>
      )}
    </>
  );
}
