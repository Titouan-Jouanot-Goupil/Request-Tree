import { useEffect, useState } from "react";
import { api, SIGNED_OUT } from "./api";
import App from "./App";
import SignIn from "./components/SignIn";

/** Nothing of the app is mounted -- and so nothing is fetched -- until an
 *  admin is signed in. */
export default function Gate() {
  // undefined while asking the server, null when nobody is signed in.
  const [user, setUser] = useState<string | null | undefined>(undefined);

  useEffect(() => {
    api
      .me()
      .then((me) => setUser(me?.username ?? null))
      .catch(() => setUser(null));
    const signedOut = () => setUser(null);
    window.addEventListener(SIGNED_OUT, signedOut);
    return () => window.removeEventListener(SIGNED_OUT, signedOut);
  }, []);

  if (user === undefined) return null;
  if (user === null) return <SignIn onSignedIn={setUser} />;
  return (
    <App
      user={user}
      onSignOut={() => {
        void api.logout().finally(() => setUser(null));
      }}
    />
  );
}
