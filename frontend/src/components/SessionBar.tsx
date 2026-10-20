import type { SessionMeta } from "../types";
import { formatTime } from "../format";

interface Props {
  sessions: SessionMeta[];
  current: SessionMeta | null;
  onPick: (id: string) => void;
  onDelete: (id: string) => void;
}

export default function SessionBar({ sessions, current, onPick, onDelete }: Props) {
  if (sessions.length === 0) return null;
  return (
    <>
      <select
        value={current?.id ?? ""}
        onChange={(event) => onPick(event.target.value)}
        title="Captures already uploaded. They live on the data volume and survive restarts."
      >
        {sessions.map((session) => (
          <option key={session.id} value={session.id}>
            {session.name} — {session.entryCount} requests, {formatTime(session.uploadedAt)}
          </option>
        ))}
      </select>
      {current && (
        <button
          onClick={() => onDelete(current.id)}
          title="Delete this capture from the server"
        >
          Delete
        </button>
      )}
    </>
  );
}
