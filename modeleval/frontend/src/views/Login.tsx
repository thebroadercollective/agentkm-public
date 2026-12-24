import { useId, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import { api, ApiError } from "../api/client";
import { Button, StatusLine } from "../components/ui";

export function Login({ onLoggedIn }: { onLoggedIn: () => void }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [sp] = useSearchParams();
  const navigate = useNavigate();
  const id = useId();

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.login(password);
      onLoggedIn();
      navigate(sp.get("next") || "/", { replace: true });
    } catch (e) {
      setError(e instanceof ApiError && e.status === 401 ? "That password is not right." : e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login">
      <h1>Sign in to kmeval</h1>
      <p className="muted">Use the admin password set when kmeval was installed.</p>
      <form
        className="form"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <div className="field">
          <label htmlFor={id}>Password</label>
          <input id={id} type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} autoFocus />
        </div>
        {error && <StatusLine tone="error">{error}</StatusLine>}
        <Button type="submit" variant="primary" disabled={busy || !password}>
          {busy ? "Signing in" : "Sign in"}
        </Button>
      </form>
    </div>
  );
}
