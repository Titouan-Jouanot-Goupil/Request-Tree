import { useState, type FormEvent } from "react";
import { api } from "../api";
import Logo from "./Logo";

interface Props {
  onSignedIn: (username: string) => void;
}

/** The only screen anyone who is not an admin ever sees. There is no sign-up:
 *  admins are made inside the container (`make admin NAME=…`). */
export default function SignIn({ onSignedIn }: Props) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const me = await api.login(username, password);
      setPassword("");
      onSignedIn(me.username);
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="app">
      <div className="signin-wrap">
        <form className="signin" onSubmit={submit}>
          <div className="brand">
            <Logo />
            request<span>-tree</span>
          </div>
          <p>Admins only.</p>
          <label>
            Username
            <input
              type="text"
              autoComplete="username"
              autoFocus
              required
              value={username}
              onChange={(event) => setUsername(event.target.value)}
            />
          </label>
          <label>
            Password
            <input
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
          </label>
          {error && <div className="banner error">{error}</div>}
          <button className="primary" type="submit" disabled={busy}>
            {busy ? "Signing in…" : "Sign in"}
          </button>
        </form>
      </div>
    </div>
  );
}
